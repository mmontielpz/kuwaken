"""AI-SDLC Lite V2 command line (stdlib only, no network).

Commands:
  verify | baseline | seal | codes   pass straight through to scripts/verify_scope.py (same stdout, stderr, exit codes)
  doctor [--repo PATH | preflight [--declared L=V] [--path P]] read-only environment check or bounded capability preflight
  status [--repo PATH]                read-only description of a repository's HEAD and active task pointer
  adapter list|validate|matrix        read-only provider adapter declarations (declarative; nothing is executed)
  init                               set up offline Skills in the current Git repository
  measure new|import|validate|...    offline measurement records (EXPERIMENTAL; writes only a named new file)

Boundaries (honest):
  * This CLI wraps the verifier; it adds no verification logic. The verifier detects after the fact and
    prevents nothing. This CLI does not sandbox, authorize or stop an agent, and claims no native enforcement.
  * Passthrough never executes commands named in a result contract (the verifier does not either).
  * doctor and status write nothing and use no network. status never invokes Git, because Git configuration
    can name programs to run; it reads a few plain files instead.
  * status treats every byte of the target repository's Git metadata as untrusted. It prints only a branch name
    that passed strict ref-name validation and an object id that is 40 or 64 lowercase hex digits. Anything else
    is reported as UNKNOWN, and file contents are never echoed. Reads are limited to regular, non-symlink files
    below a validated Git directory. Externally sourced display text (branch names, task pointers) containing
    control, format, surrogate, private-use, line or paragraph separator, replacement or non-ASCII space characters
    is never printed; look-alike letters from different scripts are not detected.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

from ._root import framework_root

__all__ = ['main', 'ROOT', 'VERIFIER']

# Resolved from this module's location (source checkout or bundled _framework), never from cwd.
ROOT = framework_root()
VERIFIER = ROOT / 'scripts' / 'verify_scope.py'
PASSTHROUGH = ('verify', 'baseline', 'seal', 'codes')
REQUIRED_FILES = (
    'scripts/verify_scope.py',
    'RESULT_CONTRACT.md',
    'AGENTS.md',
    'WORKFLOW.md',
    'templates/RESULT.md',
    '.agents/skills/kuwaken/SKILL.md',
)
MIN_PYTHON = (3, 9)
SKILL_SCOPES = (
    ('project-agents', ('.agents', 'skills')),
    ('project-claude', ('.claude', 'skills')),
    ('project-github', ('.github', 'skills')),
)
USAGE = (
    'usage: python3 -m kuwaken <command> [args]\n'
    '  verify|baseline|seal|codes   run scripts/verify_scope.py with the same arguments (verify supports --format summary|json)\n'
    '  doctor                       read-only environment and framework check\n'
    '  status [--repo PATH]         read-only HEAD and active-task report\n'
    '  codex                        launch native Codex with checked mission scope\n'
    '  adapter list|validate|matrix read-only provider adapter declarations (see adapters/README.md)\n'
    '  delivery plan|verify|report|execute|recover  delivery preflight, local commit, and observe-only recovery (docs/DELIVERY_CONTRACT.md)\n'
    '  mission prepare|grant|resume|accept|status  one mission from preparation through verified closure (docs/DELIVERY_EXECUTOR.md)\n'
    '  result-template --repo PATH --out F [--baseline-record F] generate fail-closed result.json template\n'
    '  init                        set up offline Skills in the current Git repository\n'
    '  experience validate --journal F  EXPERIMENTAL offline Experience journal check (read-only)\n'
    '  measure new|import|validate|aggregate|export  EXPERIMENTAL offline measurement records\n'
    '  --version                    print the installed CLI version\n'
)
DELIVERY_USAGE = (
    'usage: kuwaken delivery <command> [args]\n'
    '  plan --repo PATH --input REQUEST     create a delivery plan\n'
    '  verify --repo PATH --input PLAN      verify a delivery plan\n'
    '  report --repo PATH --input PLAN      report delivery readiness\n'
    '  execute [--native] --repo PATH --input PLAN --journal FILE\n'
    '      --author-name NAME --author-email EMAIL [--attempt 1-9]\n'
    '      [--mission DIR] [--candidate SHA]  (native only, after the other flags)\n'
    '  recover --repo PATH --journal FILE --repository ID --branch BRANCH\n'
    '\n'
    'Execute requires approval. Keep the journal outside the repository.\n'
    'Recover reconciles the journal against observed Git state.\n'
    'See docs/DELIVERY_CONTRACT.md for input formats and delivery rules.\n'
)
HEX = frozenset('0123456789abcdef')
BAD_REF_CHARS = frozenset(' \\:?[^~*\x7f')
# Unicode general categories that can drive a terminal or spoof output: control, format (zero-width, bidi, tags),
# surrogate, private use, line and paragraph separators, and space separators (checked separately for U+0020).
UNSAFE_CATEGORIES = frozenset(('Cc', 'Cf', 'Cs', 'Co', 'Zl', 'Zp', 'Zs'))


def _err(text):
    sys.stderr.write(text + '\n')


def _passthrough(command, rest):
    """Run the existing verifier unchanged; stdout and stderr are inherited, so nothing is rewritten."""
    if not sys.executable:
        _err('kuwaken: BLOCKED: no Python interpreter path is available (sys.executable is empty).')
        return 2
    if VERIFIER.is_symlink() or not VERIFIER.is_file():
        _err(f'kuwaken: BLOCKED: verifier not found as a regular file: {VERIFIER}')
        return 2
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        completed = subprocess.run([sys.executable, '-B', str(VERIFIER), command, *rest])
    except OSError as exc:
        _err(f'kuwaken: BLOCKED: could not start the verifier: {exc.__class__.__name__}')
        return 2
    if completed.returncode < 0:
        _err(f'kuwaken: BLOCKED: verifier ended by signal {-completed.returncode}.')
        return 2
    return completed.returncode


def _git_version():
    """Return the first line of `git --version`, or None. Reads no repository, so no repository config can run."""
    exe = shutil.which('git')
    if not exe:
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    try:
        out = subprocess.run([exe, '--version'], capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    line = out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else ''
    return line or None


def _skill_inventory(cwd):
    """Inventory regular project Skill markers without reading global provider configuration."""
    from .adapters import _read_limited, _regular_file

    rows = []
    actions = []
    markers = set()
    for scope, parts in SKILL_SCOPES:
        base = cwd.joinpath(*parts)
        if not all(_safe_dir(cwd.joinpath(*parts[:depth])) for depth in range(1, len(parts) + 1)):
            continue
        try:
            names = sorted(item.name for item in base.iterdir())
        except OSError:
            rows.append(f'skill inventory {scope}: UNKNOWN (directory unreadable)')
            continue
        for name in names:
            if not _display_safe(name):
                continue
            marker = _regular_file(cwd, (*parts, name, 'SKILL.md'))
            if marker is None:
                continue
            content = _read_limited(marker)
            digest = hashlib.sha256(content).hexdigest() if content is not None else 'UNKNOWN'
            legacy = name == 'ai-sdlc-lite'
            rows.append(f'skill {scope} {name}: PRESENT sha256={digest} legacy={"yes" if legacy else "no"}')
            markers.add(marker.relative_to(cwd))
            if legacy:
                directory = marker.parent.relative_to(cwd).as_posix()
                actions.append(
                    f'action: back up legacy skill {directory} before owner-run retirement (POSIX shell): '
                    f'backup=$(mktemp -d) && cp -RP {directory} "$backup/" && printf "%s\\n" "$backup"')
    return rows + actions, markers


def _provider_discovery(markers):
    from .initializer import NATIVE_LAUNCHERS
    from .adapters import SKILL_SOURCE

    rows = []
    for launcher, (provider, target) in NATIVE_LAUNCHERS.items():
        state = 'INSTALLED' if shutil.which(launcher, path=os.environ.get('PATH', '')) else 'ABSENT'
        marker = Path(SKILL_SOURCE)
        if target == 'claude-code':
            marker = Path('.claude', *marker.parts[1:])
        skill = 'PRESENT' if marker in markers else 'NOT_SEEN'
        qualification = 'PENDING_M05' if provider == 'copilot' else 'UNKNOWN'
        rows.append(f'provider {provider}: {state} launcher={launcher} project_skill={skill} '
                    f'discoverable=UNKNOWN activated=NOT_RUN qualified={qualification}')
        if state == 'ABSENT':
            version = 'copilot --no-auto-update --version' if provider == 'copilot' else f'{launcher} --version'
            rows.append(f'action: install or expose the {provider} CLI on PATH, then run `{version}`.')
    return rows


def _doctor(repo_path=None):
    target = None
    if repo_path is not None:
        if repo_path and '\x00' not in repo_path:
            try:
                resolved = Path(repo_path).resolve(strict=True)
                if resolved.is_dir():
                    target = resolved
            except (OSError, RuntimeError, ValueError):
                pass
        if target is None:
            _err('kuwaken doctor: --repo must name an existing directory that can be resolved.')
            return 2

    failed = False
    lines = []

    def row(label, state, detail=''):
        lines.append(f'{label}: {state}' + (f' ({detail})' if detail else ''))

    version = '.'.join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= MIN_PYTHON:
        row('python', 'OK', f'{version}; minimum {MIN_PYTHON[0]}.{MIN_PYTHON[1]}')
    else:
        failed = True
        row('python', 'FAIL', f'{version}; minimum {MIN_PYTHON[0]}.{MIN_PYTHON[1]}')
        lines.append('action: activate Python 3.9 or newer and run `python -m kuwaken doctor`.')
    git = _git_version()
    if git:
        row('git', 'OK', git)
    else:
        failed = True
        row('git', 'FAIL', 'not found or not runnable')
        lines.append('action: install or expose Git on PATH, then run `git --version`.')
    for name in REQUIRED_FILES:
        path = ROOT / name
        if path.is_symlink():
            problem = 'is a symlink'
        elif path.is_file():
            row(f'file {name}', 'OK')
            continue
        else:
            problem = 'missing'
        failed = True
        row(f'file {name}', 'FAIL', problem)
        lines.append('action: restore this file from the reviewed checkout or reinstall from the verified wheel.')
    row('framework root', 'INFO', str(ROOT))
    for label in ('native agent sandbox and permissions', 'agent skill discovery', 'network policy',
                  'platform qualification (macOS, Windows)', 'live agent qualification'):
        row(label, 'UNKNOWN', 'not inspected; this tool does not establish it')
    inventory, markers = _skill_inventory(target if target is not None else Path.cwd())
    if not inventory:
        location = 'the current directory' if target is None else 'the specified repository'
        inventory.append(f'skill inventory: NONE in {location}')
    lines.extend(inventory)
    lines.extend(_provider_discovery(markers))
    lines.append('note: doctor reads files and runs `git --version` only. It enforces nothing and grants no authority.')
    lines.append('RESULT: ' + ('BLOCKED' if failed else 'READY (required checks only; UNKNOWN items remain UNKNOWN)'))
    sys.stdout.write('\n'.join(lines) + '\n')
    return 2 if failed else 0


# ---- untrusted Git metadata: strict validation and contained reads ---------------------------------------------

def _oid_ok(text):
    """A Git object id: exactly 40 (SHA-1) or 64 (SHA-256) lowercase hexadecimal characters, nothing else."""
    return isinstance(text, str) and len(text) in (40, 64) and all(c in HEX for c in text)


def _ref_ok(ref):
    """A safe full ref name such as refs/heads/main. Rejects absolute, traversal and malformed names."""
    if not isinstance(ref, str) or not ref.startswith('refs/') or len(ref) > 256 or '@{' in ref:
        return False
    for part in ref.split('/'):
        if part in ('', '.', '..') or part.startswith('.') or part.endswith('.lock'):
            return False
        if any(ord(c) < 32 or c in BAD_REF_CHARS for c in part) or not _display_safe(part):
            return False
    return True


def _display_safe(text):
    """True if `text` may be printed: no control, format, surrogate, private-use, separator or replacement
    characters. Ordinary text in any script is allowed, and so is the plain ASCII space (other spaces are not)."""
    if not isinstance(text, str):
        return False
    for char in text:
        if char == ' ':
            continue
        if char == '\ufffd' or unicodedata.category(char) in UNSAFE_CATEGORIES:
            return False
    return True


def _safe_dir(path):
    """A real directory that is not a symlink (checked with lstat, never following links)."""
    try:
        return stat.S_ISDIR(os.lstat(str(path)).st_mode)
    except OSError:
        return False


def _read_regular(base, *parts, limit=4096):
    """Read up to `limit` bytes (decoded) of the regular file base/parts, or None.

    Every component below `base` must be a real directory or, for the last one, a regular file: symlinks are
    refused at every level, FIFOs and devices are refused, and the resolved path must stay inside `base`.
    `parts` must be plain names (never separators, '.' or '..').
    """
    if not parts or any((not p) or p in ('.', '..') or '/' in p or '\\' in p or '\x00' in p for p in parts):
        return None
    try:
        current = Path(base)
        for part in parts[:-1]:
            current = current / part
            if not _safe_dir(current):
                return None
        target = current / parts[-1]
        if not stat.S_ISREG(os.lstat(str(target)).st_mode):
            return None
        real_base = os.path.realpath(str(base))
        real_target = os.path.realpath(str(target))
        if os.path.commonpath([real_base, real_target]) != real_base:
            return None
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(str(target), flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = os.read(fd, limit)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None
    return data.decode('utf-8', errors='replace')


def _first_line(text):
    """First line, split on LF only and trimmed of ASCII blanks only. str.splitlines()/strip() would treat Unicode
    separators (U+0085, U+2028, U+3000 ...) as line breaks or padding and silently shorten an unsafe name."""
    return (text or '').split('\n', 1)[0].strip(' \t\r')


def _norm(path):
    return Path(os.path.normpath(str(path)))


def _locate_git(repo):
    """Return (git_dir, common_dir) after structural validation, or None (UNKNOWN). Never invokes Git.

    Accepts a `.git` directory, or a `.git` pointer file (`gitdir: PATH`, as used by linked worktrees and
    submodules). The target must itself be a real directory that looks like a Git directory. A `commondir` file is
    honoured only for the exact linked-worktree layout <common>/worktrees/<name> with a matching back-link.
    """
    dot = repo / '.git'
    try:
        mode = os.lstat(str(dot)).st_mode
    except OSError:
        return None
    if stat.S_ISDIR(mode):
        git_dir = dot
    elif stat.S_ISREG(mode):
        line = _first_line(_read_regular(repo, '.git', limit=1024))
        if not line.startswith('gitdir:'):
            return None
        target = line[len('gitdir:'):].strip(' ')
        if not target or any(ord(c) < 32 or ord(c) == 127 for c in target):
            return None
        pointed = Path(target)
        git_dir = _norm(pointed if pointed.is_absolute() else repo / pointed)
    else:
        return None
    if not _safe_dir(git_dir) or _read_regular(git_dir, 'HEAD', limit=1) is None:
        return None
    common_text = _read_regular(git_dir, 'commondir', limit=1024)
    if common_text is None:
        return (git_dir, git_dir) if _safe_dir(git_dir / 'objects') else None
    common = _norm(git_dir / _first_line(common_text))
    if (git_dir.parent.name != 'worktrees' or common != _norm(git_dir.parent.parent) or not _safe_dir(common)
            or not _safe_dir(common / 'objects')):
        return None
    backlink = _first_line(_read_regular(git_dir, 'gitdir', limit=1024))
    if not backlink or os.path.realpath(backlink) != os.path.realpath(str(repo / '.git')):
        return None
    return git_dir, common


def _resolve_ref(git_dir, common, ref):
    """Resolve a validated ref to a validated object id using loose files, then packed-refs; else None."""
    parts = ref.split('/')
    for base in (git_dir, common) if git_dir != common else (git_dir,):
        text = _read_regular(base, *parts, limit=256)
        if text is not None:
            value = _first_line(text)
            return value if _oid_ok(value) else None
    packed = _read_regular(common, 'packed-refs', limit=1 << 20) or ''
    for line in packed.split('\n'):
        if line.startswith(('#', '^')):
            continue
        fields = line.rstrip('\r').split(' ')
        if len(fields) == 2 and fields[1] == ref and _oid_ok(fields[0]):
            return fields[0]
    return None


def _safe_pointer(value):
    """A repository-relative path text that is safe to print: no absolute form, traversal or control characters."""
    if not isinstance(value, str) or not value or len(value) > 512:
        return None
    if value[0] in '/\\' or (len(value) > 1 and value[1] == ':'):
        return None
    if not _display_safe(value) or value != value.strip(' '):
        return None
    if any(part in ('', '.', '..') for part in value.replace('\\', '/').split('/')):
        return None
    return value


def _emit(text):
    """Write to stdout; if the stream cannot encode the (already validated) text, write an ASCII-escaped form.
    Never raises with the text in an error message."""
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode('ascii', 'backslashreplace').decode('ascii'))


def _status(rest):
    repo = Path.cwd() if ROOT == Path(__file__).resolve().parent / '_framework' else ROOT
    args = list(rest)
    if args:
        if len(args) == 2 and args[0] == '--repo':
            repo = Path(args[1])
        else:
            _err('usage: python3 -m kuwaken status [--repo PATH]')
            return 2
    repo = repo.resolve()
    shown = str(repo) if _display_safe(str(repo)) else str(repo).encode('unicode_escape').decode('ascii')
    lines = [f'repository: {shown}']
    located = _locate_git(repo) if repo.is_dir() else None
    if located is None:
        lines.append('git: UNKNOWN (no safely readable Git directory; Git was not invoked)')
    else:
        git_dir, common = located
        line = _first_line(_read_regular(git_dir, 'HEAD', limit=512))
        branch = head = None
        if line.startswith('ref:'):
            ref = line[len('ref:'):].strip(' ')
            if _ref_ok(ref):
                branch = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
                head = _resolve_ref(git_dir, common, ref)
        elif _oid_ok(line):
            branch, head = '(detached)', line
        lines.append(f'branch: {branch if branch else "UNKNOWN (HEAD is malformed or not safe to follow)"}')
        lines.append(f'head: {head if head else "UNKNOWN"}')
    lines.append('working tree state: UNKNOWN (not inspected; Git is not invoked)')
    folder, context = repo / '.ai-sdlc-lite', repo / '.ai-sdlc-lite' / 'task-context.json'
    if folder.is_symlink() or context.is_symlink():
        lines.append('active task: UNKNOWN (task-context path is a symlink; not read)')
    elif context.is_file():
        text = _read_regular(repo, '.ai-sdlc-lite', 'task-context.json', limit=1 << 16)
        try:
            record = json.loads(text) if text is not None else None
        except ValueError:
            record = None
        if isinstance(record, dict):
            for key in ('contract', 'checklist', 'result'):
                value = _safe_pointer(record.get(key))
                lines.append(f'active task {key}: {value if value else "UNKNOWN"}')
            lines.append('task approval: UNVERIFIED (a pointer is not an approval)')
        else:
            lines.append('active task: UNKNOWN (task-context file is not a JSON object)')
    else:
        lines.append('active task: NOT INITIALIZED (non-blocking)')
    _emit('\n'.join(lines) + '\n')
    return 0


def _version_line():
    """Source-tree version in a checkout; installed distribution version in a wheel. Reads no repository."""
    from kuwaken import __version__
    if (Path(__file__).resolve().parent.parent / 'scripts' / 'verify_scope.py').is_file():
        return 'kuwaken %s (source tree)' % __version__
    try:
        from importlib import metadata
        for dist_name in ('kuwaken', 'forgi-sdlc', 'ai-sdlc-lite'):
            try:
                return 'kuwaken %s (installed package %s)' % (metadata.version(dist_name), dist_name)
            except metadata.PackageNotFoundError:
                continue
    except Exception:  # not installed (source checkout) or metadata unreadable
        pass
    return 'kuwaken %s (source tree)' % __version__


def _resolve_kuwaken_bin():
    invoked = sys.argv[0] if sys.argv else ''
    if os.path.basename(invoked) in ('kuwaken', 'ai-sdlc', 'forgi'):
        path = Path(os.path.abspath(invoked))
        try:
            if stat.S_ISREG(os.lstat(str(path)).st_mode):
                return str(path)
        except OSError:
            pass
    found = shutil.which('kuwaken')
    if found:
        path = Path(os.path.abspath(found))
        try:
            if stat.S_ISREG(os.lstat(str(path)).st_mode):
                return str(path)
        except OSError:
            pass
    return None


def _resolve_profile(provider, args, allow_mode_and_format=False):
    from kuwaken import adapters, delivery, mission, mission_run

    repo_arg = '.'
    mission_arg = evidence_arg = mode_arg = None
    fmt = 'command'
    allow_kuwaken = False
    no_auto_update = False
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag == '--allow-kuwaken':
            allow_kuwaken = True
        elif flag == '--no-auto-update':
            no_auto_update = True
        elif flag in ('--repo', '--mission', '--evidence') and rest:
            val = rest.pop(0)
            if flag == '--repo':
                repo_arg = val
            elif flag == '--mission':
                mission_arg = val
            else:
                evidence_arg = val
        elif allow_mode_and_format and flag in ('--mode', '--format') and rest:
            val = rest.pop(0)
            if flag == '--mode':
                mode_arg = val
            else:
                fmt = val
        else:
            return None, None, None, None, 'unknown or incomplete argument %r' % (flag,)
    if fmt not in ('command', 'json'):
        return None, None, None, None, 'unsupported format %r (expected command or json)' % (fmt,)
    if mode_arg is not None and mode_arg not in ('observe', 'implement'):
        return None, None, None, None, 'unsupported mode %r (expected observe or implement)' % (mode_arg,)

    try:
        repo = delivery.safe_path(repo_arg)
    except (delivery.Rejected, OSError) as exc:
        return None, None, None, None, 'invalid repository path: %s' % exc
    located = _locate_git(repo)
    if located is None:
        return None, None, None, None, 'not a readable Git repository: %s' % repo
    git_dir, _ = located
    head_line = _first_line(_read_regular(git_dir, 'HEAD', limit=512))
    branch = None
    if head_line.startswith('ref:'):
        ref = head_line[len('ref:'):].strip(' ')
        if _ref_ok(ref) and ref.startswith('refs/heads/'):
            branch = ref[len('refs/heads/'):]

    mission_dir = None
    if mission_arg is not None:
        mission_dir = Path(os.path.abspath(os.path.expanduser(mission_arg)))
    elif branch is not None:
        mission_dir = mission_run.default_directory(repo, branch)

    grant_present = False
    if mission_dir is not None:
        try:
            is_link = stat.S_ISLNK(os.lstat(str(mission_dir)).st_mode)
        except OSError:
            is_link = False
        if is_link:
            return None, None, None, None, 'invalid mission directory (symlink rejected; no fallback)'
        if mission_dir.is_dir():
            grant_present = delivery.present(mission_dir / 'grant.json') or delivery.present(mission_dir / 'mission.jsonl')
        elif mission_arg is not None and mission_dir.exists():
            return None, None, None, None, 'invalid mission path (not a directory; no fallback)'

    grant_data = None
    if grant_present:
        try:
            with mission.Mission(repo, mission_dir) as held:
                grant_data = held.grant
                if provider == 'codex':
                    held._live()
                    bound_branch = mission_run._branch(repo)
                    bound_head = mission_run._line(repo, 'rev-parse', '--verify', 'HEAD')
                    origin = mission_run._line(repo, 'config', '--local', '--get', 'remote.origin.url')
                    delivery.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink()
                                     and bound_branch == grant_data['branch'] and bound_head == held.base
                                     and origin.removesuffix('.git') == grant_data['repository'],
                                     'GRANT_REPOSITORY_MISMATCH')
        except (delivery.Rejected, OSError, ValueError, KeyError, TypeError) as exc:
            return None, None, None, None, 'invalid mission grant (%s); rejected without fallback' % exc
        if branch is not None and grant_data.get('branch') != branch:
            return None, None, None, None, 'invalid mission grant (GRANT_BRANCH_MISMATCH); rejected without fallback'

    if mode_arg is None:
        selected_mode = 'implement' if grant_data is not None else 'observe'
    elif mode_arg == 'implement':
        if grant_data is None:
            return None, None, None, None, 'implement mode requires a valid persisted Gate 1 grant (GRANT_MISSING)'
        selected_mode = 'implement'
    else:
        selected_mode = 'observe'

    existing_mission = mission_dir if (mission_dir is not None and mission_dir.is_dir()) else None
    kuwaken_bin = _resolve_kuwaken_bin()
    profile, err = adapters.derive_profile(
        provider=provider,
        repo=repo,
        mode=selected_mode,
        grant=grant_data if selected_mode == 'implement' else None,
        evidence_dir=evidence_arg,
        kuwaken_bin=kuwaken_bin if allow_kuwaken else None,
        allow_kuwaken=allow_kuwaken,
        mission_dir=existing_mission,
        no_auto_update=no_auto_update,
    )
    if err:
        return None, None, None, None, err
    skill_present = (repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md').is_file() and not (
        repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md').is_symlink()
    return profile, repo, fmt, (skill_present, kuwaken_bin), None


def _usage_fingerprint(path_str):
    if not path_str:
        return None
    path = Path(path_str)
    try:
        st = os.lstat(str(path))
    except OSError:
        return (False, None)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return (True, 'UNSAFE')
    try:
        data = path.read_bytes()
    except OSError:
        return (True, 'UNREADABLE')
    return (True, hashlib.sha256(data).hexdigest())


def _verify_usage_artifact(path_str, before):
    """Verify usage artifact freshness and JSON validity; timestamps alone never prove session identity."""
    if not path_str:
        return 'NOT_CONFIGURED (metrics UNKNOWN)'
    path = Path(path_str)
    try:
        st = os.lstat(str(path))
    except OSError:
        return 'MISSING (metrics UNKNOWN)'
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return 'INVALID:unsafe_file (metrics UNKNOWN)'
    try:
        data = path.read_bytes()
    except OSError:
        return 'INVALID:unreadable (metrics UNKNOWN)'
    digest = hashlib.sha256(data).hexdigest()
    if before is not None and before[0] and before[1] == digest:
        return 'STALE (unchanged from pre-launch file; metrics UNKNOWN)'
    try:
        payload = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return 'INVALID:malformed_json (metrics UNKNOWN)'
    if not isinstance(payload, dict) or not any(k in payload for k in ('totalUserRequests', 'modelMetrics', 'providerModelMetrics')):
        return 'INVALID:missing_usage_fields (metrics UNKNOWN)'
    return 'OBSERVED sha256=%s (fresh valid JSON; timestamps alone do not prove session identity; dollar cost UNKNOWN)' % digest[:12]


def _session_env(profile, repo, kuwaken_bin):
    """Build validated provider-neutral session context env. Context only; never a security boundary."""
    env = dict(os.environ)
    env['KUWAKEN_SESSION'] = '1'
    env['KUWAKEN_PROVIDER'] = profile['provider']
    env['KUWAKEN_MODE'] = profile['mode']
    env['KUWAKEN_REPO'] = str(repo)
    for key in ('KUWAKEN_MISSION_DIR', 'KUWAKEN_GRANT_SHA256', 'KUWAKEN_EVIDENCE_DIR', 'KUWAKEN_BIN',
                'KUWAKEN_MISSION_SCOPE'):
        env.pop(key, None)
    if profile.get('mission_dir'):
        env['KUWAKEN_MISSION_DIR'] = profile['mission_dir']
    if profile.get('grant_sha256'):
        env['KUWAKEN_GRANT_SHA256'] = profile['grant_sha256']
    if profile.get('evidence_dir'):
        env['KUWAKEN_EVIDENCE_DIR'] = profile['evidence_dir']
    if profile.get('authorized_paths'):
        env['KUWAKEN_MISSION_SCOPE'] = ','.join(profile['authorized_paths'])
    if kuwaken_bin:
        env['KUWAKEN_BIN'] = kuwaken_bin
        bin_dir = str(Path(kuwaken_bin).parent)
        existing_path = env.get('PATH', '')
        parts = [p for p in (existing_path.split(os.pathsep) if existing_path else []) if p != bin_dir]
        env['PATH'] = os.pathsep.join([bin_dir] + parts)
    return env


def _probe_copilot_version(exe):
    """Best-effort read-only version probe without triggering auto-updates."""
    try:
        out = subprocess.run([exe, '--no-auto-update', '--version'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return 'UNKNOWN'
    line = _first_line(out.stdout) if out.returncode == 0 else ''
    return line if line and _display_safe(line) else 'UNKNOWN'


def _cmd_adapter_profile(rest):
    from kuwaken import adapters

    if rest and rest[0] in ('-h', '--help', 'help'):
        sys.stdout.write(adapters.USAGE)
        return 0
    provider = None
    filtered = []
    items = list(rest)
    while items:
        flag = items.pop(0)
        if flag == '--provider' and items:
            if provider is not None:
                _err('kuwaken adapter profile: --provider given twice')
                return 2
            provider = items.pop(0)
        else:
            filtered.append(flag)
    if not provider:
        _err('kuwaken adapter profile: --provider is required')
        return 2
    profile, _, fmt, meta, err = _resolve_profile(provider, filtered, allow_mode_and_format=True)
    if err:
        _err('kuwaken adapter profile: BLOCKED: %s' % err)
        return 2
    skill_present, _ = meta
    if provider == 'codex' and fmt != 'json':
        _err('kuwaken adapter profile: Codex profiles are diagnostic only; use --format json or kuwaken codex')
        return 2
    if fmt == 'json':
        out = dict(profile, skill='PRESENT' if skill_present else 'NOT_SEEN')
        _emit(json.dumps(out, sort_keys=True) + '\n')
        return 0
    _err('KUWAKEN adapter profile: provider=%s mode=%s assurance=%s grant=%s skill=%s' % (
        profile['provider'], profile['mode'], profile['assurance'],
        profile['grant_sha256'][:12] if profile['grant_sha256'] else 'none',
        'PRESENT' if skill_present else 'NOT_SEEN'))
    _err('Limitations: ' + '; '.join(profile['limitations']))
    _emit(adapters.format_profile_command(provider, profile) + '\n')
    return 0


def _native_invocation(provider, exe, repo, profile, kuwaken_bin, mode_args=()):
    from kuwaken import adapters, delivery, mission_run

    delivery.require(os.environ.get('KUWAKEN_SESSION') != '1', 'NESTED_NATIVE_LAUNCH')
    env = _session_env(profile, repo, kuwaken_bin)
    if provider == 'codex':
        for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN',
                     'OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_ACCESS_TOKEN'):
            env.pop(name, None)
        try:
            config, requirements = mission_run._codex_config(exe, repo, env)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            raise delivery.Rejected('native Codex policy UNKNOWN (%s)' % type(exc).__name__) from None
        error = adapters.codex_policy(profile, config, requirements)
        delivery.require(error is None, error or '')
        if profile['mode'] == 'implement':
            # Configuration inspection can take time. Re-read the live grant and checkout before launch.
            flags = ['--repo', str(repo), '--mission', profile['mission_dir'], '--mode', 'implement']
            if profile['evidence_dir']:
                flags += ['--evidence', profile['evidence_dir']]
            current, _, _, _, error = _resolve_profile('codex', flags, allow_mode_and_format=True)
            delivery.require(error is None and current['grant_sha256'] == profile['grant_sha256'],
                             'GRANT_BINDING_CHANGED')
    return [exe, *mode_args, *profile['args']], env


def _cmd_native(provider, rest):
    from kuwaken import delivery

    codex = provider == 'codex'
    if rest and rest[0] in ('-h', '--help', 'help'):
        flags = '[--mode observe|implement]' if codex else '[--allow-kuwaken] [--no-auto-update]'
        sys.stdout.write('usage: kuwaken %s [--repo PATH] [--mission DIR] [--evidence DIR] %s\n' %
                         (provider, flags))
        return 0
    if os.environ.get('KUWAKEN_SESSION') == '1':
        _err('kuwaken %s: BLOCKED: already inside an active KUWAKEN session (KUWAKEN_SESSION=1); nested launch refused'
             % provider)
        return 2
    if codex and any(arg in ('--format', '--allow-kuwaken') for arg in rest):
        _err('kuwaken codex: BLOCKED: unsupported launch option')
        return 2
    profile, repo, _, meta, err = _resolve_profile(provider, rest, allow_mode_and_format=codex)
    if err:
        _err('kuwaken %s: BLOCKED: %s' % (provider, err))
        return 2
    skill_present, kuwaken_bin = meta
    exe = shutil.which(provider)
    if not exe:
        _err('kuwaken %s: BLOCKED: native %s executable not found on PATH' % (provider, provider))
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        _err('kuwaken %s: BLOCKED: interactive terminal required' % provider)
        return 2
    version = '0.174.0' if codex else _probe_copilot_version(exe)
    try:
        argv, env = _native_invocation(provider, exe, repo, profile, kuwaken_bin)
        _err('kuwaken %s: mode=%s assurance=%s grant=%s skill=%s version=%s' % (
            provider, profile['mode'], profile['assurance'],
            profile['grant_sha256'][:12] if profile['grant_sha256'] else 'none',
            'PRESENT' if skill_present else 'NOT_SEEN', version))
        _err('Limitations: ' + '; '.join(profile['limitations']))
        sys.stdout.flush()
        sys.stderr.flush()
        usage_before = _usage_fingerprint(profile.get('usage_file'))
        completed = subprocess.run(argv, cwd=str(repo), env=env)
    except delivery.Rejected as exc:
        _err('kuwaken %s: BLOCKED: %s' % (provider, exc))
        return 2
    except OSError as exc:
        _err('kuwaken %s: BLOCKED: could not launch %s: %s' % (provider, provider, exc.__class__.__name__))
        return 2
    if profile.get('usage_file'):
        _err('kuwaken %s: usage_artifact=%s' % (provider, _verify_usage_artifact(profile['usage_file'], usage_before)))
    if completed.returncode < 0:
        _err('kuwaken %s: BLOCKED: %s ended by signal %d.' % (provider, provider, -completed.returncode))
        return 2
    return completed.returncode


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write(USAGE)
        return 2
    command, rest = args[0], args[1:]
    if command in ('-h', '--help', 'help'):
        sys.stdout.write(USAGE)
        return 0
    if command in ('-V', '--version', 'version'):
        if rest:
            _err('usage: python3 -m kuwaken --version')
            return 2
        sys.stdout.write(_version_line() + '\n')
        return 0
    if command in PASSTHROUGH:
        return _passthrough(command, rest)
    if command == 'doctor':
        if rest and rest[0] == 'preflight':
            from kuwaken import preflight
            parsed = preflight.parse_arguments(rest[1:])
            if parsed is None:
                _err(preflight.usage())
                return 2
            for line in preflight.run(*parsed):
                _emit(line + '\n')
            return 0
        if len(rest) == 2 and rest[0] == '--repo':
            return _doctor(rest[1])
        if rest:
            _err('usage: python3 -m kuwaken doctor [--repo PATH | preflight]')
            return 2
        return _doctor()
    if command == 'status':
        return _status(rest)
    if command == 'adapter':
        if rest and rest[0] == 'profile':
            return _cmd_adapter_profile(rest[1:])
        from kuwaken import adapters  # imported lazily so the other commands are unaffected
        return adapters.main(rest)
    if command in ('copilot', 'codex'):
        return _cmd_native(command, rest)
    if command == 'delivery':
        if rest in (['-h'], ['--help']):
            sys.stdout.write(DELIVERY_USAGE)
            return 0
        from kuwaken import delivery
        return delivery.main(rest)
    if command == 'mission':
        from kuwaken import mission
        return mission.main(rest)
    if command == 'result-template':
        from kuwaken import result_template
        return result_template.main(rest)
    if command == 'init':
        from kuwaken import initializer
        return initializer.main(rest)
    if command == 'experience':
        from kuwaken import experience  # lazy: no other command imports the Experience modules
        return experience.main(rest)
    if command == 'measure':
        from kuwaken import measurement  # lazy: no other command imports it
        return measurement.main(rest)
    _err(f'kuwaken: unknown command {command!r}')
    sys.stderr.write(USAGE)
    return 2
