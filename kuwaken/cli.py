"""AI-SDLC Lite V2 command line (stdlib only, no network).

Commands:
  verify | baseline | seal | codes   pass straight through to scripts/verify_scope.py (same stdout, stderr, exit codes)
  verify --mission DIR               take the authorized scope from the mission grant, check the files, then verify
  doctor [--repo PATH | preflight [--declared L=V] [--path P]] read-only environment check or bounded capability preflight
  status [--repo PATH]                read-only description of a repository's HEAD and active task pointer
  adapter list|validate|matrix        read-only provider adapter declarations (declarative; nothing is executed)
  init                               set up offline Skills in the current Git repository
  measure new|import|validate|...    offline measurement records (EXPERIMENTAL; writes only a named new file)

Boundaries (honest):
  * Without --mission this CLI adds no verification logic. The verifier detects after the fact and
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

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

from ._root import framework_root
from . import _ui
from . import safety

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
    'usage: kw <command> [args]\n'
    '  init [--dry-run] [--json]    set up KUWAKEN Skills in this Git repository\n'
    '  status [--repo PATH]         read-only repository, Skill, and mission status\n'
    '  doctor [--repo PATH]         read-only environment and provider check\n'
    '  claude|codex|agy|copilot     launch a native provider with mission scope\n'
    '  mission <subcommand>         start, prepare, grant, end, or inspect a mission\n'
    '  check [--repo PATH]          run authorized checks and verify scope deterministically\n'
    '  verify|baseline|seal|codes   run scripts/verify_scope.py directly\n'
    '  --version                    print the installed CLI version\n'
    '\n'
    'Run `kw --help --all` for delivery, adapter, template, and experimental commands.\n'
)
USAGE_ALL = (
    'usage: kw <command> [args]\n'
    '  init [--dry-run] [--json]    set up offline Skills in the current Git repository\n'
    '  status [--repo PATH] [--verbose] [--json]  read-only HEAD, Skill, and active-task report\n'
    '  doctor [--repo PATH] [--verbose] [--json]  read-only environment and framework check\n'
    '  codex                        launch native Codex, observe mode only in this maintenance release\n'
    '  claude | agy                 launch Claude Code or Antigravity: observe, or implement under a grant\n'
    '  copilot                      launch native Copilot CLI with mission context\n'
    '  mission start|prepare|grant|status|end  mission preparation and state (resume, accept, reconcile are disabled)\n'
    '  worker identity              runtime identity JSON (worker exec is disabled)\n'
    '  check [--repo PATH] [--mission DIR] [--timeout S] [--verbose] [--json]  run bound local checks and verify scope\n'
    '  verify|baseline|seal|codes   run scripts/verify_scope.py with the same arguments (verify supports --format summary|json)\n'
    '  adapter list|validate|matrix read-only provider adapter declarations (see adapters/README.md)\n'
    '  delivery plan|verify|report|execute|recover  delivery preflight, local commit, and observe-only recovery (docs/DELIVERY_CONTRACT.md)\n'
    '  result-template --repo PATH --out F [--baseline-record F] generate fail-closed result.json template\n'
    '  experience validate --journal F  EXPERIMENTAL offline Experience journal check (read-only)\n'
    '  measure new|import|validate|aggregate|export  EXPERIMENTAL offline measurement records\n'
    '  --version                    print the installed CLI version\n'
)
DELIVERY_USAGE = (
    'usage: kw delivery <command> [args]\n'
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
        _err('kw: BLOCKED: no Python interpreter path is available (sys.executable is empty).')
        return 2
    if VERIFIER.is_symlink() or not VERIFIER.is_file():
        _err(f'kw: BLOCKED: verifier not found as a regular file: {VERIFIER}')
        return 2
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        completed = subprocess.run([sys.executable, '-B', str(VERIFIER), command, *rest])
    except OSError as exc:
        _err(f'kw: BLOCKED: could not start the verifier: {exc.__class__.__name__}')
        return 2
    if completed.returncode < 0:
        _err(f'kw: BLOCKED: verifier ended by signal {-completed.returncode}.')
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


def _doctor(repo_path=None, verbose=False, as_json=False):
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
            _err('kw doctor: --repo must name an existing directory that can be resolved.')
            return 2

    failed = False
    lines = []
    data = {
        'schema': 'kuwaken-doctor/1',
        'enforces': False,
        'scope': {'repository_verification': 'SUPPORTED', 'execution_confinement': 'UNKNOWN (POLICY_ONLY)'},
        'framework_files': {},
        'unknowns': {},
    }

    def row(label, state, detail='', kind=None):
        text = f'{label}: {state}' + (f' ({detail})' if detail else '')
        if kind is None:
            kind = {'OK': 'ok', 'FAIL': 'fail', 'UNKNOWN': 'muted', 'NOT_IDENTIFIED': 'warn', 'INFO': 'muted'}.get(state)
        lines.append(_ui.format_line(kind, text))

    version = '.'.join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= MIN_PYTHON:
        row('python', 'OK', f'{version}; minimum {MIN_PYTHON[0]}.{MIN_PYTHON[1]}')
        data['python'] = {'status': 'OK', 'version': version}
    else:
        failed = True
        row('python', 'FAIL', f'{version}; minimum {MIN_PYTHON[0]}.{MIN_PYTHON[1]}')
        lines.append('action: activate Python 3.9 or newer and run `kw doctor`.')
        data['python'] = {'status': 'FAIL', 'version': version}
    git = _git_version()
    if git:
        row('git', 'OK', git)
        data['git'] = {'status': 'OK', 'version': git}
    else:
        failed = True
        row('git', 'FAIL', 'not found or not runnable')
        lines.append('action: install or expose Git on PATH, then run `git --version`.')
        data['git'] = {'status': 'FAIL', 'version': None}
    launcher, reason = _resolve_launcher()
    row('launcher', 'OK' if launcher else 'NOT_IDENTIFIED', launcher or reason)
    data['launcher'] = {'status': 'OK' if launcher else 'NOT_IDENTIFIED', 'path': launcher, 'reason': reason}
    file_ok = 0
    file_failures = []
    for name in REQUIRED_FILES:
        path = ROOT / name
        if path.is_symlink():
            problem = 'is a symlink'
        elif path.is_file():
            file_ok += 1
            data['framework_files'][name] = 'OK'
            if verbose:
                row(f'file {name}', 'OK')
            continue
        else:
            problem = 'missing'
        failed = True
        data['framework_files'][name] = f'FAIL: {problem}'
        file_failures.append((name, problem))
    if not verbose and not file_failures:
        row('framework files', 'OK', f'{file_ok}/{len(REQUIRED_FILES)} verified')
    for name, problem in file_failures:
        row(f'file {name}', 'FAIL', problem)
        lines.append('action: restore this file from the reviewed checkout or reinstall from the verified wheel.')
    data['framework_root'] = str(ROOT)
    if verbose:
        row('framework root', 'INFO', str(ROOT))
    for label in ('native agent sandbox and permissions', 'agent skill discovery', 'network policy',
                  'platform qualification (macOS, Windows)', 'live agent qualification'):
        row(label, 'UNKNOWN', 'not inspected; this tool does not establish it')
        data['unknowns'][label] = 'UNKNOWN'
    inventory, markers = _skill_inventory(target if target is not None else Path.cwd())
    if not inventory:
        location = 'the current directory' if target is None else 'the specified repository'
        inventory.append(f'skill inventory: NONE in {location}')
    data['skills'] = sorted(p.as_posix() for p in markers)
    data['skill_inventory'] = list(inventory)
    lines.extend(_ui.format_line('ok' if ': PRESENT' in item else 'muted', item) if not item.startswith('action:') else item
                 for item in inventory)
    provider_rows = _provider_discovery(markers)
    data['providers'] = list(provider_rows)
    for item in provider_rows:
        if item.startswith('action:'):
            lines.append(item)
        else:
            lines.append(_ui.format_line('ok' if ': INSTALLED ' in item else 'muted', item))
    row('scope', 'POLICY_ONLY', 'repository verification only; external execution confinement is UNKNOWN', kind='warn')
    lines.append('note: doctor reads files and runs `git --version` only. It enforces nothing and grants no authority.')
    result_text = 'BLOCKED' if failed else 'READY (required checks only; UNKNOWN items remain UNKNOWN)'
    data['result'] = 'BLOCKED' if failed else 'READY'
    lines.append(_ui.format_line('fail' if failed else 'ok', 'RESULT: ' + result_text))
    if as_json:
        _emit(_ui.dump_json(data))
    else:
        _emit('\n'.join(lines) + '\n')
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


def _is_unborn_ref(git_dir, common, ref):
    """True when `ref` is a valid refs/heads/* name and neither loose ref nor packed-refs exists at all."""
    if not ref.startswith('refs/heads/'):
        return False
    parts = ref.split('/')
    for base in (git_dir, common) if git_dir != common else (git_dir,):
        try:
            os.lstat(str(base.joinpath(*parts)))
            return False  # file or symlink exists (may be invalid/unreadable) -> not unborn
        except FileNotFoundError:
            pass
        except OSError:
            return False
    try:
        os.lstat(str(common / 'packed-refs'))
        return False  # packed-refs exists -> ref absence is unresolved/unknown, not necessarily unborn
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _status_skills(repo):
    """Return sorted relative KUWAKEN Skill directories present as regular files (read-only, no symlinks)."""
    found = []
    for _, parts in SKILL_SCOPES:
        if not all(_safe_dir(repo.joinpath(*parts[:depth])) for depth in range(1, len(parts) + 1)):
            continue
        skill_dir = repo.joinpath(*parts, 'kuwaken')
        if _safe_dir(skill_dir) and _read_regular(skill_dir, 'SKILL.md', limit=1) is not None:
            found.append(skill_dir.relative_to(repo).as_posix())
    return found


def _status(rest):
    repo = Path.cwd() if ROOT == Path(__file__).resolve().parent / '_framework' else ROOT
    args = list(rest)
    verbose = False
    as_json = False
    repo_seen = False
    while args:
        flag = args.pop(0)
        if flag == '--repo' and args and not repo_seen:
            repo = Path(args.pop(0))
            repo_seen = True
        elif flag in ('--verbose', '-v') and not verbose:
            verbose = True
        elif flag == '--json' and not as_json:
            as_json = True
        else:
            _err('usage: kw status [--repo PATH] [--verbose] [--json]')
            return 2
    repo = repo.resolve()
    shown = str(repo) if _display_safe(str(repo)) else str(repo).encode('unicode_escape').decode('ascii')
    lines = [_ui.format_line('muted', f'repository: {shown}')]
    payload = {
        'schema': 'kuwaken-status/1',
        'repository': shown,
        'git': None,
        'branch': None,
        'head': None,
        'unborn': False,
        'working_tree_state': 'UNKNOWN',
        'skills': [],
        'active_task': None,
        'scope': {'repository_verification': 'READ_ONLY', 'execution_confinement': 'UNKNOWN (POLICY_ONLY)'},
    }
    located = _locate_git(repo) if repo.is_dir() else None
    if located is None:
        lines.append(_ui.format_line('warn', 'git: UNKNOWN (no safely readable Git directory; Git was not invoked)'))
        payload['git'] = 'UNKNOWN'
    else:
        payload['git'] = 'OK'
        git_dir, common = located
        line = _first_line(_read_regular(git_dir, 'HEAD', limit=512))
        branch = head = ref = None
        if line.startswith('ref:'):
            cand = line[len('ref:'):].strip(' ')
            if _ref_ok(cand):
                ref = cand
                branch = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
                head = _resolve_ref(git_dir, common, ref)
        elif _oid_ok(line):
            branch, head = '(detached)', line
        unborn = bool(head is None and ref is not None and _is_unborn_ref(git_dir, common, ref))
        payload['branch'] = branch
        payload['head'] = head
        payload['unborn'] = unborn
        lines.append(_ui.format_line('ok' if branch else 'warn',
                                     f'branch: {branch if branch else "UNKNOWN (HEAD is malformed or not safe to follow)"}'))
        if head:
            lines.append(_ui.format_line('ok', f'head: {head}'))
        elif unborn:
            lines.append(_ui.format_line('warn', 'head: UNKNOWN (no commits yet)'))
        else:
            lines.append(_ui.format_line('warn', 'head: UNKNOWN'))
    skills = _status_skills(repo) if repo.is_dir() else []
    payload['skills'] = skills
    if skills:
        lines.append(_ui.format_line('ok', 'skills: ' + ', '.join(skills)))
    elif verbose:
        lines.append(_ui.format_line('muted', 'skills: NONE (run `kw init` to install project Skills)'))
    mission_info = None
    if located is not None and payload['branch'] and payload['branch'] != '(detached)':
        from . import mission as m
        from . import mission_run
        from .delivery import Rejected
        try:
            default_mdir = mission_run.current_directory(repo, payload['branch'])
            state = mission_run.mission_state(repo, default_mdir)
            inspected = m.inspect_status(repo, default_mdir, branch=payload['branch'], head=payload['head'])
        except Rejected as error:
            default_mdir, inspected, state = mission_run.default_directory(repo, payload['branch']), None, None
            mission_info = {'status': str(error), 'directory': str(default_mdir.parent)}
            lines.append(_ui.format_line('warn', 'mission: %s (select one with --mission)' % error))
        if inspected is not None and state in ('ENDED', 'CLOSED'):
            inspected = (state, None)
        if inspected is not None:
            grant_state, grant_reason = inspected
            mission_info = {'status': grant_state, 'directory': str(default_mdir)}
            if grant_state == 'GRANT_RECORDED':
                mission_info['binding'] = 'UNVERIFIED'
            if grant_reason:
                mission_info['reason'] = grant_reason
            kind = 'ok' if grant_state in ('GRANT_RECORDED', 'ENDED', 'CLOSED') else 'warn'
            detail = f' ({grant_reason})' if grant_reason and grant_state != 'GRANT_EXPIRED' else ''
            binding_note = ' [binding=UNVERIFIED]' if grant_state == 'GRANT_RECORDED' else ''
            lines.append(_ui.format_line(kind, f'mission: {grant_state}{binding_note}{detail} ({default_mdir})'))
    payload['mission'] = mission_info
    lines.append(_ui.format_line('muted', 'working tree state: UNKNOWN (not inspected; Git is not invoked)'))
    folder, context = repo / '.ai-sdlc-lite', repo / '.ai-sdlc-lite' / 'task-context.json'
    if folder.is_symlink() or context.is_symlink():
        lines.append(_ui.format_line('warn', 'active task: UNKNOWN (task-context path is a symlink; not read)'))
        payload['active_task'] = {'status': 'UNKNOWN', 'reason': 'symlink'}
    elif context.is_file():
        text = _read_regular(repo, '.ai-sdlc-lite', 'task-context.json', limit=1 << 16)
        try:
            record = json.loads(text) if text is not None else None
        except ValueError:
            record = None
        if isinstance(record, dict):
            task_info = {'status': 'POINTERS_PRESENT', 'approval': 'UNVERIFIED'}
            for key in ('contract', 'checklist', 'result'):
                value = _safe_pointer(record.get(key))
                task_info[key] = value
                lines.append(_ui.format_line('ok' if value else 'warn',
                                             f'active task {key}: {value if value else "UNKNOWN"}'))
            lines.append(_ui.format_line('warn', 'task approval: UNVERIFIED (a pointer is not an approval)'))
            payload['active_task'] = task_info
        else:
            lines.append(_ui.format_line('warn', 'active task: UNKNOWN (task-context file is not a JSON object)'))
            payload['active_task'] = {'status': 'UNKNOWN', 'reason': 'invalid_json'}
    else:
        lines.append(_ui.format_line('muted', 'active task: NOT INITIALIZED (non-blocking)'))
        payload['active_task'] = {'status': 'NOT_INITIALIZED'}
    if verbose:
        lines.append(_ui.format_line('warn', 'scope: repository verification only; execution confinement is UNKNOWN (POLICY_ONLY)'))
    if as_json:
        _emit(_ui.dump_json(payload))
    else:
        _emit('\n'.join(lines) + '\n')
    return 0


def _version_line():
    """Source-tree version in a checkout; installed distribution version in a wheel. Reads no repository."""
    from kuwaken import __version__
    if _source_tree():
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


def _source_tree():
    return (Path(__file__).resolve().parent.parent / 'scripts' / 'verify_scope.py').is_file()


# A word of the `/bin/sh` launcher form that both `sh` and Python read as itself when it is not quoted.
BARE_WORD = re.compile(r'[A-Za-z0-9_@%+=:,./-]+')
QUOTED_APOSTROPHE = '\'"\'"\''  # how uv writes one apostrophe inside a single-quoted word


def _named_interpreter(text):
    """The path a console-script header names, or None unless the header is one of the exact forms pip and uv write
    and the path means itself: `#!<path>` without white space and within the portable length, or the three-line
    `/bin/sh` form with the path unquoted, double-quoted or single-quoted. Nothing is expanded or interpreted."""
    lines = text.split('\n', 3)
    if lines[0] != '#!/bin/sh':
        word = lines[0][2:]
        usable = lines[0].startswith('#!') and len(lines[0]) <= 127 and word.split() == [word]
        return word if usable else None
    before, after = "'''exec' ", ' "$0" "$@"'
    if len(lines) < 3 or lines[2] != "' '''" or not lines[1].startswith(before) or not lines[1].endswith(after):
        return None
    word = lines[1][len(before):-len(after)]
    if "'''" in word or '\\' in word:  # would end, or be rewritten by, the Python string these lines also are
        return None
    quote = word[:1]
    if quote not in ('"', "'"):
        return word if BARE_WORD.fullmatch(word) else None
    if len(word) < 2 or word[-1] != quote:
        return None
    if quote == '"':
        return None if any(c in word[1:-1] for c in '"$`') else word[1:-1]
    path = word[1:-1].replace(QUOTED_APOSTROPHE, "'")
    return path if "'%s'" % path.replace("'", QUOTED_APOSTROPHE) == word else None


def _runs_interpreter(interpreter, executable):
    """True when `interpreter` is `executable` in its own environment."""
    try:
        # Environments link to one interpreter file, so the folder must be the same as well.
        return (os.path.isabs(interpreter)
                and os.path.realpath(os.path.dirname(interpreter)) == os.path.realpath(os.path.dirname(executable))
                and os.path.samefile(interpreter, executable))
    except (OSError, ValueError):
        return False


def _recorded_sha256(package, path):
    """The SHA-256 the installer recorded for `path` in the RECORD of the distribution that holds `package`, or None."""
    from importlib import metadata

    site = os.path.dirname(os.path.dirname(package))
    try:
        found = [item for item in metadata.distributions(path=[site])
                 if (item.metadata['Name'] or '').lower() == 'kuwaken']
        if len(found) != 1:
            return None
        for entry in found[0].files or ():
            if os.path.realpath(str(entry.locate())) == os.path.realpath(path):
                return entry.hash.value if entry.hash and entry.hash.mode == 'sha256' else None
    except Exception:  # unreadable or malformed installer metadata: nothing can be identified
        return None
    return None


def _script_bytes(path, limit=1 << 16):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, limit + 1)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        os.close(fd)


def _resolve_launcher(prefix=None, base_prefix=None, executable=None, package=None):
    """(`<prefix>/bin/kw` of the running installation, None), or (None, reason). argv[0] and PATH are never
    consulted. The script must be byte for byte the one the installer recorded, in a header form that runs this
    interpreter. This identifies the installation; the account that runs it can rewrite script and record alike,
    so it proves no integrity and is not a security boundary."""
    prefix = sys.prefix if prefix is None else prefix
    base_prefix = sys.base_prefix if base_prefix is None else base_prefix
    executable = sys.executable if executable is None else executable
    package = __file__ if package is None else package
    if prefix == base_prefix:
        return None, 'not running in a virtual environment'
    if not executable or not os.path.isabs(executable):
        return None, 'the interpreter path is not absolute'
    if Path(os.path.realpath(prefix)) not in Path(os.path.realpath(package)).parents:
        return None, 'the running package is outside this environment'
    path = os.path.join(prefix, 'bin', 'kw')
    if not os.path.isabs(path) or not _display_safe(path) or not path.isprintable() or os.pathsep in path:
        return None, 'the launcher path cannot be used safely'
    try:
        info = os.lstat(path)
    except OSError:
        return None, 'bin/kw is missing'
    if not stat.S_ISREG(info.st_mode):
        return None, 'bin/kw is not a regular file'
    if info.st_uid not in (os.geteuid(), 0) or info.st_mode & 0o022:
        return None, 'bin/kw is writable by group or others, or owned by another user'
    # What this user may actually execute, whichever of the owner, group or other bits grant it.
    if not os.access(path, os.X_OK, effective_ids=os.access in os.supports_effective_ids):
        return None, 'bin/kw is not executable'
    data = _script_bytes(path)
    text = '' if data is None else data.decode('utf-8', 'replace')
    if not text.startswith('#!') or '\nfrom kuwaken.cli import main\n' not in text:
        return None, 'bin/kw is not the KUWAKEN console script'
    recorded = _recorded_sha256(package, path)
    if recorded is None:
        return None, 'unsupported layout: the installer recorded no checksum for bin/kw; install with `uv tool install`'
    if base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode('ascii').rstrip('=') != recorded:
        return None, 'bin/kw differs from the script the installer recorded; reinstall KUWAKEN'
    interpreter = _named_interpreter(text)
    if interpreter is None:
        return None, ('bin/kw has an unsupported launcher form for this folder name; reinstall into a folder without '
                      '$, backticks, backslashes or quotes, for example with `uv tool install`')
    if not _runs_interpreter(interpreter, executable):
        return None, 'bin/kw does not run the interpreter of this installation'
    return path, None


def _resolve_kuwaken_bin():
    return _resolve_launcher()[0]


def _require_grant_binding(repo, held):
    """The checkout is still the one the grant was recorded for: branch, start commit, repo identity and own .git folder."""
    from kuwaken import delivery, mission_run

    branch = mission_run._branch(repo)
    head = mission_run._line(repo, 'rev-parse', '--verify', 'HEAD')
    repo_id = mission_run._repo_identity(repo)
    delivery.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink()
                     and branch == held.grant['branch'] and head == held.base
                     and repo_id == held.grant['repository'], 'GRANT_REPOSITORY_MISMATCH')


def _resolve_profile(provider, args, allow_mode_and_format=False):
    from kuwaken import adapters, delivery, mission, mission_run

    repo_arg = '.'
    mission_arg = evidence_arg = mode_arg = None
    fmt = 'command'
    allow_kuwaken = False
    no_auto_update = False
    scoped_tools = False
    auto = False
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag == '--allow-kuwaken':
            allow_kuwaken = True
        elif flag == '--no-auto-update':
            no_auto_update = True
        elif flag == '--scoped-tools':
            scoped_tools = True
        elif flag == '--auto':
            auto = True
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
        try:
            mission_dir = mission_run.current_directory(repo, branch)
        except (delivery.Rejected, OSError) as exc:
            return None, None, None, None, '%s: select a mission with --mission' % exc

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
    if grant_present and any(delivery.present(mission_dir / name) for name in ('end.json', 'closure-receipt.json')):
        # A finished mission is history: it is never launched for implementation, and never selected silently for it.
        if mission_arg is not None or mode_arg == 'implement':
            return None, None, None, None, 'MISSION_ENDED or CLOSED: its records stay readable; start a new mission'
        grant_present = False
    if grant_present:
        try:
            with mission.Mission(repo, mission_dir) as held:
                grant_data = held.grant
                held._live()
                _require_grant_binding(repo, held)
                if provider in adapters.NATIVE_MODE_ARGS and mode_arg != 'observe':
                    try:
                        mission_run._verify_existing_baseline(mission_dir / 'baseline.json', held.base)
                    except (delivery.Rejected, OSError, ValueError) as exc:
                        return None, None, None, None, (
                            'implement mode requires the mission baseline captured by `kw mission prepare` at the '
                            'granted start commit (BASELINE: %s)' % exc)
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

    if auto:
        from kuwaken import check as kw_check
        if grant_data is None or not kw_check.auto_authorized(grant_data['mission'], provider):
            return None, None, None, None, ('AUTO_MODE_NOT_AUTHORIZED: Gate 1 did not authorize Auto Mode for %s '
                                            '(see `kw mission start --launch %s --auto`)' % (provider, provider))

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
        scoped_tools=scoped_tools,
        auto=auto,
    )
    if err:
        return None, None, None, None, err
    skill_root = '.claude' if provider == 'claude' else '.agents'
    skill_present = (repo / skill_root / 'skills' / 'kuwaken' / 'SKILL.md').is_file() and not (
        repo / skill_root / 'skills' / 'kuwaken' / 'SKILL.md').is_symlink()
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


def _probe_version(provider, exe):
    """Best-effort version line of a native CLI, run without the filtered credentials; UNKNOWN when unreadable."""
    env = {k: v for k, v in os.environ.items() if k not in NATIVE_DROPPED_CREDENTIALS[provider]}
    try:
        out = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=20, env=env)
    except (OSError, subprocess.SubprocessError):
        return 'UNKNOWN'
    line = _first_line(out.stdout) if out.returncode == 0 else ''
    return line if line and _display_safe(line) else 'UNKNOWN'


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
                _err('kw adapter profile: --provider given twice')
                return 2
            provider = items.pop(0)
        else:
            filtered.append(flag)
    if not provider:
        _err('kw adapter profile: --provider is required')
        return 2
    profile, _, fmt, meta, err = _resolve_profile(provider, filtered, allow_mode_and_format=True)
    if err:
        _err('kw adapter profile: BLOCKED: %s' % err)
        return 2
    skill_present, _ = meta
    if fmt != 'json':
        # A printed native command would run later without any admission check and with the parent's credentials.
        names = {'codex': 'Codex', 'claude': 'Claude', 'agy': 'AGY', 'copilot': 'Copilot'}
        _err('kw adapter profile: %s profiles are diagnostic only; use --format json or kw %s' % (
            names.get(provider, provider), provider))
        return 2
    out = dict(profile, skill='PRESENT' if skill_present else 'NOT_SEEN')
    out['limitations'] = list(profile['limitations']) + [
        'diagnostic only: not a launch command and no authority; admission is checked again only by kw ' + provider]
    _emit(json.dumps(out, sort_keys=True) + '\n')
    return 0


def _native_executable(provider):
    """shutil.which, made absolute while the caller's directory is still current. The version probe and the session
    run from the repository, where a relative PATH entry would name another file. Links are not resolved."""
    found = shutil.which(provider)
    return found if found is None or os.path.isabs(found) else os.path.join(os.getcwd(), found)


GITHUB_CREDENTIALS = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')
# Removed from the child only, per provider, so the native subscription login is what remains to be used.
NATIVE_DROPPED_CREDENTIALS = {
    'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', *GITHUB_CREDENTIALS),
    'agy': ('GEMINI_API_KEY', 'GOOGLE_API_KEY', *GITHUB_CREDENTIALS),
}


def _require_launcher_now(provider, kuwaken_bin):
    # Only the guided Copilot worker is given no launcher of its own.
    from kuwaken import delivery

    launcher = _resolve_kuwaken_bin()
    delivery.require(launcher is not None and (kuwaken_bin == launcher or (provider == 'copilot' and kuwaken_bin is None)),
                     'LAUNCHER_NOT_IDENTIFIED')


def _grant_files(directory):
    from kuwaken import delivery

    return delivery.present(directory / 'grant.json') or delivery.present(directory / 'mission.jsonl')


def _confirm_launch(provider, repo, profile, kuwaken_bin):
    """Admission checks, in this order: read the live grant and its checkout binding, verify the launcher, compare
    the expiry. The same for every provider and mode: a grant that is present must be valid even for a session that
    takes no authority from it. Only implement mode receives the grant. The caller starts the native process next.
    This is not atomic: anything can still change between a check and that start."""
    from kuwaken import delivery, mission

    if provider == 'claude':  # Claude Code starts the project's MCP servers, so ours must be this runtime
        from kuwaken import initializer
        problem = initializer.mcp_problem(repo)
        delivery.require(problem is None, 'MCP_RUNTIME_MISMATCH: %s' % problem)
    held = None
    implement = profile['mode'] == 'implement'
    directory = Path(profile['mission_dir']) if profile.get('mission_dir') else None
    delivery.require(directory is None or not directory.is_symlink(), 'MISSION_DIRECTORY_UNSAFE')
    if implement or (directory is not None and _grant_files(directory)):
        with mission.Mission(repo, directory) as held:
            delivery.require(not implement or held.grant['digest'] == profile['grant_sha256'], 'GRANT_BINDING_CHANGED')
            _require_grant_binding(repo, held)
    _require_launcher_now(provider, kuwaken_bin)
    if held is not None:
        held._live()


def _agy_mode_choices(help_text):
    """Return declared choices for the exact `--mode` option in AGY help output, or None if absent/ambiguous."""
    lines = help_text.splitlines()
    blocks = []
    index = 0
    while index < len(lines):
        match = re.match(r'^([ \t]+)--mode(?=[ \t]|$)(.*)$', lines[index])
        if match:
            indent = len(match.group(1))
            parts = [match.group(2)]
            index += 1
            while index < len(lines):
                nxt = lines[index]
                if not nxt.strip() or re.match(r'^[ \t]+-', nxt) or (len(nxt) - len(nxt.lstrip(' \t'))) <= indent:
                    break
                parts.append(nxt.strip())
                index += 1
            blocks.append(' '.join(part.strip() for part in parts if part.strip()))
            continue
        index += 1
    if len(blocks) != 1:
        return None
    choice_lists = []
    for group in re.findall(r'\(([^()]+)\)', blocks[0]):
        cleaned = re.sub(r'^\s*choices\s*:\s*', '', group, flags=re.IGNORECASE)
        has_comma, has_pipe = ',' in cleaned, '|' in cleaned
        if has_comma == has_pipe:  # require exactly one list delimiter (not prose or mixed punctuation)
            continue
        sep = ',' if has_comma else '|'
        tokens = []
        valid = True
        for raw in cleaned.split(sep):
            item = raw.strip()
            if len(item) >= 2 and item[0] == item[-1] and item[0] in ('"', "'"):
                item = item[1:-1]
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', item):
                valid = False
                break
            tokens.append(item)
        if valid and len(tokens) >= 2:
            choice_lists.append(tokens)
    return choice_lists[0] if len(choice_lists) == 1 else None


def _supports_auto(exe, provider='claude'):
    """True only when the installed native CLI itself lists `auto` among its mode choices."""
    env = {k: v for k, v in os.environ.items() if k not in NATIVE_DROPPED_CREDENTIALS.get(provider, ())}
    try:
        out = subprocess.run([exe, '--help'], capture_output=True, text=True, timeout=20, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False
    if out.returncode != 0:
        return False
    if provider == 'claude':
        _, found, after = out.stdout.partition('--permission-mode <mode>')
        return bool(found) and '"auto"' in after.split('\n  --', 1)[0]
    if provider == 'agy':
        # Go-based CLIs (including agy) print --help to stderr; accept exactly one unambiguous --mode declaration.
        mode_streams = [stream for stream in (out.stdout, out.stderr)
                        if re.search(r'(?m)^[ \t]+--mode(?=[ \t]|$)', stream)]
        if len(mode_streams) != 1:
            return False
        choices = _agy_mode_choices(mode_streams[0])
        return choices is not None and 'auto' in choices
    return False


def _native_invocation(provider, exe, repo, profile, kuwaken_bin, mode_args=()):
    from kuwaken import adapters, delivery, mission_run, safety

    delivery.require(os.environ.get('KUWAKEN_SESSION') != '1', 'NESTED_NATIVE_LAUNCH')
    _require_launcher_now(provider, kuwaken_bin)
    env = _session_env(profile, repo, kuwaken_bin)
    native_version = None
    for name in NATIVE_DROPPED_CREDENTIALS.get(provider, ()):
        env.pop(name, None)
    if provider == 'codex':
        # Before any Codex process starts. See safety.CODEX_IMPLEMENT.
        delivery.require(profile['mode'] != 'implement',
                         safety.CODEX_IMPLEMENT + ': kw codex starts only with --mode observe in this release')
        for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN',
                     'OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_ACCESS_TOKEN'):
            env.pop(name, None)
        try:
            config, requirements, native_version = mission_run._codex_config(exe, repo, env)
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
                             error or 'GRANT_BINDING_CHANGED')
    if provider in adapters.NATIVE_MODE_ARGS and profile['mode'] == 'implement':
        # The version probe takes time. Re-read the live grant, baseline and checkout before launch.
        flags = ['--repo', str(repo), '--mission', profile['mission_dir'], '--mode', 'implement']
        if profile['evidence_dir']:
            flags += ['--evidence', profile['evidence_dir']]
        if profile.get('scoped_tools'):
            flags.append('--scoped-tools')
        if profile.get('auto'):
            flags.append('--auto')
        current, _, _, _, error = _resolve_profile(provider, flags, allow_mode_and_format=True)
        delivery.require(error is None and current['grant_sha256'] == profile['grant_sha256'],
                         error or 'GRANT_BINDING_CHANGED')
    daemon = ()
    if provider == 'codex' and native_version == '0.180.0' and mode_args[:1] != ('exec',):
        # 0.180.0 otherwise runs the session in a shared background server, which does not take this environment.
        daemon = ('--no-daemon',)
    return [exe, *daemon, *mode_args, *profile['args']], env, native_version


def _cmd_native(provider, rest, launch=None):
    from kuwaken import delivery

    from kuwaken import adapters

    codex = provider == 'codex'
    moded = codex or provider in adapters.NATIVE_MODE_ARGS
    if rest and rest[0] in ('-h', '--help', 'help'):
        if provider == 'claude':
            flags = '[--mode observe|implement] [--auto] [--scoped-tools] [--verbose]'
        elif provider == 'agy':
            flags = '[--mode observe|implement] [--auto] [--verbose]'
        elif moded:
            flags = '[--mode observe|implement] [--verbose]'
        else:
            flags = '[--allow-kuwaken] [--no-auto-update] [--verbose]'
        sys.stdout.write('usage: kw %s [--repo PATH] [--mission DIR] [--evidence DIR] %s\n' %
                         (provider, flags))
        return 0
    verbose = False
    filtered_rest = []
    for arg in rest:
        if arg in ('--verbose', '-v') and not verbose:
            verbose = True
        else:
            filtered_rest.append(arg)
    rest = filtered_rest
    if os.environ.get('KUWAKEN_SESSION') == '1':
        _err('kw %s: BLOCKED: already inside an active KUWAKEN session (KUWAKEN_SESSION=1); nested launch refused'
             % provider)
        return 2
    if moded and any(arg in ('--format', '--allow-kuwaken', '--no-auto-update') for arg in rest):
        _err('kw %s: BLOCKED: unsupported launch option' % provider)
        return 2
    profile, repo, _, meta, err = _resolve_profile(provider, rest, allow_mode_and_format=moded)
    if err:
        _err('kw %s: BLOCKED: %s' % (provider, err))
        return 2
    skill_present, kuwaken_bin = meta
    if not kuwaken_bin:
        # A session expects to run `kw`; without a verified one it could run another program of that name.
        _err('kw %s: BLOCKED: LAUNCHER_NOT_IDENTIFIED: %s. Run from an installed kw (see `kw doctor`).'
             % (provider, _resolve_launcher()[1]))
        return 2
    exe = _native_executable(provider)
    if not exe:
        _err('kw %s: BLOCKED: native %s executable not found on PATH' % (provider, provider))
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        _err('kw %s: BLOCKED: interactive terminal required' % provider)
        return 2
    if profile.get('auto') and not _supports_auto(exe, provider):
        _err('kw %s: BLOCKED: AUTO_MODE_UNSUPPORTED: the installed CLI does not list the auto permission mode' % provider)
        return 2
    if provider in adapters.NATIVE_MODE_ARGS:
        version = _probe_version(provider, exe)
    elif not codex:
        version = _probe_copilot_version(exe)
    try:
        from kuwaken import check as kw_check
        # Native mode providers get the verified brief as their first prompt: at first launch and on restart.
        prompt, resent = None, None
        if launch is not None:
            prompt, _ = kw_check.brief_prompt(repo, profile['mission_dir'], launch['brief_sha256'])
        elif provider in adapters.NATIVE_MODE_ARGS and profile['mode'] == 'implement':
            prompt, resent = kw_check.brief_prompt(repo, profile['mission_dir'])
        if provider == 'agy':
            mode_args = () if prompt is None else ('--prompt-interactive', prompt)
        else:
            # The prompt goes first, before any list-style flag that would otherwise swallow it.
            mode_args = () if prompt is None else (prompt,)
            if launch is not None:
                mode_args += ('--session-id', launch['session_id'])
        argv, env, native_version = _native_invocation(provider, exe, repo, profile, kuwaken_bin, mode_args)
        if prompt is not None:
            kw_check.require_argument_room(argv, env)
        header = 'kw %s: mode=%s assurance=%s grant=%s skill=%s version=%s' % (
            provider, profile['mode'], profile['assurance'],
            profile['grant_sha256'][:12] if profile['grant_sha256'] else 'none',
            'PRESENT' if skill_present else 'NOT_SEEN', native_version if codex else version)
        _err(_ui.format_line('ok', header, stream=sys.stderr))
        if verbose:
            _err('launcher=%s' % kuwaken_bin)
            _err('Limitations: ' + '; '.join(profile['limitations']))
        else:
            extra_note = '--add-dir grants path access (POLICY_ONLY); ' if provider == 'copilot' else ''
            _err(_ui.format_line(
                'warn',
                'scope: %srepository verification only; execution confinement is UNKNOWN; authentication mode is not verified (%s; not security boundaries; use --verbose for full limitations)'
                % (extra_note, profile['assurance']),
                stream=sys.stderr))
        sys.stdout.flush()
        sys.stderr.flush()
        usage_before = _usage_fingerprint(profile.get('usage_file'))
        obs_token = kw_check.begin_session_observation(provider)
        mode_args_now = profile['args']
        if provider == 'claude' and '--permission-mode' in mode_args_now:
            requested = mode_args_now[mode_args_now.index('--permission-mode') + 1]
        elif provider == 'agy' and '--mode' in mode_args_now:
            requested = mode_args_now[mode_args_now.index('--mode') + 1]
        else:
            requested = 'provider-default'
        if provider in adapters.NATIVE_MODE_ARGS:
            _err('permission-mode: requested=%s effective=UNKNOWN' % requested)
        # Recorded before admission, so nothing comes between the admission checks and the start of the session.
        launch_id = kw_check.record_session_start(
            profile.get('mission_dir'), provider, profile['mode'], requested,
            launch or ({'brief_sha256': resent} if resent else None))
        try:
            _confirm_launch(provider, repo, profile, kuwaken_bin)
            completed = subprocess.run(argv, cwd=str(repo), env=env)
        except BaseException as exc:
            kw_check.finish_session_observation(
                profile.get('mission_dir'), provider, profile['mode'], obs_token, None, launch_id,
                'INTERRUPTED' if isinstance(exc, KeyboardInterrupt) else 'LAUNCH_FAILED')
            raise
        ext_writes = kw_check.finish_session_observation(
            profile.get('mission_dir'), provider, profile['mode'], obs_token, completed.returncode, launch_id,
            'SIGNALLED' if completed.returncode < 0 else 'ENDED')
    except delivery.Rejected as exc:
        _err('kw %s: BLOCKED: %s' % (provider, exc))
        return 2
    except OSError as exc:
        from kuwaken import check as kw_check
        _err('kw %s: BLOCKED: could not launch %s: %s' % (provider, provider, kw_check.launch_failure(exc)))
        return 2
    if ext_writes:
        _err(_ui.format_line(
            'warn',
            'kw %s: observed %d external provider file change(s) outside repository (observation only, not prevented; POLICY_ONLY)'
            % (provider, len(ext_writes)),
            stream=sys.stderr))
    if profile.get('usage_file'):
        _err('kw %s: usage_artifact=%s' % (provider, _verify_usage_artifact(profile['usage_file'], usage_before)))
    if completed.returncode < 0:
        _err('kw %s: BLOCKED: %s ended by signal %d.' % (provider, provider, -completed.returncode))
        return 2
    return completed.returncode


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    dropped = safety.restrict_path(args)
    if dropped:
        _err('kw: ignored %d PATH entries that are relative or inside this checkout' % dropped)
    if not args:
        sys.stderr.write(USAGE)
        return 2
    command, rest = args[0], args[1:]
    if command in ('-h', '--help', 'help'):
        if not rest:
            sys.stdout.write(USAGE)
            return 0
        if rest in (['--all'], ['-a']):
            sys.stdout.write(USAGE_ALL)
            return 0
        _err('usage: kw --help [--all]')
        return 2
    if command in ('-V', '--version', 'version'):
        if rest:
            _err('usage: kw --version')
            return 2
        sys.stdout.write(_version_line() + '\n')
        return 0
    if command == 'verify' and any(item == '--mission' or item.startswith('--mission=') for item in rest):
        from kuwaken import mission_run
        return mission_run.verify_main(rest)
    if command in PASSTHROUGH:
        return _passthrough(command, rest)
    if command == 'doctor':
        if rest and rest[0] == 'preflight':
            from kuwaken import preflight
            if any(item == '--delivery' or item.startswith('--delivery=') for item in rest[1:]):
                _err('kw doctor preflight: BLOCKED: %s (GHSA-4p2r-qg5r-v8h6)' % safety.DELIVERY)
                return 2
            parsed = preflight.parse_arguments(rest[1:])
            if parsed is None:
                _err(preflight.usage())
                return 2
            for line in preflight.run(*parsed):
                _emit(line + '\n')
            return 0
        repo_path = None
        verbose = False
        as_json = False
        items = list(rest)
        while items:
            flag = items.pop(0)
            if flag == '--repo' and items and repo_path is None:
                repo_path = items.pop(0)
            elif flag in ('--verbose', '-v') and not verbose:
                verbose = True
            elif flag == '--json' and not as_json:
                as_json = True
            else:
                _err('usage: kw doctor [--repo PATH] [--verbose] [--json] | preflight')
                return 2
        return _doctor(repo_path=repo_path, verbose=verbose, as_json=as_json)
    if command == 'status':
        return _status(rest)
    if command == 'adapter':
        if rest and rest[0] == 'profile':
            return _cmd_adapter_profile(rest[1:])
        from kuwaken import adapters  # imported lazily so the other commands are unaffected
        return adapters.main(rest)
    if command in ('copilot', 'codex', 'claude', 'agy'):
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
    if command == 'worker':
        from kuwaken import worker
        return worker.main(rest)
    if command == 'check':
        from kuwaken import check
        return check.main(rest)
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
    _err(f'kw: unknown command {command!r}')
    sys.stderr.write(USAGE)
    return 2
