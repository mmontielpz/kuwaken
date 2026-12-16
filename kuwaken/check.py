"""Local-first mission startup, deterministic check execution, and honest telemetry (stdlib only, Python 3.9+).

Reuses existing hardened primitives: Mission grants (`kuwaken-grant/1`), `mission_run` (`_git`, `_write`,
`_parse_verify_commands`, `_trusted_launch_path`, `_sanitized_verify_env`, `_grant_verification`),
`result_template._require_external`, and Frozen Core `scripts/verify_scope.py`.
Never creates a second verification engine. Passing tests alone never yield final PASS.
"""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from . import _ui
from . import delivery as d
from . import mission as m
from . import mission_run as mr

CHECK_CONTRACT = 'kuwaken-check/1'
ATTEMPT_STATE_CONTRACT = 'kuwaken-attempt-state/1'
LOCAL_CHECKS_CONTRACT = 'kuwaken-local-checks/1'
LOCAL_CHECKS_BINDING = ' | KUWAKEN local checks SHA256 '
TELEMETRY_CONTRACT = 'kuwaken-telemetry/1'
START_CONTRACT = 'kuwaken-local-mission/1'
EMPTY_TREE_SHA1 = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
EMPTY_TREE_SHA256 = '6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321'
MAX_CHECK_OUTPUT = 2 * 1024 * 1024  # 2 MiB hard output cap (well under verify_scope's 10 MiB limit)
MAX_TELEMETRY_ENTRIES = 500

START_USAGE = (
    'usage: kw mission start --mission-text TEXT --allow PATH [--allow PATH ...] --check CMD [--check CMD ...]\n'
    '           [--repo PATH] [--mission DIR] [--approver NAME] [--hours 1-168] [--init-baseline] [--json]\n'
    '\n'
    'Prepare a local-first mission grant, bound local-checks.json, and baseline outside the repository.\n'
    'In a fresh repository with no commits (unborn HEAD), pass --init-baseline to include creating one\n'
    'initial empty baseline commit in the Gate 1 authorization prompt (no existing files are staged).\n'
)
CHECK_USAGE = (
    'usage: kw check [--repo PATH] [--mission DIR] [--timeout SECONDS] [--verbose] [--json]\n'
    '\n'
    'Run bound local check commands from local-checks.json, generate result.json automatically,\n'
    'and verify scope and evidence via Frozen Core verify_scope.py and grant-bound accounting.\n'
)

# Dedicated directory prefixes that are inherently test or governance roots (never general code dirs like src/).
_SENSITIVE_DIR_NAMES = frozenset(('test', 'tests', '__tests__'))
_SENSITIVE_ROOT_DIRS = frozenset(('.github', '.agents', '.claude', '.githooks'))


def _is_sensitive_grant_entry(entry):
    """True ONLY if an explicitly granted path is itself a sensitive file or dedicated test/governance directory.

    Never auto-promotes general directories (such as 'src/' or 'docs/') into allowed_sensitive_paths.
    """
    from . import result_template as rt

    if entry.endswith('/'):
        parts = entry.rstrip('/').split('/')
        if not parts:
            return False
        return parts[0] in _SENSITIVE_ROOT_DIRS or any(part in _SENSITIVE_DIR_NAMES for part in parts)
    patterns = rt._vs.TEST_PATTERNS + rt._vs.GOVERNANCE_PATTERNS
    return any(rt._vs.compile_glob(pat).fullmatch(entry) is not None for pat in patterns)


def _validate_mission_dir_readonly(path, repo):
    """Read-only preflight validation of a mission directory path BEFORE any mutation or Gate 1 prompt.

    Refuses symlinks, paths inside `repo`, paths inside any other Git repository, non-owner dirs,
    and existing directories with group/other permission bits (never silently chmods existing dirs).
    """
    from . import result_template as rt

    raw = Path(os.path.abspath(os.path.expanduser(str(path))))
    cur = Path(raw.anchor)
    deepest_existing = cur
    for part in raw.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(str(cur))
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise d.Rejected('MISSION_DIRECTORY_UNSAFE')
        deepest_existing = cur

    resolved_repo = Path(os.path.realpath(str(repo)))
    resolved_dir = Path(os.path.realpath(str(raw)))
    if resolved_dir == resolved_repo or resolved_repo in resolved_dir.parents:
        raise d.Rejected('JOURNAL_INSIDE_REPOSITORY')

    # Verify deepest existing ancestor is outside EVERY Git repository (reusing result_template._require_external)
    fd = os.open(str(deepest_existing), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    try:
        try:
            rt._require_external(fd)
        except rt._vs.Blocked:
            raise d.Rejected('JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED') from None
    finally:
        os.close(fd)

    if raw.exists():
        st = os.lstat(str(raw))
        d.require(stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode), 'MISSION_DIRECTORY_UNSAFE')
        if hasattr(os, 'geteuid'):
            d.require(st.st_uid == os.geteuid(), 'NATIVE_PRIVATE_JOURNAL_REQUIRED')
        d.require((st.st_mode & 0o077) == 0, 'NATIVE_PRIVATE_JOURNAL_REQUIRED')
    return raw


def _create_private_dir(path, repo):
    """Create a validated 0700 directory (strictly after preconditions and Gate 1 approval)."""
    raw = _validate_mission_dir_readonly(path, repo)
    if not raw.exists():
        missing = []
        cur = raw
        while not cur.exists():
            missing.append(cur)
            cur = cur.parent
        for item in reversed(missing):
            os.mkdir(str(item), 0o700)
    st = os.lstat(str(raw))
    d.require(stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and (st.st_mode & 0o077) == 0,
              'MISSION_DIRECTORY_UNSAFE')
    return raw


@contextlib.contextmanager
def _exclusive_lock(lock_path):
    """Hold an exclusive fcntl lock on a private 0600 non-symlink lockfile."""
    if lock_path.is_symlink():
        raise d.Rejected('MISSION_DIRECTORY_UNSAFE')
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        st = os.fstat(fd)
        d.require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, 'MISSION_DIRECTORY_UNSAFE')
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _has_head_commit(repo):
    """True if HEAD resolves to a commit, False if unborn. Reuses hardened mission_run._git."""
    out = mr._git(repo, 'rev-parse', '--verify', '--quiet', 'HEAD', ok=(0, 1, 128))
    return bool(out.strip())


def _untracked_non_ignored(repo):
    """Return sorted untracked non-ignored paths using hardened Git (ignoring global excludes)."""
    out = mr._git(repo, '-c', 'core.excludesFile=' + os.devnull,
                  'ls-files', '--others', '--exclude-standard', '-z')
    return sorted(p for p in out.split('\0') if p)


def _capture_baseline(repo, out_path):
    """Capture a sealed baseline record via Frozen Core scripts/verify_scope.py baseline."""
    from .cli import VERIFIER

    if out_path.is_symlink():
        raise d.Rejected('BASELINE_UNSAFE')
    done = subprocess.run(
        [sys.executable, '-I', '-B', str(VERIFIER), 'baseline', '--repo', str(repo), '--out', str(out_path)],
        cwd=str(out_path.parent),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if done.returncode != 0 or not d.present(out_path):
        raise d.Rejected('BASELINE_CAPTURE_FAILED')
    os.chmod(str(out_path), 0o600)


def _create_empty_baseline_commit(repo, branch):
    """Create one empty baseline commit directly on refs/heads/<branch> via compare-and-swap (zero old oid)."""
    d.require(d.ref('refs/heads/' + branch), 'GRANT_INVALID')
    staged = mr._git(repo, 'diff', '--cached', '--name-only')
    d.require(not staged.strip(), 'STAGED_FILES_PRESENT_ON_UNBORN_HEAD')
    tree = mr._line(repo, 'hash-object', '-w', '-t', 'tree', os.devnull)
    d.require(tree in (EMPTY_TREE_SHA1, EMPTY_TREE_SHA256), 'BASELINE_COMMIT_NOT_EMPTY')
    extra = ['-c', 'commit.gpgsign=false']
    name = mr._line(repo, 'config', '--get', 'user.name', global_config=True, ok=(0, 1))
    email = mr._line(repo, 'config', '--get', 'user.email', global_config=True, ok=(0, 1))
    if not name:
        extra += ['-c', 'user.name=KUWAKEN Baseline']
    if not email:
        extra += ['-c', 'user.email=kuwaken@local']
    commit_sha = mr._line(repo, *extra, 'commit-tree', tree, '-m', 'chore: initial KUWAKEN baseline',
                          global_config=True)
    d.require(d.oid(commit_sha), 'BASELINE_COMMIT_NOT_EMPTY')
    zero_oid = '0' * len(tree)
    mr._git(repo, 'update-ref', 'refs/heads/' + branch, commit_sha, zero_oid)
    return commit_sha


def _bind_mission_text(mission_text, local_checks_digest):
    return '%s%s%s' % (mission_text, LOCAL_CHECKS_BINDING, local_checks_digest)


def _extract_local_checks_digest(mission_text):
    if not isinstance(mission_text, str) or LOCAL_CHECKS_BINDING not in mission_text:
        return None
    _, suffix = mission_text.rsplit(LOCAL_CHECKS_BINDING, 1)
    return suffix if len(suffix) == 64 and all(c in '0123456789abcdef' for c in suffix) else None


def _capture_auth_snapshot(repo):
    """Capture canonical read-only repository state used to bind Gate 1 authorization before and after YES."""
    d.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink(), 'NOT_A_GIT_REPOSITORY')
    d.require(mr._line(repo, 'rev-parse', '--show-toplevel') == str(repo), 'NOT_REPOSITORY_ROOT')
    branch = mr._branch(repo)
    repo_id = mr._repo_identity(repo)
    d.require(d.text(repo_id), 'GRANT_INVALID')
    unborn = not _has_head_commit(repo)
    head = None if unborn else mr._line(repo, 'rev-parse', '--verify', 'HEAD')
    staged_empty = not mr._git(repo, 'diff', '--cached', '--name-only').strip()
    tracked_clean = True if unborn else not mr._git(repo, 'status', '--porcelain', '--untracked-files=no', '-z')
    untracked_empty = not _untracked_non_ignored(repo)
    return {
        'repo_id': repo_id,
        'branch': branch,
        'unborn': unborn,
        'head': head,
        'staged_empty': staged_empty,
        'tracked_clean': tracked_clean,
        'untracked_empty': untracked_empty,
    }


def _require_clean_snapshot(snap, *, init_baseline):
    if snap['unborn']:
        if not init_baseline:
            raise d.Rejected('UNBORN_HEAD_REQUIRES_BASELINE_AUTH')
        d.require(snap['staged_empty'], 'STAGED_FILES_PRESENT_ON_UNBORN_HEAD')
        d.require(snap['untracked_empty'], 'UNTRACKED_FILES_PRESENT')
    else:
        d.require(snap['tracked_clean'], 'DIRTY_TRACKED_FILES')
        d.require(snap['untracked_empty'], 'UNTRACKED_FILES_PRESENT')


def _verify_auth_snapshot_unchanged(repo, expected, *, init_baseline):
    """Verify repository identity, branch, unborn/HEAD state, and clean baseline did not drift during Gate 1."""
    current = _capture_auth_snapshot(repo)
    d.require(current['repo_id'] == expected['repo_id'], 'REPOSITORY_CHANGED_DURING_APPROVAL')
    d.require(current['branch'] == expected['branch'], 'BRANCH_CHANGED_DURING_APPROVAL')
    d.require(current['unborn'] == expected['unborn'] and current['head'] == expected['head'],
              'HEAD_CHANGED_DURING_APPROVAL')
    _require_clean_snapshot(current, init_baseline=init_baseline)
    return current


def _next_attempt_dir(attempts_root):
    """Allocate the next monotonically numbered immutable attempt directory (0700) under exclusive check lock."""
    highest = 0
    for entry in os.listdir(str(attempts_root)):
        if entry.startswith('attempt-') and len(entry) == 12 and entry[8:].isdigit():
            highest = max(highest, int(entry[8:]))
    attempt_num = highest + 1
    attempt_dir = attempts_root / ('attempt-%04d' % attempt_num)
    os.mkdir(str(attempt_dir), 0o700)
    return attempt_num, attempt_dir


def _default_telemetry():
    return {
        'contract': TELEMETRY_CONTRACT,
        'assurance': m.ASSURANCE,
        'check_runs': [],
        'sessions': [],
        'external_write_observations': [],
        'provider_tokens': 'UNKNOWN',
        'native_prompt_count': 'UNKNOWN',
        'human_interventions': 'UNKNOWN',
    }


def load_telemetry(mission_dir):
    """Load existing telemetry.json; returns default if absent, raises ValueError/OSError if corrupt (never wipes)."""
    path = Path(mission_dir) / 'telemetry.json'
    if not d.present(path):
        return _default_telemetry()
    if path.is_symlink():
        raise ValueError('telemetry path is a symlink')
    data = json.loads(d.read(path).decode('utf-8'))
    if not isinstance(data, dict) or data.get('contract') != TELEMETRY_CONTRACT:
        raise ValueError('telemetry contract mismatch')
    return data


def snapshot_external_dirs(provider):
    """Read-only metadata snapshot (relative path -> (mtime_ns, size)) of known provider side-effect dirs.

    Observation only: never reads file contents, never modifies/deletes files, and NEVER represents prevention
    or OS confinement (POLICY_ONLY).
    """
    if provider != 'claude':
        return {}
    home = Path(os.path.expanduser('~'))
    roots = (('plans', home / '.claude' / 'plans'), ('projects', home / '.claude' / 'projects'))
    snapshot = {}
    cap = 2000

    def walk(label, base, current, depth):
        if len(snapshot) >= cap or depth > 3:
            return
        try:
            entries = sorted(os.scandir(str(current)), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if len(snapshot) >= cap:
                return
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            rel = label + '/' + Path(entry.path).relative_to(base).as_posix()
            if stat.S_ISDIR(st.st_mode):
                walk(label, base, Path(entry.path), depth + 1)
            elif stat.S_ISREG(st.st_mode):
                snapshot[rel] = (st.st_mtime_ns, st.st_size)

    for label, directory in roots:
        try:
            st = os.lstat(str(directory))
            if stat.S_ISDIR(st.st_mode):
                walk(label, directory, directory, 0)
        except OSError:
            continue
    return snapshot


def diff_external_snapshots(before, after):
    """Return sorted relative filenames created or modified between two read-only external metadata snapshots."""
    return sorted(path for path, meta in after.items() if before.get(path) != meta)


def begin_session_observation(provider):
    """Start read-only external-write and wall-clock observation for one native provider session."""
    return time.monotonic(), snapshot_external_dirs(provider)


def finish_session_observation(mission_dir, provider, mode, token, exit_code):
    """Finish observation, persist honest session telemetry if a mission_dir exists, and return external writes."""
    t_start, ext_before = token
    elapsed = round(time.monotonic() - t_start, 4)
    ext_writes = diff_external_snapshots(ext_before, snapshot_external_dirs(provider))
    if mission_dir:
        try:
            append_telemetry(mission_dir, 'session', {
                'ts': int(time.time()),
                'provider': provider,
                'mode': mode,
                'wall_seconds': elapsed,
                'exit_code': int(exit_code),
                'external_writes': ext_writes,
                'external_write_observation': 'OBSERVED_ONLY_NOT_PREVENTED',
                'provider_tokens': 'UNKNOWN',
                'native_prompt_count': 'UNKNOWN',
                'human_interventions': 'UNKNOWN',
            })
        except (OSError, ValueError, d.Rejected):
            pass
    return ext_writes


def append_telemetry(mission_dir, kind, entry):
    """Locked atomic append to `<mission>/telemetry.json`. Never wipes corrupt history; caps entry lists."""
    if not mission_dir:
        return
    directory = Path(mission_dir)
    if not directory.is_dir() or directory.is_symlink():
        return
    with _exclusive_lock(directory / '.telemetry.lock'):
        data = load_telemetry(directory)
        if kind == 'check':
            runs = data.setdefault('check_runs', [])
            runs.append(entry)
            if len(runs) > MAX_TELEMETRY_ENTRIES:
                del runs[:-MAX_TELEMETRY_ENTRIES]
        elif kind == 'session':
            sessions = data.setdefault('sessions', [])
            sessions.append(entry)
            if len(sessions) > MAX_TELEMETRY_ENTRIES:
                del sessions[:-MAX_TELEMETRY_ENTRIES]
            if entry.get('external_writes'):
                obs = data.setdefault('external_write_observations', [])
                obs.extend(entry['external_writes'])
                if len(obs) > MAX_TELEMETRY_ENTRIES:
                    del obs[:-MAX_TELEMETRY_ENTRIES]
        data['updated_at'] = int(time.time())
        mr._write(directory / 'telemetry.json', (json.dumps(data, indent=2, sort_keys=True) + '\n').encode('utf-8'))


def start_local_mission(repo_arg, mission_text, allowed_paths, required_checks, *,
                        mission_dir=None, approver=None, hours=72, init_baseline=False,
                        clock=time.time, confirm_fn=None):
    """Create a local-first Gate 1 grant, bound local-checks.json, and baseline.

    Validates EVERY precondition read-only BEFORE any filesystem or Git mutation and BEFORE Gate 1 confirmation.
    """
    repo = d.safe_path(repo_arg)
    snap = _capture_auth_snapshot(repo)
    branch, repo_id, unborn = snap['branch'], snap['repo_id'], snap['unborn']
    d.require(d.text(mission_text), 'GRANT_INVALID')
    d.require(isinstance(allowed_paths, list) and bool(allowed_paths), 'GRANT_INVALID')
    d.require(isinstance(required_checks, list) and bool(required_checks), 'GRANT_INVALID')
    allowed_sorted = sorted(set(allowed_paths))
    checks_sorted = sorted(set(required_checks))
    d.require(all(mr._literal(p) for p in allowed_sorted), 'GRANT_PATH_NOT_LITERAL')
    d.require(all(isinstance(p, str) and d.relative(p[:-1] if p.endswith('/') else p) for p in allowed_sorted),
              'GRANT_INVALID')
    # F-02: reject shell operators & shell wrappers BEFORE Gate 1
    mr._parse_verify_commands(checks_sorted)

    approver_name = approver or os.environ.get('USER') or 'owner'
    d.require(d.text(approver_name), 'GRANT_INVALID')
    d.require(type(hours) is int and 1 <= hours <= m.MAX_LIFETIME // 3600, 'GRANT_EXPIRY_INVALID')

    # F-06 & F-13: read-only preflight of mission dir (ZERO mkdir/chmod before validation & Gate 1 YES!)
    target_dir = Path(mission_dir) if mission_dir is not None else mr.default_directory(repo, branch)
    directory = _validate_mission_dir_readonly(target_dir, repo)
    d.require(not d.present(directory / 'grant.json') and not d.present(directory / 'mission.jsonl'), 'GRANT_EXISTS')

    # F-03: require clean working tree uniformly on unborn and committed repos
    _require_clean_snapshot(snap, init_baseline=init_baseline)
    base_preview = '(initial empty commit to be created upon YES)' if unborn else snap['head']

    local_checks_doc = {'contract': LOCAL_CHECKS_CONTRACT, 'commands': checks_sorted}
    local_checks_sha = d.digest(local_checks_doc)
    bound_mission = _bind_mission_text(mission_text, local_checks_sha)
    d.require(d.text(bound_mission), 'GRANT_INVALID')

    now = int(clock())
    expires_at = now + hours * 3600
    pr_base = branch  # F-05: local-only operations never fabricate a fake remote branch name

    preview_doc = {
        'contract': m.GRANT_CONTRACT,
        'gate': 'gate1',
        'tier': 'supervised',
        'mission': bound_mission,
        'repository': repo_id,
        'branch': branch,
        'pr_base': pr_base,
        'base_sha': base_preview,
        'allowed_paths': allowed_sorted,
        'required_checks': ['local-checks'],
        'local_checks': checks_sorted,
        'local_checks_sha256': local_checks_sha,
        'operations': ['stage', 'commit'],
        'init_empty_baseline': unborn,
        'expires_at': expires_at,
        'attempt_limit': 1,
        'minimum_assurance': m.ASSURANCE,
        'mission_directory': str(directory),
        'approver': approver_name,
    }
    if confirm_fn is None:
        m.require_terminal()
        print(json.dumps(preview_doc, sort_keys=True, indent=2), file=sys.stderr)
        extra = ('\nUnborn HEAD: authorizing YES also creates one initial empty baseline commit '
                 '(no existing files will be staged).' if unborn else '')
        m.confirm('Assurance is POLICY_ONLY. This is Gate 1 for local work and verification only, not acceptance.'
                  + extra + '\nType YES to grant this mission envelope: ')
    else:
        confirm_fn(preview_doc)

    # F-05: Re-verify COMPLETE authorization state (repo_id, branch, unborn/HEAD, clean tree, mission dir)
    # uniformly for BOTH unborn and committed repos BEFORE any mutation!
    _verify_auth_snapshot_unchanged(repo, snap, init_baseline=init_baseline)
    directory = _validate_mission_dir_readonly(target_dir, repo)
    d.require(not d.present(directory / 'grant.json') and not d.present(directory / 'mission.jsonl'), 'GRANT_EXISTS')

    # Authorized mutations begin ONLY here; any failure after this point reports PARTIAL with recovery guidance
    mutated = False
    try:
        directory = _create_private_dir(target_dir, repo)
        mutated = True
        baseline_initialized = False
        if unborn:
            base_sha = _create_empty_baseline_commit(repo, branch)
            baseline_initialized = True
        else:
            base_sha = base_preview

        baseline_path = directory / 'baseline.json'
        if not d.present(baseline_path):
            _capture_baseline(repo, baseline_path)
        mr._verify_existing_baseline(baseline_path, base_sha)

        mr._write(directory / 'local-checks.json', d.canonical(local_checks_doc) + b'\n')

        # Re-confirm full approved authorization tuple right before durable grant commit
        approved_snap = dict(snap, unborn=False, head=base_sha)
        _verify_auth_snapshot_unchanged(repo, approved_snap, init_baseline=False)

        envelope = {
            'contract': m.GRANT_CONTRACT,
            'gate': 'gate1',
            'tier': 'supervised',
            'mission': bound_mission,
            'repository': repo_id,
            'base_sha': base_sha,
            'branch': branch,
            'pr_base': pr_base,
            'allowed_paths': allowed_sorted,
            'operations': ['stage', 'commit'],
            'required_checks': ['local-checks'],
            'expires_at': expires_at,
            'attempt_limit': 1,
            'minimum_assurance': m.ASSURANCE,
        }
        repo_checked, grant, grant_path, journal_path = m.derive_grant(
            repo, envelope, directory, approver_name, clock, m.BACKEND)
        m.record_grant(repo_checked, grant, grant_path, journal_path)
    except Exception as exc:
        if mutated:
            exc._kuwaken_partial = True
        raise
    return {
        'contract': START_CONTRACT,
        'status': 'GRANTED',
        'repository': repo_id,
        'branch': branch,
        'base_sha': base_sha,
        'baseline_initialized': baseline_initialized,
        'mission_dir': str(directory),
        'baseline_path': str(baseline_path),
        'grant_sha256': grant['digest'],
        'local_checks_sha256': local_checks_sha,
        'allowed_paths': allowed_sorted,
        'local_checks': checks_sorted,
        'assurance': m.ASSURANCE,
    }


def _load_bound_local_checks(directory, gate1):
    """Load and verify `<mission>/local-checks.json` against the digest bound into `grant.json['mission']`."""
    expected_digest = _extract_local_checks_digest(gate1.get('mission'))
    lc_path = directory / 'local-checks.json'
    if expected_digest is None or not d.present(lc_path):
        raise d.Rejected('LOCAL_CHECKS_NOT_CONFIGURED')
    doc = mr._private(lc_path, 'LOCAL_CHECKS_UNSAFE')
    d.require(isinstance(doc, dict) and doc.get('contract') == LOCAL_CHECKS_CONTRACT
              and isinstance(doc.get('commands'), list) and bool(doc['commands']), 'LOCAL_CHECKS_TAMPERED')
    d.require(d.digest(doc) == expected_digest, 'LOCAL_CHECKS_TAMPERED')
    return mr._parse_verify_commands(doc['commands'])


def _run_one_check(repo, mission_dir, command, argv, log_path, deadline, total_timeout):
    """Execute one validated check command under one monotonic deadline governing output, wait, and cleanup.

    Never blocks past `deadline` (even if a grandchild keeps stdout open) and never returns exit 0 after deadline.
    """
    t0 = time.monotonic()
    if deadline - t0 <= 0:
        output = ('kw check: timed out after %ds (overall check deadline exceeded)\n' % total_timeout).encode('utf-8')
        mr._write(log_path, output)
        return {
            'command': command,
            'exit_code': 124,
            'duration_seconds': 0.0,
            'log_name': log_path.name,
            'sha256': hashlib.sha256(output).hexdigest(),
            'error': 'timeout',
            'truncated': False,
        }

    trusted_path = mr._trusted_launch_path(repo, mission_dir)
    env = mr._sanitized_verify_env(trusted_path)
    env.setdefault('LC_ALL', 'C.UTF-8')
    output_chunks = []
    captured_bytes = 0
    truncated = False
    err_kind = None

    def _append_chunk(chunk):
        nonlocal captured_bytes, truncated
        space = MAX_CHECK_OUTPUT - captured_bytes
        if len(chunk) > space:
            truncated = True
            if space > 0:
                output_chunks.append(chunk[:space])
                captured_bytes += space
        else:
            output_chunks.append(chunk)
            captured_bytes += len(chunk)

    cache = tempfile.mkdtemp(prefix='kw-pyc-')
    try:
        argv_run, env_run = mr._without_repository_bytecode(argv, env, cache)
        proc = subprocess.Popen(
            argv_run,
            cwd=str(repo),
            env=env_run,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)
        timed_out = False
        try:
            eof = False
            while not eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                ready, _, _ = select.select([fd], [], [], min(0.05, remaining))
                if ready:
                    while True:
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        try:
                            chunk = os.read(fd, 65536)
                        except BlockingIOError:
                            break
                        if not chunk:
                            eof = True
                            break
                        _append_chunk(chunk)
                    if timed_out:
                        break
            if not timed_out:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                else:
                    try:
                        exit_code = int(proc.wait(timeout=remaining))
                    except subprocess.TimeoutExpired:
                        timed_out = True
            if not timed_out and time.monotonic() >= deadline:
                timed_out = True
            if timed_out:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.SubprocessError, OSError):
                    proc.wait(timeout=2)
                output_chunks.append(('\nkw check: timed out after %ds\n' % total_timeout).encode('utf-8'))
                exit_code = 124
                err_kind = 'timeout'
        finally:
            # Always terminate any surviving background grandchildren in this dedicated session group
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.SubprocessError, OSError):
                if proc.poll() is None:
                    proc.wait(timeout=2)
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()
    except FileNotFoundError:
        output_chunks = [('kw check: executable not found: %s\n' % argv[0]).encode('utf-8', 'replace')]
        exit_code = 127
        err_kind = 'executable_not_found'
    except OSError as exc:
        output_chunks = [('kw check: execution error: %s\n' % type(exc).__name__).encode('utf-8')]
        exit_code = 2
        err_kind = 'os_error'
    finally:
        shutil.rmtree(cache, ignore_errors=True)

    if truncated:
        output_chunks.append(b'\nkw check: output truncated at 2 MiB limit\n')
    output = b''.join(output_chunks)
    mr._write(log_path, output)
    return {
        'command': command,
        'exit_code': exit_code,
        'duration_seconds': round(time.monotonic() - t0, 4),
        'log_name': log_path.name,
        'sha256': hashlib.sha256(output).hexdigest(),
        'error': err_kind,
        'truncated': truncated,
    }


def run_check(repo_arg='.', mission_arg=None, *, timeout=300):
    """Execute bound local checks under an exclusive lock in an isolated attempt dir, then atomically publish."""
    from . import result_template as rt

    t0 = time.monotonic()
    deadline = t0 + timeout
    repo = d.safe_path(repo_arg)
    d.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink(), 'NOT_A_GIT_REPOSITORY')
    branch = mr._branch(repo)
    directory = Path(os.path.abspath(os.path.expanduser(mission_arg))) if mission_arg else mr.default_directory(repo, branch)
    directory = _validate_mission_dir_readonly(directory, repo)
    d.require(directory.is_dir(), 'MISSION_DIRECTORY_UNSAFE')

    with _exclusive_lock(directory / '.check.lock'):
        with m.Mission(repo, directory) as held:
            mr._require_live_binding(repo, held)
            gate1 = dict(held.grant)
            base_sha = held.base
            baseline_path = directory / 'baseline.json'
            d.require(d.present(baseline_path), 'BASELINE_MISSING')
            baseline = mr._verify_existing_baseline(baseline_path, base_sha)
            d.require(not baseline.get('baseline_ignored_truncated')
                      and mr._strings(baseline.get('baseline_ignored_paths')), 'BASELINE_IGNORED_UNAVAILABLE')
            allowed_paths = list(gate1['allowed_paths'])
            d.require(all(mr._literal(p) for p in allowed_paths), 'GRANT_PATH_NOT_LITERAL')
            parsed_checks = _load_bound_local_checks(directory, gate1)

        # F-12: Isolate every verification attempt in its own immutable directory; preserve history; mark in_progress.
        evidence_dir = _create_private_dir(directory / 'evidence', repo)
        attempts_root = _create_private_dir(evidence_dir / 'attempts', repo)
        attempt_num, attempt_dir = _next_attempt_dir(attempts_root)
        started_ts = int(time.time())
        phase = 'execution'
        try:
            state_path = attempt_dir / 'attempt-state.json'
            mr._write(state_path, (json.dumps({
                'contract': ATTEMPT_STATE_CONTRACT,
                'attempt': attempt_num,
                'state': 'in_progress',
                'started_at': started_ts,
                'grant_sha256': gate1['digest'],
            }, indent=2, sort_keys=True) + '\n').encode('utf-8'))

            check_results = []
            for idx, (cmd, argv) in enumerate(parsed_checks, 1):
                log_path = attempt_dir / ('check-%d.log' % idx)
                check_results.append(_run_one_check(repo, directory, cmd, argv, log_path, deadline, timeout))

            non_ignored_changed = rt._vs.changes_since(repo, base_sha)
            all_changed = mr._changed_since(repo, base_sha, set(baseline['baseline_ignored_paths']))
            any_check_timeout = any(item.get('error') == 'timeout' for item in check_results)
            checks_passed = (bool(check_results) and not any_check_timeout
                             and all(item['exit_code'] == 0 for item in check_results))
            sensitive = sorted(p for p in allowed_paths if _is_sensitive_grant_entry(p))

            verification_entries = [
                {
                    'command': item['command'],
                    'exit_code': item['exit_code'],
                    'evidence': item['log_name'],
                    'sha256': item['sha256'],
                    'execution': {'mode': 'live', 'producer': 'kw-check'},
                }
                for item in check_results
            ]
            result_doc = {
                'schema': 'ai-sdlc-lite-result/1',
                'task_id': 'MISSION-' + gate1['digest'][:12].upper(),
                'baseline_sha': base_sha,
                'baseline_dirty_paths': list(baseline.get('baseline_dirty_paths', [])),
                'allowed_paths': allowed_paths,
                'allowed_sensitive_paths': sensitive,
                'modified_paths': non_ignored_changed,
                'required_verification': [cmd for cmd, _ in parsed_checks],
                'verification': verification_entries,
                'claimed_status': 'PASS' if checks_passed else 'BLOCKED',
                'execution_state': 'complete',
            }
            result_bytes = (json.dumps(result_doc, indent=2, sort_keys=True) + '\n').encode('utf-8')
            result_path = attempt_dir / 'result.json'
            mr._write(result_path, result_bytes)
            result_sha = hashlib.sha256(result_bytes).hexdigest()

            reasons = []
            violation_paths = []
            verifier_reasons = []
            grant_report = None
            try:
                remaining = deadline - time.monotonic()
                grant_report = mr._grant_verification(repo, directory, result_path, timeout=max(remaining, 0.001))
            except mr._Unreconciled as exc:
                reasons.extend(exc.reasons)
                violation_paths = list(getattr(exc, 'paths', []))
                verifier_reasons = list(getattr(exc, 'verifier', []))
            except (d.Rejected, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                reasons.append(str(exc) if isinstance(exc, d.Rejected) else 'VERIFICATION_ERROR')

            report_path = attempt_dir / 'check-report.json'
            report = {
                'contract': CHECK_CONTRACT,
                'attempt': attempt_num,
                'attempt_dir': str(attempt_dir),
                'status': 'BLOCKED',
                'assurance': m.ASSURANCE,
                'scope': {'repository_verification': 'VERIFIED' if grant_report else 'BLOCKED',
                          'execution_confinement': 'UNKNOWN (POLICY_ONLY)'},
                'repository': gate1['repository'],
                'branch': gate1['branch'],
                'base_sha': base_sha,
                'grant_sha256': gate1['digest'],
                'mission_dir': str(directory),
                'result_path': str(result_path),
                'result_sha256': result_sha,
                'checks': check_results,
                'all_checks_passed': False,
                'changed_paths': all_changed,
                'reasons': reasons,
                'violation_paths': violation_paths,
                'verifier_failure_reasons': verifier_reasons,
                'duration_seconds': None,
            }

            # F-08 (D02): ONE clock sample decides deadline validity after all evaluation and report preparation.
            decision_now = time.monotonic()
            deadline_exceeded = any_check_timeout or (decision_now >= deadline)
            all_checks_passed = checks_passed and not deadline_exceeded
            if deadline_exceeded and 'CHECK_TIMEOUT' not in reasons:
                reasons.insert(0, 'CHECK_TIMEOUT')
            if not all_checks_passed and 'CHECK_FAILED' not in reasons:
                reasons.insert(0, 'CHECK_FAILED')

            final_pass = bool(all_checks_passed and not deadline_exceeded and grant_report is not None
                              and grant_report.get('status') == 'PASS' and not reasons)
            elapsed = round(decision_now - t0, 4)
            report['status'] = 'PASS' if final_pass else 'BLOCKED'
            report['all_checks_passed'] = all_checks_passed
            report['duration_seconds'] = elapsed

            # F-12 (D04): Publish check-report.json, then attempt-state.json (complete) as the single commit record.
            phase = 'publication'
            pub_t0 = time.monotonic()
            report_bytes = (json.dumps(report, indent=2, sort_keys=True) + '\n').encode('utf-8')
            mr._write(report_path, report_bytes)
            report_sha = hashlib.sha256(report_bytes).hexdigest()

            completed_ts = int(time.time())
            complete_state = {
                'contract': ATTEMPT_STATE_CONTRACT,
                'attempt': attempt_num,
                'state': 'complete',
                'status': report['status'],
                'started_at': started_ts,
                'completed_at': completed_ts,
                'grant_sha256': gate1['digest'],
                'result_sha256': result_sha,
                'report_sha256': report_sha,
            }
            try:
                mr._write(state_path, (json.dumps(complete_state, indent=2, sort_keys=True) + '\n').encode('utf-8'))
            except BaseException:
                indeterminate_state = {
                    'contract': ATTEMPT_STATE_CONTRACT,
                    'attempt': attempt_num,
                    'state': 'indeterminate',
                    'started_at': started_ts,
                    'grant_sha256': gate1['digest'],
                    'result_sha256': result_sha,
                    'report_sha256': report_sha,
                }
                with contextlib.suppress(OSError, ValueError, d.Rejected):
                    mr._write(state_path,
                              (json.dumps(indeterminate_state, indent=2, sort_keys=True) + '\n').encode('utf-8'))
                raise
            pub_seconds = round(time.monotonic() - pub_t0, 4)
        except BaseException as exc:
            exc._kuwaken_attempt = attempt_num
            exc._kuwaken_attempt_dir = str(attempt_dir)
            exc._kuwaken_phase = phase
            raise

        with contextlib.suppress(OSError, ValueError, d.Rejected):
            append_telemetry(directory, 'check', {
                'ts': completed_ts,
                'attempt': attempt_num,
                'status': report['status'],
                'duration_seconds': elapsed,
                'publication_seconds': pub_seconds,
                'exit_codes': [c['exit_code'] for c in check_results],
                'changed_count': len(all_changed),
                'reasons': reasons,
            })
        return report


def start_main(argv):
    """CLI handler for `kw mission start ...`."""
    if not argv or argv[0] in ('-h', '--help', 'help'):
        sys.stdout.write(START_USAGE)
        return 0
    as_json = False
    try:
        values = mr._options(
            argv,
            ('--repo', '--mission', '--mission-text', '--approver', '--hours'),
            ('--allow', '--check'),
            ('--init-baseline', '--json'),
        )
        as_json = bool(values.get('--json'))
        d.require('--mission-text' in values and values['--allow'] and values['--check'], 'USAGE')
        hours = mr._hours(values.get('--hours'), 72)
        res = start_local_mission(
            values.get('--repo', '.'),
            values['--mission-text'],
            values['--allow'],
            values['--check'],
            mission_dir=values.get('--mission'),
            approver=values.get('--approver'),
            hours=hours,
            init_baseline=bool(values.get('--init-baseline')),
        )
        if as_json:
            sys.stdout.write(_ui.dump_json(res))
        else:
            lines = [
                _ui.format_line('ok', 'Mission granted (local-first, POLICY_ONLY)'),
                _ui.format_line('ok', 'grant:   %s' % res['grant_sha256'][:16]),
                _ui.format_line('ok', 'base:    %s%s' % (res['base_sha'][:12],
                                                          ' (empty baseline initialized)' if res['baseline_initialized'] else '')),
                _ui.format_line('muted', 'mission: %s' % res['mission_dir']),
                _ui.format_line('muted', 'next:    run your native provider or edits, then run `kw check`'),
            ]
            sys.stdout.write('\n'.join(lines) + '\n')
        return 0
    except d.Rejected as exc:
        reason = str(exc)
        if reason == 'USAGE':
            sys.stderr.write(START_USAGE)
            return 2
        partial = bool(getattr(exc, '_kuwaken_partial', False))
        status_label = 'PARTIAL' if partial else 'BLOCKED'
        if as_json:
            sys.stdout.write(_ui.dump_json({'contract': START_CONTRACT, 'status': status_label, 'reasons': [reason]}))
        else:
            sys.stderr.write(_ui.format_line('fail', 'kw mission start: %s: %s' % (status_label, reason), stream=sys.stderr) + '\n')
            if partial:
                sys.stderr.write('Initialization stopped after partial mutation. Inspect git log and the mission '
                                 'directory before retrying in a fresh mission directory.\n')
            elif reason == 'UNBORN_HEAD_REQUIRES_BASELINE_AUTH':
                sys.stderr.write('Repository has no commits yet. Re-run with --init-baseline to authorize creating '
                                 'one initial empty baseline commit.\n')
            elif reason == 'STAGED_FILES_PRESENT_ON_UNBORN_HEAD':
                sys.stderr.write('Unstage existing files (`git reset`) before initializing an empty baseline commit.\n')
            elif reason == 'UNTRACKED_FILES_PRESENT':
                sys.stderr.write('Move, commit, or add pre-existing untracked files to .git/info/exclude so the '
                                 'baseline is clean before starting a mission.\n')
        return 1 if partial else 2
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt) as exc:
        reason = type(exc).__name__
        partial = bool(getattr(exc, '_kuwaken_partial', False))
        status_label = 'PARTIAL' if partial else 'BLOCKED'
        if as_json:
            sys.stdout.write(_ui.dump_json({'contract': START_CONTRACT, 'status': status_label, 'reasons': [reason]}))
        else:
            sys.stderr.write(_ui.format_line('fail', 'kw mission start: %s: %s' % (status_label, reason), stream=sys.stderr) + '\n')
        return 1 if partial else 2


def _emit_check_failure(exc, reason, *, as_json):
    attempt = getattr(exc, '_kuwaken_attempt', None)
    attempt_dir = getattr(exc, '_kuwaken_attempt_dir', None)
    phase = getattr(exc, '_kuwaken_phase', None)
    reasons = ['PUBLICATION_FAILED', reason] if phase == 'publication' else [reason]
    payload = {'contract': CHECK_CONTRACT, 'status': 'BLOCKED', 'reasons': reasons, 'assurance': m.ASSURANCE}
    if attempt is not None:
        payload['committed'] = False
        payload['attempt'] = attempt
        if attempt_dir is not None:
            payload['attempt_dir'] = attempt_dir
    if as_json:
        sys.stdout.write(_ui.dump_json(payload))
        return
    if attempt is not None:
        detail = 'publication failed: ' + reason if phase == 'publication' else reason
        msg = 'kw check: BLOCKED (attempt %d, verdict NOT committed; %s)' % (attempt, detail)
    else:
        msg = 'kw check: BLOCKED: %s' % reason
    sys.stderr.write(_ui.format_line('fail', msg, stream=sys.stderr) + '\n')


def main(argv):
    """CLI handler for `kw check ...`."""
    if argv and argv[0] in ('-h', '--help', 'help'):
        sys.stdout.write(CHECK_USAGE)
        return 0
    as_json = False
    verbose = False
    try:
        values = mr._options(argv, ('--repo', '--mission', '--timeout'), (), ('--json', '--verbose', '-v'))
        as_json = bool(values.get('--json'))
        verbose = bool(values.get('--verbose') or values.get('-v'))
        d.require(not (values.get('--verbose') and values.get('-v')), 'USAGE')
        timeout = mr._count(values.get('--timeout'), 300, 3600)
        report = run_check(values.get('--repo', '.'), values.get('--mission'), timeout=timeout)
    except d.Rejected as exc:
        reason = str(exc)
        if reason == 'USAGE':
            sys.stderr.write(CHECK_USAGE)
            return 2
        _emit_check_failure(exc, reason, as_json=as_json)
        return 2
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, KeyboardInterrupt) as exc:
        _emit_check_failure(exc, type(exc).__name__, as_json=as_json)
        return 2

    if as_json:
        sys.stdout.write(_ui.dump_json(report))
        return 0 if report['status'] == 'PASS' else 2

    passed = report['status'] == 'PASS'
    lines = [_ui.format_line('ok' if passed else 'fail',
                             'kw check: %s (attempt %d, %.2fs)' % (report['status'], report['attempt'], report['duration_seconds']))]
    for item in report['checks']:
        ok = item['exit_code'] == 0
        lines.append(_ui.format_line('ok' if ok else 'fail',
                                     'check: %s (exit=%d, %.2fs)' % (item['command'], item['exit_code'], item['duration_seconds'])))
    lines.append(_ui.format_line('ok' if not report['violation_paths'] and passed else 'warn',
                                 'changed: %d file(s)%s' % (
                                     len(report['changed_paths']),
                                     (' (' + ', '.join(report['changed_paths'][:5]) + (', ...' if len(report['changed_paths']) > 5 else '') + ')')
                                     if report['changed_paths'] else '')))
    for reason in report['reasons']:
        lines.append(_ui.format_line('fail', 'reason: ' + reason))
    for path in report['violation_paths']:
        lines.append(_ui.format_line('fail', 'violation: ' + ascii(path)))
    for vr in report['verifier_failure_reasons']:
        lines.append(_ui.format_line('fail', 'verifier: ' + str(vr)))
    lines.append(_ui.format_line('muted', 'result_sha256: ' + report['result_sha256']))
    if verbose:
        lines.append(_ui.format_line('muted', 'result: ' + report['result_path']))
        lines.append(_ui.format_line('muted', 'grant:  ' + report['grant_sha256']))
    lines.append(_ui.format_line('warn', 'scope: repository verification only; execution confinement is UNKNOWN (POLICY_ONLY)'))
    sys.stdout.write('\n'.join(lines) + '\n')
    return 0 if passed else 2
