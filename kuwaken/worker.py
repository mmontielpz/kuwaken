"""Headless coding-agent worker harness (`kw worker exec`, stdlib only).

Enforces C1 delegated authorization (`kuwaken-delegated-auth/1`) against a
separate `kuwaken-worker-spec/1` file outside the workspace, prevents replay
via exclusive run-identity creation (`O_CREAT | O_EXCL | O_NOFOLLOW`), executes
a bounded external coding agent (`codex`, `copilot`, or `codewhale`) with
process-group timeout cleanup, runs post-execution Git scope verification, and
writes an atomic `kuwaken-worker-receipt/1`.

Honest enforcement class: `post_execution_verification`. KUWAKEN does not
claim OS-level sandboxing; OS containment (e.g. Bubblewrap) is provided
externally by the orchestrator. Standalone `kw mission` Gate 1/2 interactive
`YES` remains unchanged.
"""

import contextlib
from datetime import datetime, timezone
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time

from . import __version__ as KUWAKEN_VERSION
from ._root import framework_root
from . import delivery as d
from . import safety
from . import mission_run
from . import worker_codewhale

SPEC_CONTRACT = 'kuwaken-worker-spec/1'
AUTH_CONTRACT = 'kuwaken-delegated-auth/1'
RECEIPT_CONTRACT = 'kuwaken-worker-receipt/1'
SCHEMA_VERSION = 1
ENFORCEMENT_CLASS = 'post_execution_verification'
SUPPORTED_PROVIDERS = ('codex', 'copilot', 'codewhale')

SPEC_REQUIRED_KEYS = frozenset((
    'schema_version', 'contract', 'run_id', 'provider', 'model',
    'workspace', 'objective', 'allowed_paths', 'protected_paths',
    'timeout_seconds', 'evidence_dir',
))
SPEC_OPTIONAL_KEYS = frozenset(('executable', 'wire_provider', 'task_id', 'decision_id'))

AUTH_REQUIRED_KEYS = frozenset((
    'schema_version', 'contract', 'issuer', 'run_id',
    'workspace_realpath', 'workspace_head_sha',
    'allowed_paths', 'protected_paths', 'provider',
    'issued_at', 'expires_at', 'max_seconds', 'max_output_bytes',
    'spec_sha256',
))
AUTH_OPTIONAL_KEYS = frozenset(('hmac_sha256',))

_RUN_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_EXCERPT_LIMIT = 2048
_SIGTERM_GRACE_SECONDS = 0.5

_STRIPPED_ENV_KEYS = (
    'KUWAKEN_AUTH_HMAC_KEY',
    'GH_TOKEN',
    'GITHUB_TOKEN',
    'GH_ENTERPRISE_TOKEN',
    'GITHUB_ENTERPRISE_TOKEN',
)

USAGE = (
    'usage: kw worker exec --spec SPEC --authorization AUTH --receipt RECEIPT\n'
    '       kw worker identity\n'
    '\n'
    'Execute a headless coding-agent worker under a separate delegated authorization,\n'
    'or print the deterministic KUWAKEN runtime identity JSON.\n'
    'Enforcement class: post_execution_verification (OS containment is external).\n'
    'See docs/WORKER_CONTRACT.md for schema and authorization requirements.\n'
)


def compute_runtime_digest():
    """Deterministic SHA-256 over sorted (rel_posix_path, sha256_hex) of kuwaken/*.py and scripts/verify_scope.py."""
    pkg_dir = Path(__file__).resolve().parent
    root = framework_root()
    entries = []
    for path in sorted(pkg_dir.glob('*.py'), key=lambda p: p.name):
        if path.is_file() and not path.is_symlink():
            entries.append([f'kuwaken/{path.name}', hashlib.sha256(path.read_bytes()).hexdigest()])
    verifier = root / 'scripts' / 'verify_scope.py'
    if verifier.is_file() and not verifier.is_symlink():
        entries.append(['scripts/verify_scope.py', hashlib.sha256(verifier.read_bytes()).hexdigest()])
    entries.sort(key=lambda item: item[0])
    return d.digest(entries)


def _detect_runtime_git_head():
    """Return Git HEAD commit SHA if framework_root() has a safely readable .git directory, else None."""
    from . import cli

    root = framework_root()
    located = cli._locate_git(root)
    if located is None:
        return None
    git_dir, common = located
    line = cli._first_line(cli._read_regular(git_dir, 'HEAD', limit=512))
    if line.startswith('ref:'):
        cand = line[len('ref:'):].strip(' ')
        if cli._ref_ok(cand):
            return cli._resolve_ref(git_dir, common, cand)
        return None
    return line if cli._oid_ok(line) else None


def runtime_identity():
    """Return canonical KUWAKEN runtime identity dictionary."""
    return {
        'name': 'kuwaken',
        'version': KUWAKEN_VERSION,
        'commit_or_digest': compute_runtime_digest(),
        'git_head': _detect_runtime_git_head(),
    }


def _err(text):
    sys.stderr.write(text + '\n')


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == value and abs(value) != float('inf'))


def _parse_timestamp(value, code):
    """Parse UTC ISO-8601 string or numeric Unix epoch seconds into float seconds."""
    if _is_number(value):
        return float(value)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith('Z'):
            raw = raw[:-1] + '+00:00'
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            raise d.Rejected(code) from None
        if dt.tzinfo is None:
            raise d.Rejected(code)
        return dt.astimezone(timezone.utc).timestamp()
    raise d.Rejected(code)


def _load_strict_json(path, missing_code, unsafe_code, invalid_code):
    """Load a regular, non-symlink JSON file rejecting duplicate keys and NaN/Infinity."""
    target = Path(os.path.abspath(str(path)))
    try:
        safe = d.safe_path(target)
    except FileNotFoundError:
        raise d.Rejected(missing_code) from None
    except d.Rejected:
        raise d.Rejected(unsafe_code) from None
    except OSError:
        raise d.Rejected(unsafe_code) from None
    try:
        st = safe.lstat()
    except FileNotFoundError:
        raise d.Rejected(missing_code) from None
    except OSError:
        raise d.Rejected(unsafe_code) from None
    d.require(stat.S_ISREG(st.st_mode), unsafe_code)
    try:
        data = d.load(safe)
    except FileNotFoundError:
        raise d.Rejected(missing_code) from None
    except d.Rejected as exc:
        reason = str(exc)
        if reason in ('UNSAFE_PATH', 'UNSAFE_FILE'):
            raise d.Rejected(unsafe_code) from None
        if reason == 'DUPLICATE_KEY':
            raise d.Rejected(invalid_code + '_DUPLICATE_KEY') from None
        raise d.Rejected(invalid_code) from None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        raise d.Rejected(invalid_code) from None
    d.require(isinstance(data, dict), invalid_code)
    return data, safe


def _is_within(child_real, parent_real):
    try:
        return os.path.commonpath([parent_real, child_real]) == parent_real
    except ValueError:
        return False


def _valid_scope_path(value):
    """Validate a repo-relative scope path (no absolute, traversal, .git, control chars)."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        return False
    if value.startswith('/') or '\\' in value or ':' in value or value != value.strip():
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    parts = value.rstrip('/').split('/')
    return all(part not in ('', '.', '..', '.git') for part in parts)


def _norm_scope_path(value):
    return value.rstrip('/')


def _paths_overlap(path_a, path_b):
    a = _norm_scope_path(path_a)
    b = _norm_scope_path(path_b)
    return a == b or b.startswith(a + '/') or a.startswith(b + '/')


def _path_matches_rule(rel_path, rule):
    p = _norm_scope_path(rel_path)
    r = _norm_scope_path(rule)
    return p == r or p.startswith(r + '/')


def _check_no_workspace_symlinks(workspace, rel_paths, code):
    """Reject symlinks along any existing path or ancestor inside workspace."""
    for rel in rel_paths:
        current = workspace
        for part in _norm_scope_path(rel).split('/'):
            current = current / part
            try:
                st = current.lstat()
            except FileNotFoundError:
                break
            except OSError:
                raise d.Rejected(code) from None
            d.require(not stat.S_ISLNK(st.st_mode), code)


def _git_clean(workspace, *args, ok=(0,)):
    git_bin = shutil.which('git')
    d.require(git_bin is not None, 'GIT_UNAVAILABLE')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(
        LC_ALL='C',
        GIT_TERMINAL_PROMPT='0',
        GIT_NO_REPLACE_OBJECTS='1',
        GIT_CONFIG_NOSYSTEM='1',
        GIT_CONFIG_GLOBAL=os.devnull,
    )
    try:
        done = subprocess.run(
            [git_bin, '--no-optional-locks', '-c', 'core.hooksPath=' + os.devnull,
             '-c', 'core.fsmonitor=false', '-C', str(workspace), *args],
            env=env, capture_output=True, timeout=30, check=False,
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise d.Rejected('GIT_OUTCOME_UNKNOWN') from None
    d.require(done.returncode in ok, 'GIT_FAILED')
    return done.stdout.decode('utf-8', 'strict')


EMPTY_TREE_SHA1 = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'


def _git_head_sha(workspace):
    sha = _git_clean(workspace, 'rev-parse', '--verify', 'HEAD', ok=(0, 128)).strip()
    if not sha:
        # Unborn HEAD (fresh `git init` workspace such as SHIKI's candidate copy).
        is_wt = _git_clean(workspace, 'rev-parse', '--is-inside-work-tree', ok=(0, 128)).strip()
        d.require(is_wt == 'true', 'WORKSPACE_HEAD_INVALID')
        return EMPTY_TREE_SHA1
    d.require(d.oid(sha), 'WORKSPACE_HEAD_INVALID')
    return sha


def _workspace_file_snapshot(workspace):
    """Deterministic {rel_posix_path: sha256_or_symlink} snapshot excluding .git/__pycache__/.codewhale."""
    snap = {}
    root = Path(workspace)
    ignore = {'.git', '__pycache__', '.codewhale'}
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = sorted(n for n in dirnames if n not in ignore)
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                snap[rel] = f'SYMLINK:{os.readlink(str(full))}'
            elif full.is_file():
                snap[rel] = hashlib.sha256(full.read_bytes()).hexdigest()
        for name in list(dirnames):
            full = Path(dirpath) / name
            if full.is_symlink():
                rel = full.relative_to(root).as_posix()
                snap[rel] = f'SYMLINK_DIR:{os.readlink(str(full))}'
                dirnames.remove(name)
    return snap


def _validate_spec(spec):
    keys = set(spec)
    d.require(SPEC_REQUIRED_KEYS.issubset(keys), 'SPEC_MISSING_FIELD')
    d.require(keys.issubset(SPEC_REQUIRED_KEYS | SPEC_OPTIONAL_KEYS), 'SPEC_UNKNOWN_FIELD')
    d.require(_is_int(spec['schema_version']) and spec['schema_version'] == SCHEMA_VERSION, 'SPEC_SCHEMA_INVALID')
    d.require(spec['contract'] == SPEC_CONTRACT, 'SPEC_CONTRACT_INVALID')
    d.require(isinstance(spec['run_id'], str) and _RUN_ID_RE.fullmatch(spec['run_id']) is not None, 'SPEC_RUN_ID_INVALID')
    d.require(spec['provider'] in SUPPORTED_PROVIDERS, 'SPEC_PROVIDER_INVALID')
    d.require(isinstance(spec['model'], str) and 0 < len(spec['model']) <= 256 and d.text(spec['model']), 'SPEC_MODEL_INVALID')
    d.require(isinstance(spec['workspace'], str) and bool(spec['workspace'].strip()), 'SPEC_WORKSPACE_INVALID')
    d.require(isinstance(spec['objective'], str) and 0 < len(spec['objective'].strip()) <= 65536, 'SPEC_OBJECTIVE_INVALID')
    d.require(isinstance(spec['allowed_paths'], list) and len(spec['allowed_paths']) > 0
              and all(_valid_scope_path(p) for p in spec['allowed_paths']), 'SPEC_ALLOWED_PATHS_INVALID')
    d.require(isinstance(spec['protected_paths'], list)
              and all(_valid_scope_path(p) for p in spec['protected_paths']), 'SPEC_PROTECTED_PATHS_INVALID')
    d.require(_is_number(spec['timeout_seconds']) and spec['timeout_seconds'] > 0, 'SPEC_TIMEOUT_INVALID')
    d.require(isinstance(spec['evidence_dir'], str) and bool(spec['evidence_dir'].strip()), 'SPEC_EVIDENCE_DIR_INVALID')
    if 'executable' in spec:
        d.require(isinstance(spec['executable'], str) and bool(spec['executable'].strip()), 'SPEC_EXECUTABLE_INVALID')
    if 'wire_provider' in spec:
        d.require(isinstance(spec['wire_provider'], str) and d.text(spec['wire_provider']), 'SPEC_WIRE_PROVIDER_INVALID')
    if 'task_id' in spec:
        d.require(isinstance(spec['task_id'], str) and 0 < len(spec['task_id']) <= 256 and d.text(spec['task_id']),
                  'SPEC_TASK_ID_INVALID')
    if 'decision_id' in spec:
        d.require(isinstance(spec['decision_id'], str) and 0 < len(spec['decision_id']) <= 256
                  and d.text(spec['decision_id']), 'SPEC_DECISION_ID_INVALID')
    for allowed in spec['allowed_paths']:
        for protected in spec['protected_paths']:
            d.require(not _paths_overlap(allowed, protected), 'SCOPE_PATH_OVERLAP')


def _validate_auth(auth, spec, workspace, spec_path, auth_path, now=None):
    keys = set(auth)
    d.require(AUTH_REQUIRED_KEYS.issubset(keys), 'AUTH_MISSING_FIELD')
    d.require(keys.issubset(AUTH_REQUIRED_KEYS | AUTH_OPTIONAL_KEYS), 'AUTH_UNKNOWN_FIELD')
    d.require(_is_int(auth['schema_version']) and auth['schema_version'] == SCHEMA_VERSION, 'AUTH_SCHEMA_INVALID')
    d.require(auth['contract'] == AUTH_CONTRACT, 'AUTH_CONTRACT_INVALID')
    d.require(isinstance(auth['issuer'], str) and d.text(auth['issuer']), 'AUTH_ISSUER_INVALID')
    d.require(isinstance(auth['run_id'], str) and _RUN_ID_RE.fullmatch(auth['run_id']) is not None, 'AUTH_RUN_ID_INVALID')
    d.require(auth['provider'] in SUPPORTED_PROVIDERS, 'AUTH_PROVIDER_INVALID')
    d.require(isinstance(auth['workspace_realpath'], str) and os.path.isabs(auth['workspace_realpath']),
              'AUTH_WORKSPACE_INVALID')
    d.require(d.oid(auth['workspace_head_sha']), 'AUTH_HEAD_SHA_INVALID')
    d.require(isinstance(auth['allowed_paths'], list) and len(auth['allowed_paths']) > 0
              and all(_valid_scope_path(p) for p in auth['allowed_paths']), 'AUTH_ALLOWED_PATHS_INVALID')
    d.require(isinstance(auth['protected_paths'], list)
              and all(_valid_scope_path(p) for p in auth['protected_paths']), 'AUTH_PROTECTED_PATHS_INVALID')
    d.require(_is_number(auth['max_seconds']) and auth['max_seconds'] > 0, 'AUTH_MAX_SECONDS_INVALID')
    d.require(_is_int(auth['max_output_bytes']) and auth['max_output_bytes'] > 0, 'AUTH_MAX_OUTPUT_BYTES_INVALID')
    d.require(isinstance(auth['spec_sha256'], str) and _SHA256_RE.fullmatch(auth['spec_sha256']) is not None,
              'AUTH_SPEC_SHA256_INVALID')

    # HMAC verification: enforced whenever KUWAKEN_AUTH_HMAC_KEY is set OR hmac_sha256 is present.
    env_key = os.environ.get('KUWAKEN_AUTH_HMAC_KEY')
    has_hmac = 'hmac_sha256' in auth
    if (env_key is not None and env_key != '') or has_hmac:
        d.require(bool(env_key), 'AUTH_HMAC_KEY_MISSING')
        d.require(has_hmac and isinstance(auth['hmac_sha256'], str)
                  and _SHA256_RE.fullmatch(auth['hmac_sha256']) is not None, 'AUTH_HMAC_INVALID')
        body = {k: v for k, v in auth.items() if k != 'hmac_sha256'}
        expected_mac = hmac.new(env_key.encode('utf-8'), d.canonical(body), hashlib.sha256).hexdigest()
        d.require(hmac.compare_digest(expected_mac, auth['hmac_sha256']), 'AUTH_HMAC_INVALID')

    # Location invariants: SPEC and AUTH must be outside workspace.
    ws_real = os.path.realpath(str(workspace))
    d.require(not _is_within(os.path.realpath(str(spec_path)), ws_real), 'SPEC_INSIDE_WORKSPACE')
    d.require(not _is_within(os.path.realpath(str(auth_path)), ws_real), 'AUTH_INSIDE_WORKSPACE')

    # Time window: issued_at < now < expires_at.
    issued_ts = _parse_timestamp(auth['issued_at'], 'AUTH_ISSUED_AT_INVALID')
    expires_ts = _parse_timestamp(auth['expires_at'], 'AUTH_EXPIRES_AT_INVALID')
    current_ts = time.time() if now is None else float(now)
    d.require(issued_ts < expires_ts, 'AUTH_WINDOW_INVALID')
    d.require(current_ts > issued_ts, 'AUTH_NOT_YET_VALID')
    d.require(current_ts < expires_ts, 'AUTH_EXPIRED')

    # Binding between AUTH, SPEC, and workspace state.
    d.require(auth['workspace_realpath'] == ws_real, 'AUTH_WORKSPACE_MISMATCH')
    head_sha = _git_head_sha(workspace)
    d.require(auth['workspace_head_sha'] == head_sha, 'AUTH_HEAD_SHA_MISMATCH')
    d.require(hmac.compare_digest(d.digest(spec), auth['spec_sha256']), 'AUTH_SPEC_SHA256_MISMATCH')
    d.require(auth['run_id'] == spec['run_id'], 'AUTH_RUN_ID_MISMATCH')
    d.require(auth['provider'] == spec['provider'], 'AUTH_PROVIDER_MISMATCH')
    d.require(auth['allowed_paths'] == spec['allowed_paths'], 'AUTH_ALLOWED_PATHS_MISMATCH')
    d.require(auth['protected_paths'] == spec['protected_paths'], 'AUTH_PROTECTED_PATHS_MISMATCH')
    d.require(spec['timeout_seconds'] <= auth['max_seconds'], 'AUTH_TIMEOUT_EXCEEDED')


def _ensure_safe_dir(path, code):
    """Ensure directory exists without traversing or creating symlinks."""
    target = Path(os.path.abspath(str(path)))
    current = Path(target.anchor)
    for part in target.parts[1:]:
        current = current / part
        try:
            st = current.lstat()
        except FileNotFoundError:
            current.mkdir(mode=0o700)
            continue
        except OSError:
            raise d.Rejected(code) from None
        d.require(stat.S_ISDIR(st.st_mode), code)
    return target


def _claim_run_identity(evidence_dir, run_id, provider, spec_sha256):
    """Create `<evidence_dir>/worker-run-<run_id>.json` exclusively to prevent replay."""
    marker = evidence_dir / f'worker-run-{run_id}.json'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(marker), flags, 0o600)
    except FileExistsError:
        raise d.Rejected('WORKER_REPLAY_DENIED') from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise d.Rejected('EVIDENCE_UNSAFE_PATH') from None
        raise d.Rejected('WORKER_MARKER_FAILED') from None
    payload = {
        'schema_version': SCHEMA_VERSION,
        'contract': 'kuwaken-worker-run-marker/1',
        'run_id': run_id,
        'provider': provider,
        'spec_sha256': spec_sha256,
        'started_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'pid': os.getpid(),
    }
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write((json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + '\n').encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise d.Rejected('WORKER_MARKER_FAILED') from None
    return marker


def _atomic_write_json(path, payload):
    """Write JSON atomically via O_EXCL temp file + fsync + os.replace + parent dir fsync."""
    target = Path(os.path.abspath(str(path)))
    _ensure_safe_dir(target.parent, 'RECEIPT_DIR_UNSAFE')
    try:
        st = target.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        raise d.Rejected('RECEIPT_PATH_UNSAFE') from None
    else:
        d.require(stat.S_ISREG(st.st_mode), 'RECEIPT_PATH_UNSAFE')

    tmp = target.parent / f'.{target.name}.{os.getpid()}.{time.time_ns()}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            raw = (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(tmp), str(target))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(str(tmp))
        raise
    with contextlib.suppress(OSError):
        dir_fd = os.open(str(target.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def _write_log_file(path, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _resolve_provider_executable(provider, spec):
    override = spec.get('executable')
    if override:
        found = override if os.path.isabs(override) else shutil.which(override)
        d.require(bool(found) and os.path.isfile(found) and os.access(found, os.X_OK),
                  'PROVIDER_EXECUTABLE_NOT_FOUND')
        return os.path.abspath(found)
    env_override = (os.environ.get(f'KUWAKEN_WORKER_{provider.upper()}_BIN')
                    or os.environ.get(f'KUWAKEN_{provider.upper()}_BIN'))
    if env_override:
        found = env_override if os.path.isabs(env_override) else shutil.which(env_override)
        d.require(bool(found) and os.path.isfile(found) and os.access(found, os.X_OK),
                  'PROVIDER_EXECUTABLE_NOT_FOUND')
        return os.path.abspath(found)
    found = shutil.which(provider)
    d.require(bool(found), 'PROVIDER_EXECUTABLE_NOT_FOUND')
    return os.path.abspath(found)


def _sanitized_child_env():
    env = dict(os.environ)
    for key in _STRIPPED_ENV_KEYS:
        env.pop(key, None)
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def _probe_agent_version(provider, exe, env):
    args = [exe, '--no-auto-update', '--version'] if provider == 'copilot' else [exe, '--version']
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=5, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return 'UNKNOWN'
    if done.returncode != 0:
        return 'UNKNOWN'
    first = (done.stdout or '').split('\n', 1)[0].strip()
    return first[:256] if first else 'UNKNOWN'


def _build_worker_prompt(spec):
    return (
        f"Objective: {spec['objective']}\n"
        f"Allowed paths: {json.dumps(spec['allowed_paths'])}\n"
        f"Protected paths (do not modify): {json.dumps(spec['protected_paths'])}\n"
        'Do not run git commit, git push, or PR creation commands.'
    )


def _build_provider_argv(provider, exe, spec, prompt, copilot_usage_path=None):
    model = spec['model']
    if provider == 'codewhale':
        return worker_codewhale.build_codewhale_argv(
            model=model,
            prompt=prompt,
            provider=spec.get('wire_provider', 'deepseek'),
            executable=exe,
        )
    if provider == 'codex':
        argv = [exe, 'exec', '--ephemeral', '--json', '--sandbox', 'workspace-write']
        if model:
            argv += ['--model', model]
        argv.append(prompt)
        return argv
    if provider == 'copilot':
        argv = [exe, '--no-auto-update', '--output-format', 'json']
        if copilot_usage_path is not None:
            argv += ['--usage-output-file', str(copilot_usage_path)]
        for deny in ('shell(git push:*)', 'shell(git commit:*)', 'shell(gh pr:*)', 'shell(copilot:*)'):
            argv += ['--deny-tool', deny]
        if model:
            argv += ['--model', model]
        argv += ['-p', prompt]
        return argv
    raise d.Rejected('SPEC_PROVIDER_INVALID')


def _run_bounded_subprocess(argv, cwd, env, timeout_seconds, max_output_bytes, interrupted=lambda: None):
    """Run subprocess in its own process group with bounded capture and SIGTERM->SIGKILL timeout."""
    started = time.monotonic()
    deadline = started + float(timeout_seconds)
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    stdout_truncated = False
    stderr_truncated = False
    timed_out = False

    signum = interrupted()
    if signum:
        return {
            'exit_code': -signum,
            'timed_out': False,
            'elapsed_seconds': round(time.monotonic() - started, 6),
            'stdout': b'',
            'stderr': b'',
            'stdout_truncated': False,
            'stderr_truncated': False,
        }

    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    sel = selectors.DefaultSelector()
    open_streams = {}
    for name, stream in (('stdout', proc.stdout), ('stderr', proc.stderr)):
        os.set_blocking(stream.fileno(), False)
        sel.register(stream, selectors.EVENT_READ, data=name)
        open_streams[name] = stream

    def _drain_ready(wait_timeout):
        nonlocal stdout_truncated, stderr_truncated
        if not open_streams:
            return
        events = sel.select(timeout=max(0.0, wait_timeout))
        for key, _ in events:
            name = key.data
            stream = key.fileobj
            try:
                chunk = os.read(stream.fileno(), 8192)
            except BlockingIOError:
                continue
            except OSError:
                chunk = b''
            if not chunk:
                sel.unregister(stream)
                open_streams.pop(name, None)
                with contextlib.suppress(OSError):
                    stream.close()
                continue
            buf = stdout_buf if name == 'stdout' else stderr_buf
            remaining = max_output_bytes - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
            if len(chunk) > max(0, remaining):
                if name == 'stdout':
                    stdout_truncated = True
                else:
                    stderr_truncated = True

    try:
        while interrupted() or open_streams or proc.poll() is None:
            now = time.monotonic()
            if interrupted() or now >= deadline:
                timed_out = not interrupted()
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(proc.pid, signal.SIGTERM)
                grace_end = time.monotonic() + _SIGTERM_GRACE_SECONDS
                while time.monotonic() < grace_end:
                    _drain_ready(min(0.05, grace_end - time.monotonic()))
                    if proc.poll() is not None and not open_streams and not interrupted():
                        break
                    if not open_streams:
                        time.sleep(0.01)
                # The leader and streams can disappear while descendants remain.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                # Final non-blocking drain after process exit.
                for _ in range(8):
                    if not open_streams:
                        break
                    _drain_ready(0.01)
                break
            slice_wait = min(0.05, deadline - now)
            if open_streams:
                _drain_ready(slice_wait)
            else:
                time.sleep(min(0.02, slice_wait))
        exit_code = proc.wait()
        if interrupted():
            exit_code = -interrupted()
            timed_out = False
    finally:
        # Also clean up descendants after a normal leader exit.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        if sys.platform.startswith('linux'):
            # SIGKILL delivery is asynchronous. Ignore zombies, which cannot
            # execute and may be awaiting reaping by an external parent.
            while _group_has_live_processes(proc.pid):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                time.sleep(0.01)
        for stream in list(open_streams.values()):
            with contextlib.suppress(Exception):
                sel.unregister(stream)
            with contextlib.suppress(OSError):
                stream.close()
        sel.close()

    elapsed = round(time.monotonic() - started, 6)
    return {
        'exit_code': exit_code,
        'timed_out': timed_out,
        'elapsed_seconds': elapsed,
        'stdout': bytes(stdout_buf),
        'stderr': bytes(stderr_buf),
        'stdout_truncated': stdout_truncated,
        'stderr_truncated': stderr_truncated,
    }


def _group_has_live_processes(pgid):
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / 'stat').read_bytes().rsplit(b')', 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if int(fields[2]) == pgid and fields[0] not in (b'Z', b'X'):
            return True
    return False


def _extract_codex_resolved_model(stdout_text):
    for line in stdout_text.splitlines():
        if not line.strip():
            continue
        with contextlib.suppress(ValueError):
            ev = json.loads(line)
            if isinstance(ev, dict) and isinstance(ev.get('model'), str) and ev['model']:
                return ev['model']
    return None


def _parse_provider_observations(provider, spec, stdout_path, stdout_text, timed_out, stdout_truncated,
                                 copilot_usage_path=None, copilot_usage_before=None):
    """Normalize provider usage, cost, denials, uncertainty, and resolved model."""
    usage = None
    usage_status = 'unknown'
    reported_cost_usd = None
    runtime_denials = 0
    resolved_model = None

    if provider == 'codex':
        parsed = mission_run._parse_codex_usage(stdout_path)
        resolved_model = _extract_codex_resolved_model(stdout_text)
        if isinstance(parsed, dict):
            usage = {
                'input_tokens': parsed.get('input_tokens'),
                'output_tokens': parsed.get('output_tokens'),
                'cache_hit_tokens': parsed.get('cached_input_tokens'),
                'cache_write_tokens': parsed.get('cache_write_input_tokens'),
                'reasoning_tokens': parsed.get('reasoning_output_tokens'),
            }
            usage_status = 'partial' if (timed_out or stdout_truncated) else 'observed'
    elif provider == 'copilot':
        raw_usage, status_str, denials = mission_run._parse_copilot_observations(
            stdout_path, str(copilot_usage_path), copilot_usage_before,
        )
        runtime_denials = denials
        if isinstance(raw_usage, dict):
            usage = dict(raw_usage)
            usage_status = 'partial' if (timed_out or stdout_truncated) else 'observed'
        elif status_str.startswith(('STALE', 'INVALID')):
            usage_status = 'invalid'
    elif provider == 'codewhale':
        wire_provider = spec.get('wire_provider', 'deepseek')
        expected_model = spec['model']
        if timed_out or stdout_truncated:
            partial = worker_codewhale.parse_codewhale_partial_stream(stdout_text, wire_provider, expected_model)
            if partial is not None:
                usage = partial['usage']
                usage_status = 'partial'
                reported_cost_usd = worker_codewhale.compute_codewhale_cost_usd(partial['usage'], partial['pricing'])
            elif stdout_truncated:
                usage_status = 'truncated_native_output'
        else:
            try:
                acct = worker_codewhale.parse_codewhale_stream(stdout_text, wire_provider, expected_model)
                usage = acct['usage']
                usage_status = 'complete'
                reported_cost_usd = worker_codewhale.compute_codewhale_cost_usd(acct['usage'], acct['pricing'])
                resolved_model = expected_model
            except worker_codewhale.CodeWhaleAccountingError:
                partial = worker_codewhale.parse_codewhale_partial_stream(stdout_text, wire_provider, expected_model)
                if partial is not None:
                    usage = partial['usage']
                    usage_status = 'partial'
                    reported_cost_usd = worker_codewhale.compute_codewhale_cost_usd(
                        partial['usage'], partial['pricing'],
                    )
                else:
                    usage_status = 'rejected_native_accounting'

    return usage, usage_status, reported_cost_usd, runtime_denials, resolved_model


def _post_execution_scope_check(
    workspace, expected_head_sha, allowed_paths, protected_paths, before_snapshot=None
):
    """Post-execution Git diff and HEAD verification (enforcement_class: post_execution_verification)."""
    head_after = _git_head_sha(workspace)
    head_unchanged = (head_after == expected_head_sha)

    if expected_head_sha == EMPTY_TREE_SHA1 and before_snapshot is not None:
        after_snapshot = _workspace_file_snapshot(workspace)
        changed = {
            p for p in (set(before_snapshot) | set(after_snapshot))
            if before_snapshot.get(p) != after_snapshot.get(p)
        }
    else:
        status_out = _git_clean(workspace, 'status', '--porcelain', '--untracked-files=all', '--no-renames', '-z')
        changed = {item[3:] for item in status_out.split('\0') if len(item) >= 4}
        if not head_unchanged and expected_head_sha != EMPTY_TREE_SHA1:
            diff_out = _git_clean(workspace, 'diff', '--name-only', '-z', expected_head_sha, head_after)
            changed.update(item for item in diff_out.split('\0') if item)

    changed_paths = sorted(changed)
    symlink_violations = sorted(
        p for p in changed_paths if (Path(workspace) / p).is_symlink()
    )
    protected_violations = sorted(
        p for p in changed_paths if any(_path_matches_rule(p, rule) for rule in protected_paths)
    )
    out_of_scope_paths = sorted(
        p for p in changed_paths if not any(_path_matches_rule(p, rule) for rule in allowed_paths)
    )
    status = 'PASS' if (
        head_unchanged and not out_of_scope_paths and not protected_violations and not symlink_violations
    ) else 'BLOCKED'
    return {
        'ran': True,
        'status': status,
        'changed_paths': changed_paths,
        'out_of_scope_paths': out_of_scope_paths,
        'protected_violations': protected_violations,
        'symlink_violations': symlink_violations,
        'head_unchanged': head_unchanged,
    }


def _excerpt(text, secret=None):
    cleaned = text
    if secret:
        cleaned = cleaned.replace(secret, '[REDACTED]')
    if len(cleaned) <= _EXCERPT_LIMIT:
        return cleaned
    return cleaned[:_EXCERPT_LIMIT]


def exec_worker(spec_path, auth_path, receipt_path, now=None):
    """Validate delegated authorization, run the bounded worker, and write an atomic receipt."""
    received_signal = None
    previous_handlers = {}

    def record_signal(signum, frame):
        nonlocal received_signal
        if received_signal is None:
            received_signal = signum

    try:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.signal(signum, record_signal)
        receipt = _exec_worker(spec_path, auth_path, receipt_path, now, lambda: received_signal)
        if received_signal:
            receipt.update(exit_code=-received_signal, timed_out=False, uncertainty='ambiguous_outcome')
        _atomic_write_json(receipt_path, receipt)
        if received_signal and (receipt['exit_code'] != -received_signal
                                or receipt['timed_out'] or receipt['uncertainty'] != 'ambiguous_outcome'):
            receipt.update(exit_code=-received_signal, timed_out=False, uncertainty='ambiguous_outcome')
            _atomic_write_json(receipt_path, receipt)
        return receipt
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def _exec_worker(spec_path, auth_path, receipt_path, now, interrupted):
    spec, safe_spec = _load_strict_json(spec_path, 'SPEC_MISSING', 'SPEC_UNSAFE_PATH', 'SPEC_INVALID_JSON')
    _validate_spec(spec)

    auth, safe_auth = _load_strict_json(auth_path, 'AUTH_MISSING', 'AUTH_UNSAFE_PATH', 'AUTH_INVALID_JSON')
    auth_sha256 = hashlib.sha256(d.read(safe_auth)).hexdigest()

    # Validate workspace is an existing non-symlink directory.
    try:
        workspace = d.safe_path(spec['workspace'])
    except FileNotFoundError:
        raise d.Rejected('WORKSPACE_MISSING') from None
    except (d.Rejected, OSError):
        raise d.Rejected('WORKSPACE_UNSAFE_PATH') from None
    try:
        ws_st = workspace.lstat()
    except FileNotFoundError:
        raise d.Rejected('WORKSPACE_MISSING') from None
    except OSError:
        raise d.Rejected('WORKSPACE_UNSAFE_PATH') from None
    d.require(stat.S_ISDIR(ws_st.st_mode), 'WORKSPACE_NOT_DIRECTORY')

    _check_no_workspace_symlinks(workspace, spec['allowed_paths'] + spec['protected_paths'], 'SCOPE_SYMLINK_REJECTED')
    _validate_auth(auth, spec, workspace, safe_spec, safe_auth, now=now)

    # Ensure evidence_dir is safe and outside workspace.
    evidence_dir = _ensure_safe_dir(spec['evidence_dir'], 'EVIDENCE_DIR_UNSAFE')
    ws_real = os.path.realpath(str(workspace))
    d.require(not _is_within(os.path.realpath(str(evidence_dir)), ws_real), 'EVIDENCE_INSIDE_WORKSPACE')

    # Ensure receipt_path is not a symlink (nor under symlink ancestors) and is outside workspace.
    receipt_target = Path(os.path.abspath(str(receipt_path)))
    current = Path(receipt_target.anchor)
    for part in receipt_target.parent.parts[1:]:
        current = current / part
        try:
            st = current.lstat()
        except FileNotFoundError:
            break
        except OSError:
            raise d.Rejected('RECEIPT_DIR_UNSAFE') from None
        d.require(stat.S_ISDIR(st.st_mode), 'RECEIPT_DIR_UNSAFE')
    try:
        rec_st = receipt_target.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        raise d.Rejected('RECEIPT_PATH_UNSAFE') from None
    else:
        d.require(stat.S_ISREG(rec_st.st_mode), 'RECEIPT_PATH_UNSAFE')
    d.require(
        not _is_within(os.path.realpath(str(receipt_target)), ws_real)
        and not _is_within(os.path.realpath(str(receipt_target.parent)), ws_real),
        'RECEIPT_INSIDE_WORKSPACE',
    )

    # Validate executable before claiming run identity? No: check executable first or claim identity before Popen.
    exe = _resolve_provider_executable(spec['provider'], spec)

    # Non-replay identity: exclusive create before spawning any subprocess.
    run_id = spec['run_id']
    provider = spec['provider']
    marker_path = _claim_run_identity(evidence_dir, run_id, provider, auth['spec_sha256'])

    hmac_secret = os.environ.get('KUWAKEN_AUTH_HMAC_KEY') or None
    child_env = _sanitized_child_env()
    agent_version = _probe_agent_version(provider, exe, child_env)

    prompt = _build_worker_prompt(spec)
    copilot_usage_path = None
    copilot_usage_before = None
    if provider == 'copilot':
        from .cli import _usage_fingerprint
        copilot_usage_path = evidence_dir / f'worker-copilot-usage-{run_id}.json'
        copilot_usage_before = _usage_fingerprint(str(copilot_usage_path))

    before_snapshot = (
        _workspace_file_snapshot(workspace)
        if auth['workspace_head_sha'] == EMPTY_TREE_SHA1
        else None
    )
    argv = _build_provider_argv(provider, exe, spec, prompt, copilot_usage_path=copilot_usage_path)
    run_result = _run_bounded_subprocess(
        argv=argv,
        cwd=workspace,
        env=child_env,
        timeout_seconds=spec['timeout_seconds'],
        max_output_bytes=auth['max_output_bytes'],
        interrupted=interrupted,
    )

    stdout_path = evidence_dir / f'worker-stdout-{run_id}.log'
    stderr_path = evidence_dir / f'worker-stderr-{run_id}.log'
    _write_log_file(stdout_path, run_result['stdout'])
    _write_log_file(stderr_path, run_result['stderr'])

    stdout_text = run_result['stdout'].decode('utf-8', errors='replace')
    stderr_text = run_result['stderr'].decode('utf-8', errors='replace')

    usage, usage_status, reported_cost_usd, runtime_denials, resolved_model = _parse_provider_observations(
        provider=provider,
        spec=spec,
        stdout_path=stdout_path,
        stdout_text=stdout_text,
        timed_out=run_result['timed_out'] or bool(interrupted()),
        stdout_truncated=run_result['stdout_truncated'],
        copilot_usage_path=copilot_usage_path,
        copilot_usage_before=copilot_usage_before,
    )

    if run_result['timed_out'] or run_result['exit_code'] < 0:
        uncertainty = 'ambiguous_outcome'
    elif (run_result['stdout_truncated']
          or usage_status in ('partial', 'truncated_native_output', 'rejected_native_accounting')):
        uncertainty = 'partial_usage'
    else:
        uncertainty = 'none'

    scope_check = _post_execution_scope_check(
        workspace=workspace,
        expected_head_sha=auth['workspace_head_sha'],
        allowed_paths=spec['allowed_paths'],
        protected_paths=spec['protected_paths'],
        before_snapshot=before_snapshot,
    )

    evidence_refs = [str(marker_path), str(stdout_path), str(stderr_path)]
    if copilot_usage_path is not None and copilot_usage_path.is_file():
        evidence_refs.append(str(copilot_usage_path))

    receipt = {
        'schema_version': SCHEMA_VERSION,
        'contract': RECEIPT_CONTRACT,
        'run_id': run_id,
        'kuwaken_version': KUWAKEN_VERSION,
        'kuwaken_commit': compute_runtime_digest(),
        'auth_sha256': auth_sha256,
        'workspace_head_sha': auth['workspace_head_sha'],
        'task_id': spec.get('task_id'),
        'decision_id': spec.get('decision_id'),
        'provider': provider,
        'agent_version': agent_version,
        'requested_model': spec['model'],
        'resolved_model': resolved_model,
        'exit_code': run_result['exit_code'],
        'timed_out': run_result['timed_out'],
        'elapsed_seconds': run_result['elapsed_seconds'],
        'usage': usage,
        'usage_status': usage_status,
        'reported_cost_usd': reported_cost_usd,
        'uncertainty': uncertainty,
        'runtime_denials': runtime_denials,
        'scope_check': scope_check,
        'enforcement_class': ENFORCEMENT_CLASS,
        'stdout_excerpt': _excerpt(stdout_text, secret=hmac_secret),
        'stderr_excerpt': _excerpt(stderr_text, secret=hmac_secret),
        'evidence_refs': evidence_refs,
    }

    return receipt


def _parse_exec_args(args):
    spec = auth = receipt = None
    items = list(args)
    while items:
        flag = items.pop(0)
        if flag == '--spec' and items and spec is None:
            spec = items.pop(0)
        elif flag == '--authorization' and items and auth is None:
            auth = items.pop(0)
        elif flag == '--receipt' and items and receipt is None:
            receipt = items.pop(0)
        else:
            return None
    if not (spec and auth and receipt):
        return None
    return spec, auth, receipt


def main(rest):
    if not rest or rest[0] in ('-h', '--help', 'help'):
        sys.stdout.write(USAGE)
        return 0 if rest else 2
    sub = rest[0]
    if sub == 'identity':
        if len(rest) == 2 and rest[1] in ('-h', '--help'):
            sys.stdout.write(USAGE)
            return 0
        if len(rest) != 1:
            _err('usage: kw worker identity')
            return 2
        sys.stdout.write(json.dumps(runtime_identity(), sort_keys=True, allow_nan=False) + '\n')
        return 0
    if sub != 'exec':
        _err(f'kw worker: unknown subcommand {sub!r}')
        sys.stderr.write(USAGE)
        return 2
    if len(rest) == 2 and rest[1] in ('-h', '--help'):
        sys.stdout.write(USAGE)
        return 0
    _err('kw worker exec: BLOCKED: %s (GHSA-5hj5-xmjj-r779)' % safety.HEADLESS)
    return 2
    parsed = _parse_exec_args(rest[1:])
    if parsed is None:
        _err('usage: kw worker exec --spec SPEC --authorization AUTH --receipt RECEIPT')
        return 2
    spec_path, auth_path, receipt_path = parsed
    try:
        receipt = exec_worker(spec_path, auth_path, receipt_path)
    except d.Rejected as exc:
        _err(f'kw worker exec: BLOCKED: {exc}')
        return 2
    except OSError as exc:
        _err(f'kw worker exec: BLOCKED: {exc.__class__.__name__}')
        return 2
    if receipt['scope_check']['status'] != 'PASS' or receipt['timed_out']:
        return 2
    if receipt['exit_code'] != 0:
        return 1
    return 0
