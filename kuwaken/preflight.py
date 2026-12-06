"""Bounded local capability preflight for the read-only doctor command.

Observed facts (`fact.*`) are kept apart from classifications (`classification.*`). Nothing here reads
credentials, calls a model, or changes provider configuration or permissions. Write probes touch only a
disposable temporary fixture; operator-named paths receive stat and access checks only. The default run uses no
network. The opt-in `--delivery` section asks the native `gh` CLI, under its own authentication, for one
repository readback; it mutates nothing and prints no command output."""

import errno
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .initializer import NATIVE_LAUNCHERS

STATES = ('OBSERVED', 'POLICY_ONLY', 'TECHNICALLY_ENFORCED', 'UNKNOWN', 'NOT_SUPPORTED')
_TIMEOUT = 3
_MAX_CAPTURE = 4096
_MAX_DETAIL = 128
_MAX_PATHS = 4
_PERMISSION_ERRNOS = (errno.EACCES, errno.EPERM, errno.EROFS)
_FIXTURE_ID = 'fixture=capability-preflight'
_FIXTURE_QUOTED = 'quoted=a  b'
_FIXTURE_OP = 'operation=print-and-cwd'
_FIXTURE = (f"printf '{_FIXTURE_ID}\\n'; pwd; printf 'quoted=%s\\n' 'a  b'; printf '{_FIXTURE_OP}\\n'")
_VERSION_NUMBER = re.compile(r'(?:^|[\s(v])([0-9]+(?:\.[0-9]+){1,3})(?=$|[\s(),.;])')
_USAGE = ('usage: python3 -m kuwaken doctor preflight [--declared LAUNCHER=VERSION ...] [--path PATH ...]\n'
          '       [--delivery OWNER/NAME --evidence DIR]')
_REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*')
_PROBE_BRANCH = 'kuwaken-preflight-probe'
_DELIVERY_FACTS = ('git', 'gh', 'hooks', 'repository_readback', 'write_permission', 'transport_readback', 'terminal',
                   'evidence_directory')


def _state(value):
    if value not in STATES:
        raise ValueError(f'not a capability state: {value}')
    return value


def _validated_executable(name):
    candidate = shutil.which(name)
    if not candidate:
        return None
    try:
        path = Path(candidate).resolve(strict=True)
        mode = path.stat().st_mode
    except (OSError, RuntimeError):
        return None
    if not stat.S_ISREG(mode) or not os.access(str(path), os.X_OK):
        return None
    return path


def _safe_text(value):
    """First line only, printable ASCII only, bounded: no terminal control or escape sequences survive."""
    lines = (value or '').splitlines()
    line = lines[0][:_MAX_DETAIL] if lines else ''
    return ''.join(c if ' ' <= c <= '~' else '?' for c in line)


def _decode(data):
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return None


def _minimal_env(home):
    """Only what a launcher needs to start: a search path, a fixed locale and an empty home directory."""
    return {'PATH': os.environ.get('PATH', ''), 'LC_ALL': 'C', 'HOME': home}


def _bounded_run(args, cwd=None, env=None, timeout=_TIMEOUT, limit=_MAX_CAPTURE):
    """Run an argument vector (never a shell string) with a time and capture limit (POSIX only).

    Returns (status, stdout, stderr) with status OK, NONZERO, TIMEOUT, OUTPUT_LIMIT, ERROR or UNSUPPORTED.
    The child leads its own process group. On timeout or excess output that group is killed, which releases
    pipes held by its descendants; descendants that leave the group by their own means are not tracked.
    At most limit + 1 bytes are read from each stream and no helper threads are used."""
    if os.name != 'posix':
        return 'UNSUPPORTED', b'', b''
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, shell=False, start_new_session=True)
    except (OSError, ValueError):
        return 'ERROR', b'', b''
    out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
    captured = {out_fd: bytearray(), err_fd: bytearray()}
    selector = selectors.DefaultSelector()
    status = 'OK'
    try:
        for stream in (proc.stdout, proc.stderr):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + timeout
        while selector.get_map() and status == 'OK':
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = 'TIMEOUT'
                break
            for key, _ in selector.select(remaining):
                buffer = captured[key.fd]
                try:
                    data = os.read(key.fd, min(65536, limit + 1 - len(buffer)))
                except BlockingIOError:
                    continue
                except OSError:
                    data = b''
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                buffer += data
                if len(buffer) > limit:
                    status = 'OUTPUT_LIMIT'
        if status == 'OK':
            try:
                proc.wait(timeout=max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                status = 'TIMEOUT'
    except (OSError, ValueError):
        status = 'ERROR'
    finally:
        if status != 'OK':
            # The leader is not reaped yet, so its group id cannot belong to an unrelated process.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        selector.close()
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    if status == 'OK' and proc.returncode != 0:
        status = 'NONZERO'
    return status, bytes(captured[out_fd]), bytes(captured[err_fd])


def _version_number(detail):
    match = _VERSION_NUMBER.search(detail or '')
    return match.group(1) if match else None


def _version_probe(path, home=os.devnull):
    """Run only `<validated executable> --version` with a minimal environment.

    Returns (probe status, version number or None). Only a bare version number is ever reported, so no other
    provider output (including anything resembling a credential) reaches the result."""
    status, out, err = _bounded_run([str(path), '--version'], env=_minimal_env(home))
    if status != 'OK':
        return status, None
    text = _decode(out if out.strip() else err)
    if text is None:
        return 'ENCODING', None
    number = _version_number(_safe_text(text.strip()))
    return ('OK', number) if number else ('NO_VERSION', None)


def _interpreter():
    implementation = getattr(sys, 'implementation', None)
    name = getattr(implementation, 'name', None)
    version = getattr(implementation, 'version', None)
    if not name or version is None:
        return 'UNKNOWN'
    try:
        rendered = '.'.join(str(part) for part in version[:3])
    except (TypeError, IndexError):
        return 'UNKNOWN'
    return _safe_text(f'{name} {rendered}')


def _shell_fixture(name, path, cwd):
    """Run the fixed fixture in one shell. Returns (status, decoded stdout or None)."""
    args = [str(path), '--noprofile', '--norc'] if name == 'bash' else [str(path), '--no-config']
    status, out, _ = _bounded_run(args + ['-c', _FIXTURE], cwd=cwd, env=_minimal_env(cwd))
    if status != 'OK':
        return status, None
    text = _decode(out)
    return ('OK', text) if text is not None else ('ENCODING', None)


def _normalize_fixture(output, fixture_dir):
    """Reduce raw fixture output to semantic fields, or None when it is not the expected fixture output.

    Interpreter-specific rendering (logical versus physical working directory) is compared by file identity."""
    if output is None:
        return None
    lines = output.splitlines()
    if len(lines) != 4 or lines[0] != _FIXTURE_ID or lines[2] != _FIXTURE_QUOTED or lines[3] != _FIXTURE_OP:
        return None
    try:
        in_fixture = os.path.samefile(lines[1], fixture_dir)
    except (OSError, ValueError):
        return None
    return (lines[0], in_fixture, lines[2], lines[3])


def _classify_equivalence(bash, fish):
    """PASS only for two well-formed, semantically equal results in the fixture; UNKNOWN when either is
    missing or malformed (including identical malformed output); MISMATCH when both are well formed but differ."""
    if bash is None or fish is None:
        return 'UNKNOWN'
    if bash != fish:
        return 'MISMATCH'
    return 'PASS' if bash[1] else 'UNKNOWN'


def _classify_identity(binary_number, declared):
    if binary_number is None or declared is None:
        return 'UNKNOWN'
    return 'MATCH' if binary_number == declared else 'MISMATCH'


def _create_probe(root, directory):
    """Create and remove one empty file in a directory that must lie inside the disposable fixture root.

    Returns ALLOWED, DENIED:<errno name> (permission-type errors) or ERROR:<errno name>."""
    real_root = os.path.realpath(root)
    real_directory = os.path.realpath(directory)
    if os.path.commonpath([real_root, real_directory]) != real_root or real_directory == real_root:
        return 'ERROR:OUTSIDE_FIXTURE'
    target = os.path.join(real_directory, '.kuwaken-probe')
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        name = errno.errorcode.get(exc.errno, 'UNKNOWN')
        return ('DENIED:' if exc.errno in _PERMISSION_ERRNOS else 'ERROR:') + name
    os.close(descriptor)
    try:
        os.unlink(target)
    except OSError:
        return 'ERROR:CLEANUP'
    return 'ALLOWED'


def _control_established(open_outcome, locked_outcome):
    """A negative control needs the same operation to succeed on an unrestricted sibling and to be denied
    (permission-type error) on the restricted one. A mode bit alone never establishes it."""
    return open_outcome == 'ALLOWED' and locked_outcome.startswith('DENIED:')


def _classify_restriction(outcome, control_established, restriction_attempted):
    """Enforcement classification for one fixture, operation and execution context only.

    An unrestricted target that accepts the operation is POLICY_ONLY. A restriction that was attempted but did
    not deny the operation, or whose denial lacks a negative control, is UNKNOWN."""
    if outcome == 'ALLOWED' and not restriction_attempted:
        return _state('POLICY_ONLY')
    if outcome.startswith('DENIED:') and control_established:
        return _state('TECHNICALLY_ENFORCED')
    return _state('UNKNOWN')


def _init_repo(repo, git, home):
    """Create a throwaway repository: `git init` when git is available, otherwise a bare `.git` directory."""
    if git is not None:
        env = dict(_minimal_env(home), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        _bounded_run([str(git), 'init', '-q'], cwd=repo, env=env)
    os.makedirs(os.path.join(repo, '.git'), exist_ok=True)


def _git_read(git, repo, home):
    if git is None:
        return 'UNKNOWN'
    env = dict(_minimal_env(home), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    return _bounded_run([str(git), 'rev-parse', '--git-dir'], cwd=repo, env=env)[0]


def _filesystem_probes(root, git):
    """Probe an unrestricted and a restricted (.git mode 0500) throwaway repository inside root."""
    probes = {}
    for name in ('open', 'locked'):
        repo = os.path.join(root, name)
        os.mkdir(repo)
        _init_repo(repo, git, root)
        git_dir = os.path.join(repo, '.git')
        restored = None
        try:
            if name == 'locked':
                restored = stat.S_IMODE(os.stat(git_dir).st_mode)
                os.chmod(git_dir, 0o500)
            probes[name] = {
                'git_mode': oct(stat.S_IMODE(os.stat(git_dir).st_mode))[2:].zfill(4),
                'worktree': _create_probe(root, repo),
                'git': _create_probe(root, git_dir),
                'git_read': _git_read(git, repo, root),
            }
        finally:
            if restored is not None:
                os.chmod(git_dir, restored)
    return probes


def _filesystem_lines(probes):
    lines = []
    for name, probe in probes.items():
        prefix = f'fact.fixture.{name}'
        lines.append(f'{prefix}.git.mode={probe["git_mode"]}')
        lines.append(f'{prefix}.git.operation.create_file={probe["git"]}')
        lines.append(f'{prefix}.worktree.operation.create_file={probe["worktree"]}')
        lines.append(f'{prefix}.git.operation.read_git_dir={probe["git_read"]}')
    open_git, locked = probes['open']['git'], probes['locked']
    control = _control_established(open_git, locked['git'])
    lines.append(f'fact.fixture.negative_control={"ESTABLISHED" if control else "NOT_ESTABLISHED"}')
    failing = [(resource, locked[resource]) for resource in ('git', 'worktree')
               if locked[resource].startswith(('DENIED:', 'ERROR:'))]
    for resource, outcome in failing:
        kind, _, code = outcome.partition(':')
        lines.append('fact.fixture.failing_boundary='
                     f'resource={"git_metadata" if resource == "git" else "worktree"} operation=create_file '
                     f'boundary={"permission-denied" if kind == "DENIED" else "other-error"} errno={code}')
    if not failing:
        lines.append('fact.fixture.failing_boundary=NONE_OBSERVED')
    lines.append('classification.capability.fixture_filesystem_probes=' + _state('OBSERVED'))
    lines.append('classification.capability.fixture_git_write_restriction.open='
                 + _classify_restriction(open_git, False, False))
    lines.append('classification.capability.fixture_git_write_restriction.locked='
                 + _classify_restriction(locked['git'], control, True))
    return lines


def _path_lines(index, raw):
    """Non-mutating stat and access checks for one operator-named path; contents are never read."""
    prefix = f'fact.path.{index}'
    lines = [f'{prefix}.name={_safe_text(raw)}']
    try:
        mode = os.stat(raw).st_mode
    except (OSError, ValueError):
        return lines + [f'{prefix}.exists=NO_OR_UNKNOWN', f'classification.path.{index}.write_restriction=UNKNOWN']
    kind = 'directory' if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode) else 'other'
    readable, writable = os.access(raw, os.R_OK), os.access(raw, os.W_OK)
    lines += [f'{prefix}.type={kind}', f'{prefix}.access.read={"YES" if readable else "NO"}',
              f'{prefix}.access.write={"YES" if writable else "NO"}']
    # A denied os.access result is not proof of enforcement for this path.
    state = 'POLICY_ONLY' if writable else 'UNKNOWN'
    return lines + [f'classification.path.{index}.write_restriction={_state(state)}']


def _prerequisites(python_ok, git_present, fixture_available):
    """Stage-specific classification. Shell availability and delivery facts never feed the implementation result."""
    if not python_ok or not git_present:
        implementation = 'BLOCKED'
    elif not fixture_available:
        implementation = 'UNKNOWN'
    else:
        implementation = 'READY'
    return {'implementation': implementation, 'acceptance': 'UNKNOWN', 'delivery': 'UNKNOWN'}


def _remote_facts(name, facts):
    """Apply the native delivery checks to one repository. Unproved outcomes stay UNKNOWN."""
    from . import delivery_native as native

    repository = 'https://github.com/' + name
    request = {'repository': repository, 'expected_branch': _PROBE_BRANCH, 'operations': [], 'required_ci': [],
               'remote': {'destination': repository, 'expected_ref': 'refs/heads/' + _PROBE_BRANCH},
               'pull_request': {'base': '', 'draft': True}}
    seen = []
    try:
        remote = native.NativeRemote(Path.cwd(), request)
        remote.check_hooks()
        facts['hooks'] = 'OBSERVED'
        read = remote.gh_json

        def observe(*args):
            seen.append(read(*args))
            return seen[-1]

        remote.gh_json = observe
        remote.preflight()
    except native.d.Rejected as error:
        code = str(error)
        if code == 'NATIVE_CONFIGURED_HOOK':
            facts['hooks'] = 'NOT_SUPPORTED'
        elif code == 'GH_WRITE_CAPABILITY_UNVERIFIED' and seen:
            facts['repository_readback'] = 'OBSERVED'
            if seen[-1].get('viewerPermission') in ('READ', 'TRIAGE', 'NONE') or seen[-1].get('isArchived') is True:
                facts['write_permission'] = 'NOT_SUPPORTED'
    except (OSError, ValueError):
        pass
    else:
        facts['repository_readback'] = facts['write_permission'] = 'OBSERVED'
        try:
            # Git-over-HTTPS read with the same credential helper delivery uses. It cannot show push capability.
            remote.ref(remote.destination, remote.ref_name)
        except (native.d.Rejected, OSError, ValueError):
            pass
        else:
            facts['transport_readback'] = 'OBSERVED'


def _evidence_fact(raw):
    """The existing private journal rules, applied to a name inside the directory. Nothing is written."""
    if os.name != 'posix':
        return 'NOT_SUPPORTED'
    from . import delivery_native as native

    try:
        # The null device contains nothing: repository containment is decided by the external-location rule.
        native._private_journal(Path(os.devnull), os.path.join(raw, _PROBE_BRANCH))
    except (native.d.Rejected, FileNotFoundError, NotADirectoryError):
        return 'NOT_SUPPORTED'
    except (OSError, ValueError, RuntimeError):
        return 'UNKNOWN'
    return 'OBSERVED'


def _terminal_fact():
    try:
        return 'OBSERVED' if sys.stdin.isatty() else 'NOT_SUPPORTED'
    except (AttributeError, OSError, ValueError):
        return 'UNKNOWN'


def delivery_profile(facts):
    """NATIVE_DELIVER needs every fact observed; an observed gap means handoff; anything else is UNKNOWN."""
    values = [facts.get(name, 'UNKNOWN') for name in _DELIVERY_FACTS]
    if all(value == 'OBSERVED' for value in values):
        return 'NATIVE_DELIVER'
    return 'NATIVE_HANDOFF' if 'NOT_SUPPORTED' in values else 'UNKNOWN'


def _delivery_lines(name, evidence):
    facts = dict.fromkeys(_DELIVERY_FACTS, 'UNKNOWN')
    for tool in ('git', 'gh'):
        facts[tool] = 'OBSERVED' if _validated_executable(tool) else 'NOT_SUPPORTED'
    if facts['git'] == facts['gh'] == 'OBSERVED':
        _remote_facts(name, facts)
    facts['terminal'] = _terminal_fact()
    facts['evidence_directory'] = _evidence_fact(evidence)
    lines = [f'fact.delivery.{key}={_state(facts[key])}' for key in _DELIVERY_FACTS]
    lines.append('fact.delivery.push_capability=' + _state('UNKNOWN'))
    lines.append(f'classification.delivery.profile={delivery_profile(facts)}')
    # With a captured mission grant, execution needs no terminal; capturing either gate always does.
    lines.append(f'classification.mission.capture={_state(facts["terminal"])}')
    lines.append(f'classification.mission.execution={delivery_profile(dict(facts, terminal="OBSERVED"))}')
    lines.append('note=the delivery profile describes this invocation only and grants no authority; terminal means '
                 'standard input is a TTY, not that an approver is trusted; transport readback is read access only; push '
                 'capability, token scopes, branch rules and the sealed plan are checked by delivery itself or remain '
                 'unverified')
    return lines


def parse_arguments(args):
    """Return ({launcher: declared version}, [paths]) for `--declared L=V` and `--path P` pairs, or None.

    `--delivery OWNER/NAME` with `--evidence DIR` appends a (repository, directory) third element."""
    from .adapters import VERSION_RE

    declared, paths, delivery = {}, [], {}
    index = 0
    while index + 1 < len(args):
        flag, value = args[index], args[index + 1]
        if flag == '--declared':
            launcher, _, version = value.partition('=')
            if launcher not in NATIVE_LAUNCHERS or not VERSION_RE.match(version) or launcher in declared:
                return None
            declared[launcher] = version
        elif flag == '--path':
            if not value or '\0' in value or len(paths) >= _MAX_PATHS:
                return None
            paths.append(value)
        elif flag == '--delivery':
            if flag in delivery or not _REPOSITORY.fullmatch(value):
                return None
            delivery[flag] = value
        elif flag == '--evidence':
            if flag in delivery or not value or '\0' in value:
                return None
            delivery[flag] = value
        else:
            return None
        index += 2
    if index != len(args) or len(delivery) == 1:
        return None
    if delivery:
        return declared, paths, (delivery['--delivery'], delivery['--evidence'])
    return declared, paths


def usage():
    return _USAGE


def _shell_lines(shells, fixture, home):
    lines = []
    for name, path in shells.items():
        if path is None:
            lines.append(f'fact.shell.{name}=UNKNOWN')
            continue
        lines.append(f'fact.shell.{name}=OBSERVED ({_safe_text(str(path))})')
        status, number = _version_probe(path, home)
        lines.append(f'fact.shell.{name}.version={number or "UNKNOWN"}')
        lines.append(f'fact.shell.{name}.version_probe={status}')
    results = {}
    if fixture is not None and all(shells.values()):
        for name, path in shells.items():
            status, output = _shell_fixture(name, path, fixture)
            results[name] = _normalize_fixture(output, fixture)
            lines.append(f'fact.shell.{name}.fixture_run={status}')
            lines.append(f'fact.shell.{name}.fixture_output='
                         + ('WELL_FORMED' if results[name] else 'MALFORMED_OR_UNAVAILABLE'))
    equivalence = _classify_equivalence(results.get('bash'), results.get('fish')) if results else 'UNKNOWN'
    lines.append(f'classification.shell.semantic_equivalence={equivalence}')
    return lines


def _provider_lines(declared, home):
    lines = []
    for launcher, (adapter, _target) in NATIVE_LAUNCHERS.items():
        prefix = f'fact.provider.{launcher}'
        lines.append(f'{prefix}.adapter={adapter}')
        path = _validated_executable(launcher)
        number = None
        if path is None:
            lines.append(f'{prefix}.executable=UNKNOWN')
            lines.append(f'{prefix}.version=UNKNOWN')
        else:
            lines.append(f'{prefix}.executable=OBSERVED ({_safe_text(str(path))})')
            status, number = _version_probe(path, home)
            lines.append(f'{prefix}.version={number or "UNKNOWN"}')
            lines.append(f'{prefix}.version_probe={status}')
        lines.append(f'{prefix}.session_declared_version={declared.get(launcher, "UNKNOWN")}')
        lines.append(f'classification.provider.{launcher}.identity=' + _classify_identity(number, declared.get(launcher)))
    return lines


def run(declared=None, paths=(), delivery=None):
    """Return bounded fact and classification lines without changing the target repository."""
    from .cli import MIN_PYTHON

    declared = declared or {}
    lines = [f'fact.interpreter={_interpreter()}']
    shells = {name: _validated_executable(name) for name in ('bash', 'fish')}
    git = _validated_executable('git')
    try:
        scratch = tempfile.TemporaryDirectory(prefix='kuwaken-preflight-')
    except OSError:
        scratch = None
    fixture = scratch.name if scratch else None
    home = fixture or os.devnull
    try:
        if fixture is None:
            lines.append('fact.fixture=UNAVAILABLE')
        lines += _shell_lines(shells, fixture, home)
        lines.append(f'fact.git.executable={"OBSERVED" if git else "UNKNOWN"}')
        if fixture is None:
            lines.append('classification.capability.fixture_filesystem_probes=' + _state('UNKNOWN'))
        elif os.name != 'posix':
            lines.append('classification.capability.fixture_filesystem_probes=' + _state('NOT_SUPPORTED'))
        else:
            try:
                lines += _filesystem_lines(_filesystem_probes(fixture, git))
            except OSError:
                lines.append('fact.fixture.filesystem=UNAVAILABLE')
                lines.append('classification.capability.fixture_filesystem_probes=' + _state('UNKNOWN'))
        for index, raw in enumerate(paths, 1):
            lines += _path_lines(index, raw)
        lines += _provider_lines(declared, home)
    finally:
        if scratch is not None:
            try:
                scratch.cleanup()
            except OSError:
                lines.append('fact.fixture.cleanup=FAILED')

    stages = _prerequisites(sys.version_info[:2] >= MIN_PYTHON, git is not None, fixture is not None)
    for stage, state in stages.items():
        lines.append(f'classification.prerequisite.{stage}={state}')
    inspected = ('acceptance prerequisites are not inspected here; delivery facts follow and never block '
                 'implementation' if delivery else
                 'delivery and acceptance prerequisites are not inspected here and never block implementation')
    lines.append('note=shell availability and parity qualification are separate from implementation readiness; '
                 + inspected)
    lines.append('fact.permission_context=UNKNOWN')
    lines.append('classification.enforcement=UNKNOWN')
    lines.append('note=disposable fixture results apply only to this fixture, operation and execution context; '
                 'production enforcement is not established')
    if delivery:
        lines += _delivery_lines(*delivery)
    return lines
