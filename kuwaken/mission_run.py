"""The mission lifecycle: derive a Gate 1 grant, resume, capture Gate 2 and close (docs/DELIVERY_EXECUTOR.md).

Each invocation observes, advances to the next gate, pending check or stop, and exits. Delivery reuses the
native executor under the Gate 1 grant. Terminal capture is POLICY_ONLY for both gates."""
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
import unicodedata

from . import delivery as d
from . import protect
from . import delivery_native as native
from . import mission as m
from .native_git import REASON, Journal, clean, refuse_replacements

CONTEXT_CONTRACT = 'kuwaken-mission-context/1'
RECONCILIATION_CONTRACT = 'kuwaken-external-reconciliation/1'
RECONCILIATION_FILE = 'external-reconciliation.json'
RECONCILIATION_IMPORTS = {'plan': 'plan.json', 'delivery_journal': 'delivery.jsonl',
                          'remote_sidecar': 'delivery.jsonl.remote.json'}
RECONCILIATION_SOURCES = dict(RECONCILIATION_IMPORTS, plan='delivery-plan.json',
                              candidate_proof='candidate-proof.json', hosted_authorization=None)
ACCEPTANCE_CONTRACT = 'kuwaken-acceptance/1'
CLOSURE_JOURNAL_CONTRACT = 'kuwaken-closure-journal/1'
LIFECYCLE_CONTRACT = 'kuwaken-lifecycle/1'
CLOSURE_OPERATIONS = ['ready', 'merge', 'trunk_verify', 'receipt']
ACCEPTANCE_KEYS = ('contract gate gate1_sha256 repository base_sha pr_base branch candidate_sha tree pr_number '
                   'required_checks operations retire expires_at backend assurance approver captured_at '
                   'mission_directory digest')
# Only these two inherited variables are dropped; any other GIT_* still refuses in the planner.
DROPPED_ENVIRONMENT = ('GIT_EDITOR', 'GIT_PAGER')
# Reasons meaning this session lacks a capability, so the same command belongs in a session that has it.
HANDOFF = frozenset((
    'GH_UNAVAILABLE', 'GIT_UNAVAILABLE', 'NATIVE_COMMAND_FAILED', 'NATIVE_COMMAND_OUTCOME_UNKNOWN',
    'GH_WRITE_CAPABILITY_UNVERIFIED', 'NATIVE_CONFIGURED_HOOK', 'NON_INTERACTIVE_APPROVAL_REQUIRED',
    'GIT_WRITE_BLOCKED'))
WAITING = ('AWAITING_CI', 'AWAITING_SECURITY_CHECKS', 'AWAITING_CHECKS', 'AWAITING_TRUNK_CHECKS')
GUIDED_BINDING = ' | KUWAKEN guided checks SHA256 '
MAX_WAIT, POLL_SECONDS = 3600, 10
USAGE = (
    'usage: kw mission start --mission-text TEXT --allow PATH [--allow PATH ...] --check CMD [--check CMD ...]\n'
    '           [--repo PATH] [--mission DIR] [--approver NAME] [--hours 1-168] [--init-baseline] [--json]\n'
    '       kw mission prepare --checkout PATH --branch BRANCH [--repo PATH] [--start-sha SHA]\n'
    '           [--base BRANCH] [--mission DIR] [--provider copilot|codex|claude|agy]\n'
    '       kw mission grant --mission-text TEXT --allow PATH [--allow PATH ...] --check NAME [--check NAME ...]\n'
    '           [--repo PATH] [--mission DIR] [--base BRANCH] [--approver NAME] [--hours 1-168] [--attempts 1-2]\n'
    '       kw mission resume [--repo PATH] [--mission DIR] [--message LINE] [--body LINE] [--executor NAME]\n'
    '           [--wait SECONDS] [--mission-text TEXT --allow PATH --check NAME [--attempts 1-2]]\n'
    '       kw mission resume --guided --start-sha SHA --checkout NEW --branch BRANCH --base BRANCH\n'
    '           --mission-text TEXT --allow PATH --check NAME (--security-check NAME | --no-security-checks)\n'
    '           [--trunk-security-check NAME ...] --verify-command TEXT [--provider codex|copilot]\n'
    '           [--repo PATH] [--wait SECONDS]\n'
    '       kw mission accept [--wait SECONDS] [--repo PATH] [--mission DIR] [--retire-branch] [--approver NAME] [--hours 1-168]\n'
    '           [--security-check NAME ...] (required for imported delivery) [--trunk-security-check NAME ...]\n'
    '       kw mission reconcile --repo PATH --mission DIR --delivery DIR --authorization FILE --candidate SHA\n'
    '       kw mission grant --repo PATH --envelope FILE --mission DIR --approver NAME\n'
    '       kw mission status [--repo PATH] [--mission DIR]')
GRANT_VERIFICATION_CONTRACT = 'kuwaken-grant-verification/1'


class ClosureJournal(Journal):
    """The existing hash-chained journal with the events of one accepted closure."""

    FIELDS = {
        'header': 'repository root contract',
        'accept': 'grant_sha256 candidate',
        'begin': 'grant_sha256 step',
        'done': 'grant_sha256 step value',
        'stop': 'grant_sha256 reason',
    }
    STEPS = ('ready', 'merge', 'trunk_verify', 'receipt', 'retire')

    def append(self, event, **fields):
        if event == 'header':
            fields['contract'] = CLOSURE_JOURNAL_CONTRACT
        return super().append(event, **fields)

    def _check(self, entry, status):
        event = entry['event']
        clean(entry)
        if event == 'header':
            d.require(entry['contract'] == CLOSURE_JOURNAL_CONTRACT and d.text(entry['repository'])
                      and d.text(entry['root']), 'JOURNAL_INVALID')
            return
        grant = entry['grant_sha256']
        if event == 'accept':
            d.require('accept' not in status and d.oid(entry['candidate']), 'JOURNAL_INVALID')
            status['accept'] = grant
            return
        d.require(status.get('accept') == grant, 'JOURNAL_INVALID')
        if event == 'stop':
            d.require(REASON.fullmatch(entry['reason']) is not None, 'JOURNAL_INVALID')
            return
        step = entry['step']
        d.require(step in self.STEPS and status.get(step) != 'done', 'JOURNAL_INVALID')
        idx = self.STEPS.index(step)
        d.require(all(status.get(prev) == 'done' for prev in self.STEPS[:idx]), 'JOURNAL_INVALID')
        if event == 'begin':
            d.require(step not in status, 'JOURNAL_INVALID')
            status[step] = 'begun'
        else:
            d.require(status.get(step) == 'begun', 'JOURNAL_INVALID')
            status[step] = 'done'


# ---- repository facts ----

# Commands that read or write working files, and so may run a configured filter.
_WORKTREE_COMMANDS = frozenset(('add', 'checkout', 'commit', 'diff', 'merge', 'reset', 'restore', 'stash', 'status',
                                'switch'))


def _subcommand(args):
    items = iter(args)
    for item in items:
        if item == '-c':
            next(items, None)
        elif not item.startswith('-'):
            return item
    return None


def _git(repo, *args, global_config=False, ok=(0,)):
    tool = shutil.which('git')
    d.require(tool is not None, 'GIT_UNAVAILABLE')
    if _subcommand(args) in _WORKTREE_COMMANDS:
        protect.refuse_repository_programs(repo)
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
    if not global_config:
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    try:
        done = subprocess.run([tool, '--no-optional-locks', '-c', 'core.hooksPath=' + os.devnull,
                               '-c', 'core.fsmonitor=false', '-C', str(repo), *args],
                              env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        raise d.Rejected('GIT_OUTCOME_UNKNOWN') from None
    d.require(done.returncode in ok, 'GIT_FAILED')
    return done.stdout.decode('utf-8', 'strict')


def _line(repo, *args, **kwargs):
    return _git(repo, *args, **kwargs).strip()


def _branch(repo):
    value = _line(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD', ok=(0, 1))
    d.require(bool(value), 'DETACHED_HEAD')
    return value


def _changed(repo):
    out = _git(repo, 'status', '--porcelain', '--untracked-files=all', '--no-renames', '-z')
    return sorted(item[3:] for item in out.split('\0') if item)


def default_directory(repo, branch):
    state = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    key = hashlib.sha256((str(repo) + '\0' + branch).encode('utf-8')).hexdigest()[:16]
    return Path(os.path.abspath(state)) / 'kuwaken' / 'missions' / key


# ---- successive missions ----
# A branch's first mission keeps its default directory; later ones are numbered siblings. States are read from the
# records each mission already has. An end record is the owner's declaration, never acceptance or check evidence.

END_CONTRACT = 'kuwaken-mission-end/1'
END_OUTCOMES = ('COMPLETED', 'ABANDONED', 'INTEGRATED_OUTSIDE')
END_KEYS = 'contract mission_directory grant_file_sha256 outcome unsettled head tree worktree_clean last_check ts digest'
FINISHED = ('ENDED', 'CLOSED', 'VACANT')
AFTER_BASELINE = ('local-checks.json', 'agent-files.json', 'context.json', 'brief', 'telemetry.json')


def slot_directories(repo, branch):
    """The default mission directories of this repository and branch, oldest first."""
    base = default_directory(repo, branch)
    pattern = re.compile(re.escape(base.name) + r'(?:-([2-9]|[1-9][0-9]+))?')
    try:
        names = os.listdir(str(base.parent))
    except FileNotFoundError:
        return []
    found = sorted((int(match.group(1) or 1), name) for name in names for match in [pattern.fullmatch(name)] if match)
    return [base.parent / name for _, name in found]


def _file_sha256(path):
    return hashlib.sha256(d.read(path)).hexdigest() if d.present(path) else None


def _end_record(directory):
    """The validated end record, bound to this directory and to the grant file it ended."""
    value = _private(directory / 'end.json', 'MISSION_END_INVALID')
    d.keys(value, END_KEYS)
    d.require(value['contract'] == END_CONTRACT and value['outcome'] in END_OUTCOMES
              and value['mission_directory'] == str(directory)
              and value['digest'] == d.digest({k: v for k, v in value.items() if k != 'digest'})
              and value['grant_file_sha256'] == _file_sha256(directory / 'grant.json'), 'MISSION_END_INVALID')
    return value


def _closed(directory, gate1):
    receipt, accepted = d.load(directory / 'closure-receipt.json'), d.load(directory / 'acceptance.json')
    return (receipt.get('contract') == LIFECYCLE_CONTRACT and receipt.get('status') == 'CLOSED'
            and receipt.get('gate1_sha256') == gate1['digest'] and receipt.get('gate2_sha256') == accepted['digest'])


def mission_state(repo, directory):
    """VACANT, OPEN, EXPIRED, PARTIAL, UNREADABLE, UNSAFE, ENDED or CLOSED. Only the last two are terminal."""
    try:
        if not d.present(directory):
            return 'VACANT'
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return 'UNSAFE'
        if d.present(directory / 'end.json'):
            try:
                _end_record(directory)
            except (d.Rejected, OSError, ValueError, TypeError, KeyError):
                return 'UNSAFE'
            return 'ENDED'
        records = [d.present(directory / name) for name in ('grant.json', 'mission.jsonl')]
        if not any(records):
            return 'PARTIAL' if any(d.present(directory / name) for name in AFTER_BASELINE) else 'VACANT'
        if not all(records):
            return 'PARTIAL'
        with m.Mission(repo, directory, readonly=True) as held:
            gate1 = held.grant
        if d.present(directory / 'closure-receipt.json'):
            return 'CLOSED' if _closed(directory, gate1) else 'UNREADABLE'
        return 'EXPIRED' if time.time() >= gate1['expires_at'] else 'OPEN'
    except (d.Rejected, OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        return 'UNREADABLE'


def _unfinished(repo, branch):
    return [p for p in slot_directories(repo, branch) if mission_state(repo, p) not in FINISHED]


def _name_unfinished(paths):
    for path in paths:
        print('unfinished mission: %s' % path, file=sys.stderr)


def current_directory(repo, branch):
    """The one unfinished mission; with none, the latest. Two or more must be chosen with --mission."""
    unfinished = _unfinished(repo, branch)
    if len(unfinished) > 1:
        _name_unfinished(unfinished)
        raise d.Rejected('MISSION_AMBIGUOUS')
    if unfinished:
        return unfinished[0]
    found = slot_directories(repo, branch)
    return found[-1] if found else default_directory(repo, branch)


def next_directory(repo, branch):
    """Where a new mission goes. An unfinished one is returned as it is, so that recording over it is refused."""
    found = slot_directories(repo, branch)
    current = current_directory(repo, branch)
    state = mission_state(repo, current)
    if state not in ('ENDED', 'CLOSED'):
        return current
    base = default_directory(repo, branch)
    number = 1 if found[-1] == base else int(found[-1].name.rsplit('-', 1)[1])
    return base.parent / ('%s-%d' % (base.name, number + 1))


def require_startable(repo, branch, directory):
    """Refuse before Gate 1, and again before recording, a second unfinished mission or a used directory."""
    d.require(not directory.is_symlink(), 'UNSAFE_PATH')
    d.require(not d.present(directory / 'end.json'), 'MISSION_ENDED')
    d.require(not d.present(directory / 'grant.json') and not d.present(directory / 'mission.jsonl'), 'GRANT_EXISTS')
    d.require(not any(d.present(directory / name) for name in AFTER_BASELINE), 'MISSION_INCOMPLETE')
    others = [p for p in _unfinished(repo, branch) if p != directory]
    _name_unfinished(others)
    d.require(not others, 'MISSION_UNFINISHED')


@contextlib.contextmanager
def slot_lock(repo):
    """One mission creation or end at a time for a checkout. A cooperating-process lock on .git; no file is added."""
    if not (repo / '.git').is_dir():
        yield  # the caller's own repository checks refuse
        return
    fd = os.open(str(repo / '.git'), os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise d.Rejected('MISSION_START_LOCKED') from None
        yield
    finally:
        os.close(fd)


def _end_facts(repo, directory, outcome, held):
    """What can be read about the mission being ended. Nothing here is verified remotely."""
    from . import check

    unsettled = []
    if held is None:
        unsettled.append('mission:UNREADABLE_OR_INCOMPLETE')
    else:
        unsettled.extend(e['operation'] for e in held.unsettled())
    if d.present(directory / 'closure.jsonl'):
        try:
            events = [json.loads(line) for line in d.read(directory / 'closure.jsonl').splitlines()]
            done = {e.get('step') for e in events if e.get('event') == 'done'}
            unsettled.extend('closure:%s' % e['step'] for e in events
                             if e.get('event') == 'begin' and e['step'] not in done)
        except (ValueError, TypeError, KeyError, AttributeError):
            unsettled.append('closure:UNREADABLE')
    head = _line(repo, 'rev-parse', '--verify', '--quiet', 'HEAD', ok=(0, 1))
    value = dict(contract=END_CONTRACT, mission_directory=str(directory),
                 grant_file_sha256=_file_sha256(directory / 'grant.json'), outcome=outcome, unsettled=unsettled,
                 head=head, tree=_line(repo, 'rev-parse', '--verify', 'HEAD^{tree}') if head else '',
                 worktree_clean=not _changed(repo), last_check=check.status_summary(directory).get('last_check'))
    d.require(outcome == 'ABANDONED' or not unsettled, 'MISSION_OUTCOME_UNRESOLVED')
    return value


@contextlib.contextmanager
def _ending(repo, directory):
    """The mission held exclusively, so that no running check or delivery step is cut across. Yields None for a mission
    that cannot be read, which only ABANDONED can end; one that is merely in use is refused."""
    lock, fd, held = directory / '.check.lock', None, None
    try:
        if d.present(lock):
            fd = os.open(str(lock), os.O_RDWR | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise d.Rejected('MISSION_BUSY') from None
        try:
            held = m.Mission(repo, directory)
        except d.Rejected as error:
            d.require(str(error) != 'JOURNAL_LOCKED', 'MISSION_BUSY')
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            pass
        yield held
    finally:
        if held is not None:
            held.close()
        if fd is not None:
            os.close(fd)


def end_mission(repo, directory, outcome):
    """Write the owner's write-once terminal record. It deletes nothing, accepts nothing and contacts no remote.

    POLICY_ONLY: the session marker and typed YES do not authenticate the owner against a same-user process."""
    d.require(os.environ.get('KUWAKEN_SESSION') != '1', 'MISSION_END_IN_SESSION')
    m.require_terminal()
    d.require(outcome in END_OUTCOMES, 'USAGE')
    d.require(d.present(directory) and stat.S_ISDIR(directory.lstat().st_mode), 'MISSION_DIRECTORY_UNSAFE')
    d.safe_path(directory)
    d.require(repo not in directory.parents and directory != repo, 'JOURNAL_INSIDE_REPOSITORY')
    d.require(not d.present(directory / 'end.json'), 'MISSION_ENDED')
    d.require(not d.present(directory / 'closure-receipt.json'), 'MISSION_CLOSED')
    d.require(mission_state(repo, directory) != 'VACANT', 'GRANT_MISSING')
    with _ending(repo, directory) as held:
        shown = _end_facts(repo, directory, outcome, held)
    print(json.dumps(shown, sort_keys=True, indent=2), file=sys.stderr)
    print('This ends the mission permanently. It is an owner declaration: not acceptance, not verified integration and '
          'not evidence that checks passed.', file=sys.stderr)
    m.confirm('Type YES to end this mission: ')
    with slot_lock(repo), _mission_lock(directory), _ending(repo, directory) as held:
        d.require(_end_facts(repo, directory, outcome, held) == shown, 'MISSION_CHANGED')
        value = dict(shown, ts=int(time.time()))
        value['digest'] = d.digest(value)
        pending = directory / ('.end-%d.pending' % os.getpid())
        fd = os.open(str(pending), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(d.canonical(value) + b'\n')
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(str(pending), str(directory / 'end.json'))  # never replaces a record
            except FileExistsError:
                raise d.Rejected('MISSION_ENDED') from None
        finally:
            os.unlink(str(pending))
    return value


UNAVAILABLE_COMMAND = ('unavailable: this installation cannot be identified, so no command is printed. '
                       'Use kw from a uv tool install')
GUIDED_LAUNCHER_RECOVERY = ('No worker ran and nothing was delivered. Restore the installed kw (see kw doctor), then '
                            'start a new guided run with a new --checkout path and a new Gate 1. A guided run cannot '
                            'reuse this checkout or its grant.')


def _isolated_import_works():
    """True if `python -I` can import this package: it is installed in the interpreter's own site-packages. A user
    site is invisible in isolated mode, wherever it is placed."""
    paths = sysconfig.get_paths()
    installed = {os.path.realpath(paths[key]) for key in ('purelib', 'platlib')}
    return os.path.dirname(os.path.dirname(os.path.realpath(__file__))) in installed


def _program():
    """How a printed next command starts: the identified kw launcher, else (unsupported layouts only) this
    interpreter running the package, else nothing. argv[0] and PATH are never consulted."""
    from .cli import _display_safe, _resolve_kuwaken_bin, _source_tree

    launcher = _resolve_kuwaken_bin()
    if launcher:
        return shlex.quote(launcher)
    python = sys.executable
    if not python or not os.path.isabs(python) or not _display_safe(python) or not python.isprintable():
        return None
    if _source_tree():  # a checkout is not installed, so the command names where to import it from
        return 'PYTHONPATH=%s %s -B -m kuwaken' % (
            shlex.quote(str(Path(__file__).resolve().parents[1])), shlex.quote(python))
    if os.environ.get('PYTHONHOME'):  # -I ignores it, so the printed command could import something else or nothing
        return None
    return shlex.quote(python) + ' -I -m kuwaken' if _isolated_import_works() else None


def command(action, repo, directory):
    program = _program()
    if program is None:
        return UNAVAILABLE_COMMAND
    return '%s mission %s --repo %s --mission %s' % (program, action, shlex.quote(str(repo)),
                                                     shlex.quote(str(directory)))


def grant_command(repo, directory, text, allowed, checks, attempts=None, base=None, approver=None, hours=None):
    """The complete Gate 1 command for the owner's terminal, from facts the caller supplied."""
    if _program() is None:
        return UNAVAILABLE_COMMAND
    parts = [command('grant', repo, directory), '--mission-text', shlex.quote(text)]
    for flag, values in (('--allow', allowed), ('--check', checks)):
        for value in values:
            parts += [flag, shlex.quote(value)]
    for flag, value in (('--attempts', attempts), ('--base', base), ('--approver', approver), ('--hours', hours)):
        if value is not None:
            parts += [flag, shlex.quote(value)]
    return ' '.join(parts)


def _untracked_recovery(repo, directory, facts):
    """(a read-only command listing exactly what admission refuses, the steps that follow). Nothing is run here."""
    git, quoted = 'git -C ' + shlex.quote(str(repo)), shlex.quote(str(repo))
    listing = git + ' -c core.excludesFile=/dev/null ls-files --others --exclude-standard'
    steps = [
        'Untracked files are outside the grant. Delivery does not read your global ignore file, so plain `git status` '
        'may not show them. Nothing was granted or excluded. Next lists them.',
        'To see which rule hides one: %s check-ignore -v --no-index -- PATH' % git,
        'Move each one out of the checkout to a place you choose, or, only for a file you created on purpose such as '
        'native provider configuration, add its exact path to %s/.git/info/exclude (this repository only, never a whole '
        'provider directory). KUWAKEN may not detect later changes to an excluded file; this is not a security '
        'boundary.' % repo]
    if _program() is None:
        return listing, steps + ['No usable kw installation was identified, so no command is printed. See `kw doctor`, '
                                 'then run Gate 1 again.']
    if not d.present(directory / 'baseline.json'):
        return listing, steps + ['Then run Gate 1 again:', 'Run: ' + grant_command(repo, directory, *facts)]
    # A prepared mission's baseline predates the change above. Capture another in a new folder and grant in that one.
    try:
        tracked = _git(repo, 'status', '--porcelain', '--untracked-files=no', '-z')
        others = [path for path in _git(repo, '-c', 'core.excludesFile=' + os.devnull, 'ls-files', '--others',
                                        '--exclude-standard', '-z').split('\0') if path]
    except (d.Rejected, ValueError):
        tracked, others = 'unreadable', []
    if tracked:
        return listing, steps + [
            'Tracked files in this checkout are modified, so a new baseline cannot be captured here and no command is '
            'printed. Keep this checkout as it is, prepare a new one with `kw mission prepare`, and move your work '
            'into it yourself.']
    fresh = _unused_mission_directory(repo, directory)
    prepare_words = [_program(), 'mission prepare --checkout', quoted]
    with contextlib.suppress(d.Rejected):
        prepare_words += ['--branch', shlex.quote(_branch(repo)),
                          '--start-sha', _line(repo, 'rev-parse', '--verify', 'HEAD')]
    if facts[4] is not None:
        prepare_words += ['--base', shlex.quote(facts[4])]
    prepare_words += ['--mission', shlex.quote(str(fresh))]
    # Files inside the grant stay yours, but a baseline is only captured over a clean checkout: set them aside and back.
    kept = [path for path in others if _covered(path.rstrip('/'), facts[1]) or _covered(path, facts[1])]
    aside = fresh.with_name(fresh.name + '-aside')
    out, back = [], []
    if kept:
        out.append('Run: mkdir -m 700 -p %s && mkdir -m 700 %s' % (shlex.quote(str(aside.parent)),
                                                                   shlex.quote(str(aside))))
    for path in kept:
        here, there = repo / path.rstrip('/'), aside / path.rstrip('/')
        source, target = shlex.quote(str(here)), shlex.quote(str(there))
        out.append('Run: mkdir -p %s && test ! -e %s && test ! -L %s && mv %s %s' % (
            shlex.quote(str(there.parent)), target, target, source, target))
        back.append('Run: mkdir -p %s && test ! -e %s && test ! -L %s && mv %s %s' % (
            shlex.quote(str(here.parent)), source, source, target, source))
    return listing, steps + [
        'This mission\'s baseline was captured before that change, so capture a new one. After the files above are '
        'dealt with, run these commands in order from the clone this checkout was prepared from, which must still be '
        'at the same commit:' + (' Your untracked files inside the grant are moved to %s and back; nothing is '
                                 'overwritten or deleted.' % aside if kept else ''),
        *out,
        'Run: mkdir -m 700 -p ' + shlex.quote(str(fresh)),
        'Run: ' + ' '.join(prepare_words),
        *back,
        'Run: ' + grant_command(repo, fresh, *facts)]


def _unused_mission_directory(repo, directory):
    """A private-folder name that does not exist yet. An explicit folder may not sit beside the default ones."""
    parent = directory.parent
    with contextlib.suppress(d.Rejected):
        if parent == default_directory(repo, _branch(repo)).parent:
            parent = parent.parent / 'recovery'
    number = 2
    while d.present(parent / ('%s-%d' % (directory.name, number))):
        number += 1
    return parent / ('%s-%d' % (directory.name, number))


def _names(attempt):
    suffix = '' if attempt == 1 else '-%d' % attempt
    return 'plan%s.json' % suffix, 'delivery%s.jsonl' % suffix, 'delivery' + suffix


# ---- private files ----

def _write(path, data):
    """Atomic private single-file replacement with parent-directory fsync."""
    fd, name = tempfile.mkstemp(prefix='.mission-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, str(path))
        m._fsync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def _private(path, code, exact_mode=None):
    info = d.safe_path(path).lstat()
    d.require(info.st_uid == os.geteuid() and info.st_nlink == 1 and not info.st_mode & 0o077, code)
    if exact_mode is not None:
        d.require(stat.S_IMODE(info.st_mode) == exact_mode, code)
    return d.load(path)


def _strict_equal(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def _file_digest(path):
    return hashlib.sha256(d.read(path)).hexdigest()


def _external_file(directory, name):
    directory = d.safe_path(directory)
    path = directory / name
    d.require(d.present(path), 'RECONCILIATION_EVIDENCE_MISSING')
    d.require(not path.is_symlink(), 'RECONCILIATION_EVIDENCE_UNSAFE')
    d.safe_path(path)
    return path


def _copy_external(data, target):
    if d.present(target):
        d.require(not target.is_symlink() and d.read(target) == data, 'RECONCILIATION_CONFLICT')
        return
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            target.unlink()
        raise


def _reconciliation_json(data):
    # Validate the bytes we will hash and preserve, including duplicate-key rejection.
    return json.loads(data.decode('utf-8'), object_pairs_hook=d.object_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(d.Rejected('INVALID_JSON')))


def _reconciliation_plan(data):
    plan = _reconciliation_json(data)
    d.keys(plan, 'contract request snapshot authorized_state digest')
    d.require(plan['contract'] == d.CONTRACT
              and plan['digest'] == d.digest({k: v for k, v in plan.items() if k != 'digest'}),
              'RECONCILIATION_PLAN_INVALID')
    request = plan['request']
    d.validate_request(request)
    d.require(request['operations'] == ['commit', 'push', 'pull_request']
              and not request['authorization_ref'].startswith('mission-grant:'), 'HOSTED_AUTHORIZATION_MISSING')
    return plan


def _reconciliation_sidecar(data, plan, candidate):
    """Read either exact sidecar layout without changing its original bytes."""
    sidecar = _reconciliation_json(data)
    d.require(isinstance(sidecar, dict), 'INVALID_CONTRACT')
    fields = 'base destination expected_old plan_digest pull_request ref repository sha source'
    receipt_fields = 'acceptance branch ci commit_sha contract plan_digest pull_request remote_sha status'
    if set(sidecar) == {'binding', 'steps', 'pr_number', 'receipt'}:
        binding, steps, receipt = (sidecar[k] for k in ('binding', 'steps', 'receipt'))
        d.keys(binding, fields)
        d.keys(receipt, receipt_fields + ' remote_journal')
        path = receipt['remote_journal']
        d.require(d.text(path) and Path(path).is_absolute() and '..' not in Path(path).parts
                  and path.endswith('.remote.json'), 'RECONCILIATION_DELIVERY_MISMATCH')
    else:
        d.keys(sidecar, 'binding pr_number')
        binding = sidecar['binding']
        d.keys(binding, fields + ' pr_number receipt steps')
        d.require(binding['pr_number'] == sidecar['pr_number']
                  and type(binding['pr_number']) is int, 'RECONCILIATION_DELIVERY_MISMATCH')
        steps, receipt = binding['steps'], binding['receipt']
        d.keys(receipt, receipt_fields)
    number, request, digest = sidecar['pr_number'], plan['request'], plan['digest']
    remote, ci = request['remote'], receipt['ci']
    expected = dict(base=request['base_sha'], destination=remote['destination'], expected_old=remote['expected_sha'],
                    plan_digest=digest, pull_request=request['pull_request'], ref=remote['expected_ref'],
                    repository=request['repository'], sha=candidate)
    d.require(type(number) is int and number > 0
              and remote['expected_ref'] == 'refs/heads/' + request['expected_branch']
              and request['pull_request']['draft'] is True
              and all(binding[key] == value for key, value in expected.items())
              and d.text(binding['source']) and Path(binding['source']).is_absolute()
              and '..' not in Path(binding['source']).parts
              and steps == {digest + ':push': 'complete', digest + ':pull_request': 'complete'}
              and receipt['contract'] == d.CONTRACT and receipt['acceptance'] == 'PENDING'
              and receipt['branch'] == request['expected_branch']
              and receipt['commit_sha'] == receipt['remote_sha'] == candidate
              and receipt['plan_digest'] == digest
              and receipt['pull_request'] == request['repository'] + '/pull/' + str(number)
              and ci in ('CI_PASS', 'CI_PENDING', 'CI_FAILED', 'CI_UNKNOWN', 'NOT_REQUESTED')
              and (receipt['status'] == ci
                   or (receipt['status'] == 'DELIVERED' and ci in ('CI_PASS', 'NOT_REQUESTED'))),
              'RECONCILIATION_DELIVERY_MISMATCH')
    return number, ci


def _validate_reconciliation_inputs(repo, grant, sources, candidate):
    data = {name: d.read(path) for name, path in sources.items()}
    plan = _reconciliation_plan(data['plan'])
    request = plan['request']
    proof = _reconciliation_json(data['candidate_proof'])
    d.keys(proof, 'candidate_sha parent_sha tree plan_sha256 evidence_manifest_verified local_mutations hosted_mutations')
    d.require(proof['candidate_sha'] == candidate and proof['parent_sha'] == request['base_sha']
              and proof['plan_sha256'] == plan['digest'] and proof['evidence_manifest_verified'] is True
              and proof['local_mutations'] == 'NONE' and proof['hosted_mutations'] == 'NONE',
              'RECONCILIATION_CANDIDATE_MISMATCH')
    number, ci = _reconciliation_sidecar(data['remote_sidecar'], plan, candidate)
    d.require(_line(repo, 'rev-parse', '--verify', 'HEAD') == candidate
              and _branch(repo) == request['expected_branch']
              and _line(repo, 'rev-list', '--parents', '-n1', candidate).split() == [candidate, request['base_sha']]
              and _line(repo, 'rev-parse', '--verify', candidate + '^{tree}') == proof['tree']
              and not _changed(repo), 'RECONCILIATION_LOCAL_IDENTITY_MISMATCH')
    d.require(grant['repository'] == request['repository'] and grant['base_sha'] == request['base_sha']
              and grant['branch'] == request['expected_branch'] and grant['pr_base'] == request['pull_request']['base']
              and grant['operations'] == ['stage', 'commit'] and grant['required_checks'] == request['required_ci']
              and all(any(path == allowed or (allowed.endswith('/') and path.startswith(allowed))
                          for allowed in grant['allowed_paths'])
                      for path in request['authorized_files']),
              'LOCAL_GRANT_MISMATCH')
    auth_text = data['hosted_authorization'].decode('utf-8', 'strict')
    for marker in (candidate, request['base_sha'], request['expected_branch'], plan['digest'],
                   'Supervised authorization boundary'):
        d.require(marker in auth_text, 'HOSTED_AUTHORIZATION_MISMATCH')
    with Journal(sources['delivery_journal'], request['repository'], plan['snapshot']['root'], create=False) as journal:
        d.require(os.pread(journal.fd, d.LIMIT + 1, 0) == data['delivery_journal'],
                  'RECONCILIATION_SOURCE_CHANGED')
    return dict(
        contract=RECONCILIATION_CONTRACT,
        candidate_sha=candidate,
        plan_digest=plan['digest'],
        repository=request['repository'],
        base_sha=request['base_sha'],
        branch=request['expected_branch'],
        pr_number=number,
        hosted_authorization_ref=request['authorization_ref'],
        imported_at=int(time.time()),
        sources={name: {'path': str(path), 'sha256': hashlib.sha256(data[name]).hexdigest()}
                 for name, path in sources.items()},
        imported_files=RECONCILIATION_IMPORTS,
    ), data, ci


def _validate_imported_reconciliation(directory):
    record = _private(directory / RECONCILIATION_FILE, 'RECONCILIATION_RECORD_UNSAFE')
    d.keys(record, 'contract candidate_sha plan_digest repository base_sha branch pr_number hosted_authorization_ref '
             'imported_at sources imported_files')
    d.require(record['contract'] == RECONCILIATION_CONTRACT and type(record['imported_at']) is int
              and record['imported_files'] == RECONCILIATION_IMPORTS, 'RECONCILIATION_RECORD_INVALID')
    d.keys(record['sources'], ' '.join(RECONCILIATION_SOURCES))
    for source in record['sources'].values():
        d.keys(source, 'path sha256')
        d.require(_file_digest(Path(source['path'])) == source['sha256'], 'RECONCILIATION_SOURCE_CHANGED')
    data = {}
    for key, name in RECONCILIATION_IMPORTS.items():
        path = directory / name
        d.require(d.present(path), 'RECONCILIATION_IMPORT_MISSING')
        data[key] = d.read(path)
        d.require(hashlib.sha256(data[key]).hexdigest() == record['sources'][key]['sha256'],
                  'RECONCILIATION_IMPORT_CHANGED')
    plan = _reconciliation_plan(data['plan'])
    request = plan['request']
    number, _ = _reconciliation_sidecar(data['remote_sidecar'], plan, record['candidate_sha'])
    d.require(record['plan_digest'] == plan['digest'] and record['pr_number'] == number
              and record['repository'] == request['repository'] and record['base_sha'] == request['base_sha']
              and record['branch'] == request['expected_branch']
              and record['hosted_authorization_ref'] == request['authorization_ref'],
              'RECONCILIATION_DELIVERY_MISMATCH')
    return record


def reconcile_external(repo, directory, delivery, authorization, candidate):
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    delivery, authorization = d.safe_path(delivery), Path(os.path.abspath(os.path.expanduser(str(authorization))))
    d.require(d.oid(candidate), 'RECONCILIATION_CANDIDATE_INVALID')
    d.require(d.present(authorization) and not authorization.is_symlink(), 'RECONCILIATION_EVIDENCE_MISSING')
    authorization = d.safe_path(authorization)
    d.require(repo != delivery and repo not in delivery.parents and repo not in authorization.parents,
              'RECONCILIATION_SOURCE_INSIDE_REPOSITORY')
    sources = {key: _external_file(delivery, name) for key, name in RECONCILIATION_SOURCES.items()
               if name is not None}
    sources['hosted_authorization'] = authorization
    record_path = directory / RECONCILIATION_FILE
    with m.Mission(repo, directory) as held:
        if d.present(record_path):
            record = _validate_imported_reconciliation(directory)
            d.require(record['candidate_sha'] == candidate
                      and all(record['sources'][key]['path'] == str(path) for key, path in sources.items()),
                      'RECONCILIATION_CONFLICT')
            return dict(phase='RECONCILED', candidate_sha=candidate, imported=False, idempotent=True,
                        provenance=str(record_path))
        record, data, ci = _validate_reconciliation_inputs(repo, held.grant, sources, candidate)
        sealed, observed = held._events('sealed'), held._events('observed')
        journal_path = directory / RECONCILIATION_IMPORTS['delivery_journal']
        d.require(held.attempt == 1 and not held._events('consume'), 'RECONCILIATION_MISSION_CONFLICT')
        if sealed:
            d.require(sealed[0]['plan_digest'] == record['plan_digest']
                      and sealed[0]['head_sha'] == record['base_sha']
                      and sealed[0]['delivery_journal'] == str(journal_path),
                      'RECONCILIATION_MISSION_CONFLICT')
        if observed:
            d.require(observed[-1]['candidate'] == candidate and observed[-1]['pr_number'] == record['pr_number']
                      and observed[-1]['ci'] == ci, 'RECONCILIATION_MISSION_CONFLICT')
        for key, name in RECONCILIATION_IMPORTS.items():
            _copy_external(data[key], directory / name)
        if not sealed:
            held._append('sealed', plan_digest=record['plan_digest'], head_sha=record['base_sha'],
                         delivery_journal=str(journal_path))
        if not observed:
            held.observe(candidate, record['pr_number'], ci)
        _write(record_path, d.canonical(record) + b'\n')
    return dict(phase='RECONCILED', candidate_sha=candidate, imported=True, idempotent=False,
                provenance=str(record_path))


def _evidence(directory, name, value):
    """Preserve one observation and refresh the digest manifest. Nothing here is read back as authority."""
    folder = directory / 'evidence'
    folder.mkdir(mode=0o700, exist_ok=True)
    d.safe_path(folder)
    _write(folder / (name + '.json'), d.canonical(value) + b'\n')
    rows = []
    for path in sorted(list(folder.glob('*.json')) + [p for p in directory.iterdir() if p.is_file()
                                                    and p.name != 'MANIFEST.sha256' and not p.name.startswith('.')]):
        rows.append('%s  %s\n' % (hashlib.sha256(d.read(path)).hexdigest(), path.relative_to(directory).as_posix()))
    _write(directory / 'MANIFEST.sha256', ''.join(rows).encode('utf-8'))


def _init_default_directory(repo, directory):
    """Initialize the default mission directory privately, rejecting symlinks or in-repo paths."""
    d.require(repo not in directory.parents and directory != repo, 'JOURNAL_INSIDE_REPOSITORY')
    current = Path(directory.anchor)
    for part in directory.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            current.mkdir(mode=0o700)
        else:
            d.require(not stat.S_ISLNK(info.st_mode), 'UNSAFE_PATH')


# ---- trunk security names ----
# A base push can report different check names than the pull request. The owner may name them; nothing is inferred.

def _trunk_names(value):
    d.require(isinstance(value, list) and value and all(d.text(name) for name in value)
              and value == sorted(set(value)), 'TRUNK_SECURITY_INVALID')
    return value


# ---- Gate 1 ----

def _preflight(repo, allowed):
    """Refuse before Gate 1 what delivery is already known to refuse later, after the grant or after the commit.

    The environment is read as `resume` will see it, and untracked files as the delivery executor sees them: without
    the user's global ignore file. Nothing is excluded or changed here."""
    d.require(not any(k.startswith('GIT_') and k not in DROPPED_ENVIRONMENT for k in os.environ),
              'UNSAFE_GIT_ENVIRONMENT')
    untracked = _git(repo, '-c', 'core.excludesFile=' + os.devnull, 'ls-files', '--others', '--exclude-standard', '-z')
    d.require(all(any(path == entry or entry.endswith('/') and path.startswith(entry) for entry in allowed)
                  for path in untracked.split('\0') if path), 'UNTRACKED_OUTSIDE_SCOPE')


def _envelope(repo, text, allowed, checks, base, hours, clock, attempts, guided_checks):
    """The Gate 1 envelope, from repository facts, for any backend: (repo, envelope, author name, author email)."""
    repo = d.safe_path(repo)
    d.require(type(attempts) is int and 1 <= attempts <= m.MAX_CANDIDATES, 'GRANT_ATTEMPT_LIMIT_UNSUPPORTED')
    branch = _branch(repo)
    if base is None:
        head = _line(repo, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', ok=(0, 1))
        d.require(head.startswith('origin/'), 'BASE_BRANCH_UNKNOWN')
        base = head[len('origin/'):]
    url = _line(repo, 'config', '--get', 'remote.origin.url', ok=(0, 1))
    repository = url[:-4] if url.endswith('.git') else url
    d.require(re.fullmatch(r'https://github\.com/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*', repository),
              'NATIVE_DESTINATION_UNSUPPORTED')
    name = _line(repo, 'config', '--get', 'user.name', global_config=True, ok=(0, 1))
    email = _line(repo, 'config', '--get', 'user.email', global_config=True, ok=(0, 1))
    d.require(d.text(name) and d.text(email), 'AUTHOR_IDENTITY_UNKNOWN')
    d.require(checks, 'REQUIRED_CHECKS_MISSING')
    _preflight(repo, allowed)
    if guided_checks is not None:
        d.require(d.text(text) and GUIDED_BINDING not in text, 'USAGE')
        text += GUIDED_BINDING + d.digest(guided_checks) + ' ' + json.dumps(guided_checks, sort_keys=True)
    envelope = dict(contract=m.GRANT_CONTRACT, gate='gate1', tier='supervised', mission=text, repository=repository,
                    base_sha=_line(repo, 'rev-parse', '--verify', 'HEAD'), branch=branch, pr_base=base,
                    allowed_paths=sorted(set(allowed)), operations=list(m.OPERATIONS),
                    required_checks=sorted(set(checks)), expires_at=int(clock()) + hours * 3600,
                    attempt_limit=attempts,
                    minimum_assurance=m.ASSURANCE)
    return repo, envelope, name, email


def _context_file(directory, captured, name, email, guided_checks):
    context = dict(contract=CONTEXT_CONTRACT, grant_sha256=captured['digest'], author_name=name, author_email=email)
    if guided_checks is not None:
        context.update(guided_checks)
    _write(directory / 'context.json', d.canonical(context) + b'\n')


def grant(repo, directory, text, allowed, checks, base=None, approver=None, hours=72, clock=time.time, attempts=1,
          guided_checks=None):
    """Derive the envelope from repository facts and capture it through the existing terminal backend."""
    repo, envelope, name, email = _envelope(repo, text, allowed, checks, base, hours, clock, attempts, guided_checks)
    branch = envelope['branch']
    with slot_lock(repo):
        if directory is None:
            directory = next_directory(repo, branch)
        else:
            directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
        require_startable(repo, branch, directory)
        if directory.parent == default_directory(repo, branch).parent:
            _init_default_directory(repo, directory)
        captured = m.capture(repo, envelope, directory, approver or name, clock=clock)
        _context_file(directory, captured, name, email, guided_checks)
    return captured, directory


FIXTURE = 'KUWAKEN_NATIVE_TEST_FIXTURE'


def _fixture_only(repo, directory):
    """The native backend is for isolated test fixtures. Called with the paths exactly as the writer will use them
    (normalized, `~` already expanded): the marker must be an absolute, non-root directory and, with symlinks resolved,
    both paths must lie inside it."""
    root = os.environ.get(FIXTURE, '')
    real = os.path.realpath(root)
    d.require(os.path.isabs(root) and real != os.sep and all(
        os.path.commonpath([real, os.path.realpath(str(p))]) == real for p in (repo, directory)), 'NATIVE_FIXTURE_ONLY')


def grant_native(repo, directory, text, allowed, checks, base=None, hours=72, attempts=1, proposed=None,
                 clock=time.time):
    """Gate 1 for the native adapter. Without a proposal it only derives one; with the proposal a human was shown,
    it records the grant if, and only if, the same facts derive exactly that proposal now."""
    repo, directory = d.safe_path(repo), Path(os.path.abspath(os.path.expanduser(str(directory))))
    _fixture_only(repo, directory)
    if proposed is not None:
        m.require_fresh(proposed, clock)
    moment = int(clock()) if proposed is None else proposed['captured_at']
    repo, envelope, name, email = _envelope(repo, text, allowed, checks, base, hours, lambda: moment, attempts, None)
    repo, captured, grant_path, journal_path = m.derive_grant(repo, envelope, directory, name, lambda: moment,
                                                              m.NATIVE)
    if proposed is None:
        return captured
    d.require(d.canonical(captured) == d.canonical(proposed), 'NATIVE_PROPOSAL_STALE')  # bytes: 1 is not true
    m.require_fresh(proposed, clock)  # the derivation above may have taken time
    m.record_grant(repo, captured, grant_path, journal_path)
    _context_file(directory, captured, name, email, None)
    return captured


# ---- delivery under Gate 1 ----

def _context(directory, gate1):
    d.require(d.present(directory / 'context.json'), 'MISSION_CONTEXT_MISSING')
    value = _private(directory / 'context.json', 'MISSION_CONTEXT_UNSAFE')
    keys = 'contract grant_sha256 author_name author_email'
    if GUIDED_BINDING in gate1['mission']:
        bound = ['security_checks', 'verification']
        if 'trunk_security_checks' in value:
            bound.append('trunk_security_checks')
        keys += ' ' + ' '.join(bound)
        checks = {key: value.get(key) for key in bound}
        d.require(all(isinstance(items, list) and all(d.text(item) for item in items) for items in checks.values())
                  and checks['verification']
                  and gate1['mission'].split(GUIDED_BINDING, 1)[1]
                  == d.digest(checks) + ' ' + json.dumps(checks, sort_keys=True), 'MISSION_CONTEXT_MISMATCH')
    d.keys(value, keys)
    d.require(value['contract'] == CONTEXT_CONTRACT and value['grant_sha256'] == gate1['digest'],
              'MISSION_CONTEXT_MISMATCH')
    return value


def _derive_plan(repo, gate1, message, body, previous=None, parent=None):
    """The initial plan, or a correction that builds on the delivered parent with the same branch and pull request."""
    branch, base = gate1['branch'], parent or gate1['base_sha']
    d.require(_line(repo, 'rev-parse', '--verify', 'HEAD') == base, 'PLAN_SEALED_AFTER_MUTATION')
    files = _changed(repo)
    d.require(files, 'NO_CHANGES_TO_DELIVER')
    for path in files:
        d.require(any(path == a or (a.endswith('/') and path.startswith(a)) for a in gate1['allowed_paths']),
                  'GRANT_PATH_OUTSIDE')
    url = _line(repo, 'config', '--get', 'remote.origin.url')
    request = dict(
        repository=gate1['repository'], expected_branch=branch, base_sha=base, head_sha=base, authorized_files=files,
        operations=['commit', 'push', 'pull_request'], commit=dict(message=message, signing='forbidden'),
        remote=dict(name='origin', destination=url, expected_ref='refs/heads/' + branch, expected_sha=parent),
        pull_request=previous['pull_request'] if previous else
        dict(title=message, body=body, base=gate1['pr_base'], draft=True),
        required_ci=gate1['required_checks'], authorization_ref='mission-grant:' + gate1['digest'][:32],
        executor='kuwaken-mission-resume', retry=dict(max_attempts=1, backoff_seconds=0))
    plan, evidence = d.plan(repo, request)
    d.require(evidence['status'] in ('READY', 'PARTIAL'), 'PLAN_NOT_READY')
    return plan


def _correct(repo, directory, held, message, body):
    """Start the one correction: fresh remote facts first, then a new journal and plan for a new identity."""
    refuse_replacements(repo / '.git', lambda *args: _git(repo, *args))  # before the attempt advances
    candidate, number = (held.correctable()[k] for k in ('candidate', 'pr_number'))
    previous = d.load(directory / _names(held.attempt)[0])['request']
    d.require(type(number) is int, 'CORRECTION_REMOTE_STATE')
    remote = native.NativeRemote(repo, previous, str(directory))
    remote.preflight()
    state = remote.pr_state(number)
    d.require(state['state'] == 'OPEN' and state['draft'] is True and state['head'] == candidate
              and remote.ref(remote.destination, remote.ref_name) == candidate, 'CORRECTION_REMOTE_STATE')
    d.require(_base_tip(remote, previous) == held.grant['base_sha'], 'REMOTE_BASE_MOVED')
    plan = _derive_plan(repo, held.grant, message, body, previous, candidate)
    held.start_correction()
    _write(directory / _names(held.attempt + 1)[0], d.canonical(plan) + b'\n')


def _deliver(repo, directory, message, body):
    with m.Mission(repo, directory) as held:
        gate1 = held.grant
        context = _context(directory, gate1)
        d.require(_branch(repo) == gate1['branch'], 'GRANT_BRANCH_MISMATCH')
        attempt, sealed = held.attempt, held._events('sealed')
        observed = held._events('observed')
        path = directory / _names(attempt)[0]
        if message is not None and not sealed:
            try:  # before verification, the plan or the delivery journal exist
                refuse_replacements(repo / '.git', lambda *args: _git(repo, *args))
            except d.Rejected as error:
                held.stop(str(error))
                raise
        if 'security_checks' in context and message is not None and not sealed:
            _verify_guided(repo, directory, gate1, context)
        if sealed:
            d.require(d.present(path), 'SEALED_PLAN_MISSING')
            if (message is not None and observed and _changed(repo)
                    and _line(repo, 'rev-parse', '--verify', 'HEAD') == observed[-1]['candidate']):
                _correct(repo, directory, held, message, body)
                attempt += 1
        elif message is not None:
            previous = None if attempt == 1 else d.load(directory / _names(attempt - 1)[0])['request']
            plan = _derive_plan(repo, gate1, message, body, previous, None if attempt == 1 else held.base)
            _write(path, d.canonical(plan) + b'\n')
        elif not d.present(path):
            return dict(phase='NEEDS_CANDIDATE', reasons=['CANDIDATE_DESCRIPTION_REQUIRED'],
                        next=command('resume', repo, directory) + " --message 'ONE LINE'")
    plan_name, journal_name, evidence_name = _names(attempt)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        native._execute(['--repo', str(repo), '--input', str(directory / plan_name),
                         '--journal', str(directory / journal_name),
                         '--author-name', context['author_name'], '--author-email', context['author_email'],
                         '--mission', str(directory)])
    receipt = json.loads(out.getvalue())
    _evidence(directory, evidence_name, receipt)
    phase, action = {'CI_PASS': ('AWAITING_GATE_2', 'accept'), 'CI_PENDING': ('AWAITING_CI', 'resume'),
                     'CI_FAILED': ('CI_FAILED', None)}.get(receipt['ci'], ('CI_UNKNOWN', 'resume'))
    result = dict(phase=phase, candidate_sha=receipt['commit_sha'], pull_request=receipt['pull_request'],
                  ci=receipt['ci'], reasons=[])
    if 'security_checks' in context:
        result['scope_verified'] = True
    if phase == 'AWAITING_GATE_2' and context.get('security_checks'):
        request = d.load(directory / plan_name)['request']
        remote = native.NativeRemote(repo, request, str(directory))
        integrations = remote.branch_check_policy(request['pull_request']['base'])
        checks = remote.commit_checks(receipt['commit_sha'], context['security_checks'],
                                      unique=True, required_integrations=integrations)
        _evidence(directory, 'candidate-security', dict(candidate_sha=receipt['commit_sha'], checks=checks))
        result['security_checks'] = checks
        if any(value == 'fail' for value in checks.values()):
            result.update(phase='CI_FAILED', reasons=['SECURITY_CHECKS_FAILED'])
            action = None
        elif any(value != 'pass' for value in checks.values()):
            result.update(phase='AWAITING_SECURITY_CHECKS', reasons=['SECURITY_CHECKS_PENDING'])
            action = 'resume'
    if action:
        result['next'] = command(action, repo, directory)
    return result


# ---- Gate 2 and closure ----

def _plan(directory, gate1_digest, repo):
    """The sealed plan, re-checked against the Gate 1 journal."""
    with m.Mission(repo, directory) as held:
        gate1, sealed, name = held.grant, held._events('sealed'), _names(held.attempt)[0]
    d.require(gate1['digest'] == gate1_digest or gate1_digest is None, 'ACCEPTANCE_GRANT_MISMATCH')
    d.require(sealed and d.present(directory / name), 'NOT_DELIVERED')
    plan = d.load(directory / name)
    d.require(plan['digest'] == sealed[0]['plan_digest']
              and plan['digest'] == d.digest({k: v for k, v in plan.items() if k != 'digest'}), 'DIGEST_MISMATCH')
    return gate1, plan


def _sidecar(repo, directory):
    """The delivery record of the latest attempt; an earlier candidate's record is stale."""
    with m.Mission(repo, directory) as held:
        path = directory / (_names(held.attempt)[1] + '.remote.json')
    d.require(d.present(path), 'NOT_DELIVERED')
    return _private(path, 'REMOTE_JOURNAL_UNSAFE')


def _base_tip(remote, request):
    return remote.ref(remote.destination, 'refs/heads/' + request['pull_request']['base'])


def _validate_branch_policy(policy):
    d.require(isinstance(policy, dict), 'GRANT_INVALID')
    for context, integration_id in policy.items():
        d.require(d.text(context) and (integration_id is None
                  or (type(integration_id) is int and integration_id > 0)), 'GRANT_INVALID')
    return policy


def _merge_branch_policies(*policies):
    merged = {}
    for policy in policies:
        if not policy:
            continue
        for context, integration_id in policy.items():
            native._merge_integration(merged, context, integration_id)
    return merged


def _acceptable(remote, request, accepted, draft, security=()):
    """Fresh remote facts that must hold for the exact candidate before it can be accepted or merged."""
    candidate = accepted['candidate_sha']
    state = remote.pr_state(accepted['pr_number'])
    d.require(state['state'] == 'OPEN', 'PR_NOT_OPEN')
    d.require(state['head'] == candidate and remote.ref(remote.destination, remote.ref_name) == candidate,
              'REMOTE_HEAD_CHANGED')
    d.require(state['draft'] is draft, 'PR_DRAFT_STATE_UNEXPECTED')
    d.require(_base_tip(remote, request) == accepted['base_sha'], 'REMOTE_BASE_MOVED')
    live_policy = remote.branch_check_policy(request['pull_request']['base'])
    integrations = _merge_branch_policies(accepted.get('branch_check_policy'), live_policy)
    ci = remote.ci(accepted['pr_number'], sha=candidate, policy=integrations)
    d.require(remote.pr_state(accepted['pr_number'])['head'] == candidate, 'REMOTE_HEAD_CHANGED')  # ci read that head
    required_names = sorted(set(request['required_ci']) | set(integrations.keys()))
    named = remote.commit_checks(candidate, required_names, unique=True, required_integrations=integrations).values()
    d.require('fail' not in named, 'REQUIRED_CHECKS_FAILED')
    d.require(set(named) <= {'pass'}, 'REQUIRED_CHECKS_PENDING')
    d.require(ci == 'CI_PASS', {'CI_PENDING': 'REQUIRED_CHECKS_PENDING',
                                'CI_FAILED': 'REQUIRED_CHECKS_FAILED'}.get(ci, 'REQUIRED_CHECKS_UNKNOWN'))
    if security:
        checks = remote.commit_checks(candidate, security, unique=True, required_integrations=integrations)
        d.require(not any(value == 'fail' for value in checks.values()), 'SECURITY_CHECKS_FAILED')
        d.require(all(checks.get(name) == 'pass' for name in security), 'SECURITY_CHECKS_PENDING')
    return integrations


@contextlib.contextmanager
def _mission_lock(directory):
    """One acceptance publication or closure admission at a time for a mission directory. No file is added.

    A cooperating-process lock (flock on the directory): it orders honest writers on a local filesystem that
    supports it. It does not stop a hostile process of the same user."""
    fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise d.Rejected('ACCEPTANCE_LOCKED') from None
        yield fd
    finally:
        os.close(fd)


def accept(repo, directory, retire=False, approver=None, hours=24, clock=time.time, security_checks=(),
           trunk_security_checks=()):
    """Capture Gate 2 for the exact delivered candidate, from observations made now."""
    return _accept(repo, directory, retire, approver, hours, clock, security_checks, trunk_security_checks, False, None)


def accept_native(repo, directory, retire=False, hours=24, proposed=None, clock=time.time, security_checks=(),
                  trunk_security_checks=()):
    """Gate 2 for the native adapter: without a proposal it only derives one, with one it records it if exact."""
    return _accept(repo, directory, retire, None, hours, clock, security_checks, trunk_security_checks, True, proposed)


def _accept(repo, directory, retire, approver, hours, clock, security_checks, trunk_security_checks, adapter, proposed):
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    acceptance, journal = directory / 'acceptance.json', directory / 'closure.jsonl'
    d.require(not d.present(directory / 'end.json'), 'MISSION_ENDED')
    d.require(not d.present(acceptance), 'GRANT_EXISTS')
    real = clock
    if adapter:
        _fixture_only(repo, directory)
        if proposed is not None:
            m.require_fresh(proposed, clock)
        moment = int(clock()) if proposed is None else proposed['captured_at']
        clock = lambda: moment  # noqa: E731  (what a human was shown is derived again at the moment it was shown)
    else:
        m.require_terminal()
    gate1, plan = _plan(directory, None, repo)
    backend = m.NATIVE if adapter else m.BACKEND
    d.require(gate1['backend'] == backend, 'ASSURANCE_LABEL_UNPROVEN')  # one backend at both gates, never mixed
    imported = gate1['operations'] == ['stage', 'commit'] or d.present(directory / RECONCILIATION_FILE)
    if imported:
        reconciled = _validate_imported_reconciliation(directory)
        d.require(security_checks and all(d.text(name) for name in security_checks), 'IMPORTED_SECURITY_REQUIRED')
        security = sorted(set(security_checks))
        trunk = sorted(set(trunk_security_checks))
        if trunk:
            _trunk_names(trunk)
        context = {'author_name': gate1['approver']}
        declared = {'binding': {'sha': reconciled['candidate_sha'], 'plan_digest': reconciled['plan_digest']},
                    'pr_number': reconciled['pr_number']}
    else:
        d.require(not security_checks and not trunk_security_checks, 'USAGE')  # bound at Gate 1, never here
        context = _context(directory, gate1)
        security = context.get('security_checks', ())
        trunk = context.get('trunk_security_checks')
        declared = _sidecar(repo, directory)
    request = plan['request']
    candidate = _line(repo, 'rev-parse', '--verify', 'HEAD')
    d.require(declared['binding']['sha'] == candidate and declared['binding']['plan_digest'] == plan['digest']
              and type(declared['pr_number']) is int, 'COMMIT_IDENTITY_MISMATCH')
    d.require(not _changed(repo), 'WORKTREE_CHANGED')
    now = int(clock())
    d.require(type(hours) is int and 0 < hours * 3600 <= m.MAX_LIFETIME, 'GRANT_EXPIRY_INVALID')
    value = dict(
        contract=ACCEPTANCE_CONTRACT, gate='gate2', gate1_sha256=gate1['digest'], repository=gate1['repository'],
        base_sha=gate1['base_sha'], pr_base=gate1['pr_base'], branch=gate1['branch'], candidate_sha=candidate,
        tree=_line(repo, 'rev-parse', '--verify', candidate + '^{tree}'), pr_number=declared['pr_number'],
        required_checks=gate1['required_checks'], operations=CLOSURE_OPERATIONS + (['retire'] if retire else []),
        retire=dict(ref='refs/heads/' + gate1['branch'], expected_sha=candidate,
                    no_incident_or_hold_declared=True) if retire else None,
        expires_at=now + hours * 3600, backend=backend, assurance=m.ASSURANCE,
        approver=approver or context['author_name'], captured_at=now, mission_directory=str(directory))
    d.require(d.text(value['approver']), 'GRANT_INVALID')
    if imported:
        value.update(reconciliation_digest=d.digest(reconciled), security_checks=security)
    if trunk:
        value['trunk_security_checks'] = _trunk_names(trunk)
    remote = native.NativeRemote(repo, request, str(directory))
    remote.preflight()
    value['branch_check_policy'] = _acceptable(remote, request, value, True, security)
    value['digest'] = d.digest(value)
    if adapter:
        if proposed is None:
            return value
        d.require(d.canonical(value) == d.canonical(proposed), 'NATIVE_PROPOSAL_STALE')  # bytes: 7.0 is not 7
    else:
        if security:
            print('Review applicable security alerts for this candidate before confirming.', file=sys.stderr)
        print(json.dumps(value, sort_keys=True, indent=2), file=sys.stderr)
        print('Assurance is POLICY_ONLY. This accepts exactly candidate %s and authorizes its guarded merge and closure.'
              % candidate, file=sys.stderr)
        if retire:
            print('It also authorizes conditional retirement of %s, and declares that no incident or hold names it.'
                  % gate1['branch'], file=sys.stderr)
        m.confirm('Type YES to accept: ')
    # The human approval above stays outside the lock; what follows is checked again and published under it.
    with _mission_lock(directory):
        d.require(not d.present(directory / 'end.json'), 'MISSION_ENDED')
        d.require(not d.present(acceptance), 'GRANT_EXISTS')  # a record that appeared meanwhile owns the journal
        # A correction started while the question was open makes what was shown stale.
        d.require(_plan(directory, gate1['digest'], repo)[1]['digest'] == plan['digest'], 'ACCEPTANCE_STALE')
        if imported:
            d.require(d.digest(_validate_imported_reconciliation(directory)) == value['reconciliation_digest'],
                      'ACCEPTANCE_STALE')
        interrupted = d.present(journal)
        if interrupted:
            # An earlier capture was interrupted before its record existed. Keep it, only if nothing was attempted.
            with ClosureJournal(journal, gate1['repository'], repo, create=False) as stale:
                d.require(all(e['event'] == 'accept' for e in stale.entries[1:]), 'GRANT_EXISTS')
        if adapter:
            m.require_fresh(proposed, real)  # the last check before anything is renamed, created or written
        if interrupted:
            os.replace(str(journal), str(directory / ('closure.interrupted-%d.jsonl' % now)))
        with ClosureJournal(journal, gate1['repository'], repo) as local:
            local.append('accept', grant_sha256=value['digest'], candidate=candidate)
            fd = os.open(str(acceptance), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(d.canonical(value) + b'\n')
                stream.flush()
                os.fsync(stream.fileno())
    return value


def _acceptance(directory):
    d.require(d.present(directory / 'acceptance.json') and d.present(directory / 'closure.jsonl'),
              'ACCEPTANCE_INCOMPLETE')
    value = _private(directory / 'acceptance.json', 'GRANT_UNSAFE')
    d.require(isinstance(value, dict) and value.get('contract') == ACCEPTANCE_CONTRACT and value.get('gate') == 'gate2',
              'GRANT_GATE_MISMATCH')
    extra = ' reconciliation_digest security_checks' if 'reconciliation_digest' in value or 'security_checks' in value else ''
    named = ' trunk_security_checks' if 'trunk_security_checks' in value else ''
    policy = ' branch_check_policy' if 'branch_check_policy' in value else ''
    d.keys(value, ACCEPTANCE_KEYS + extra + named + policy)
    if policy:
        _validate_branch_policy(value['branch_check_policy'])
    if named:
        _trunk_names(value['trunk_security_checks'])
    if extra:
        security = value['security_checks']
        d.require(isinstance(security, list) and security and all(d.text(name) for name in security)
                  and security == sorted(set(security))
                  and isinstance(value['reconciliation_digest'], str)
                  and re.fullmatch(r'[0-9a-f]{64}', value['reconciliation_digest']), 'IMPORTED_SECURITY_REQUIRED')
    d.require(value['digest'] == d.digest({k: v for k, v in value.items() if k != 'digest'}), 'GRANT_ALTERED')
    m.require_backend(value, 'ASSURANCE_LABEL_UNPROVEN')
    d.require(value['mission_directory'] == str(directory), 'GRANT_RELOCATED')
    return value


def _durable(directory):
    volatile = {os.path.realpath(p) for p in (tempfile.gettempdir(), '/tmp', '/dev/shm', '/run')}
    real = os.path.realpath(str(directory))
    return not any(real == p or real.startswith(p + os.sep) for p in volatile)


def _retirable(repo, directory, remote, accepted):
    """Every prerequisite must be shown now; anything unreadable retains the branch."""
    candidate, branch = accepted['candidate_sha'], accepted['branch']
    target = accepted['retire']
    d.require(target['ref'] == 'refs/heads/' + branch and target['expected_sha'] == candidate
              and target['no_incident_or_hold_declared'] is True and 'retire' in accepted['operations'],
              'RETIRE_NOT_GRANTED')
    d.require(branch != accepted['pr_base'], 'RETIRE_PROTECTED_BRANCH')
    d.require(remote.ref(remote.destination, remote.ref_name) == candidate, 'RETIRE_TIP_MOVED')
    local = _line(repo, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch, ok=(0, 1))
    d.require(local in ('', candidate), 'RETIRE_LOCAL_COMMITS')
    d.require(remote.contains(candidate, accepted['pr_base']), 'RETIRE_UNMERGED_COMMITS')
    for block in _git(repo, 'worktree', 'list', '--porcelain').split('\n\n'):
        fields = dict(line.partition(' ')[::2] for line in block.splitlines())
        if fields:
            d.require('prunable' not in fields and os.path.isdir(fields.get('worktree', '')), 'RETIRE_WORKTREE_UNKNOWN')
            d.require(fields.get('branch') != 'refs/heads/' + branch, 'RETIRE_BRANCH_CHECKED_OUT')
    d.require(not remote.open_pull_requests(), 'RETIRE_OPEN_PULL_REQUEST')
    d.require(_durable(directory), 'RETIRE_EVIDENCE_NOT_DURABLE')
    d.require(not d.present(directory / 'hold'), 'RETIRE_HOLD')


class Closure:
    def __init__(self, repo, directory, clock=time.time):
        self.repo, self.directory, self.clock = repo, directory, clock
        with _mission_lock(directory):  # admission is ordered against acceptance publication
            self._admit()

    def _admit(self):
        repo, directory = self.repo, self.directory
        self.accepted = _acceptance(directory)
        gate1, plan = _plan(directory, self.accepted['gate1_sha256'], repo)
        d.require(self.accepted['backend'] == gate1['backend'], 'ASSURANCE_LABEL_UNPROVEN')  # one backend, both gates
        self.request = plan['request']
        imported = gate1['operations'] == ['stage', 'commit'] or d.present(directory / RECONCILIATION_FILE)
        if imported:
            reconciled = _validate_imported_reconciliation(directory)
            d.require(self.accepted.get('security_checks'), 'IMPORTED_SECURITY_REQUIRED')
            d.require(self.accepted.get('reconciliation_digest') == d.digest(reconciled)
                      and reconciled['candidate_sha'] == self.accepted['candidate_sha']
                      and reconciled['pr_number'] == self.accepted['pr_number']
                      and reconciled['plan_digest'] == plan['digest'], 'ACCEPTANCE_STALE')
            self.security = self.accepted['security_checks']
            self.trunk_security = self.accepted.get('trunk_security_checks')
        else:
            d.require('reconciliation_digest' not in self.accepted, 'ACCEPTANCE_STALE')
            context = _context(directory, gate1)
            self.security = context.get('security_checks', ())
            self.trunk_security = context.get('trunk_security_checks')
        d.require(self.accepted['repository'] == gate1['repository'] and self.accepted['branch'] == gate1['branch']
                  and self.accepted['base_sha'] == gate1['base_sha'], 'ACCEPTANCE_GRANT_MISMATCH')
        self.journal = ClosureJournal(directory / 'closure.jsonl', gate1['repository'], repo, create=False)
        accepted = self._events('accept')
        if len(accepted) != 1 or accepted[0]['grant_sha256'] != self.accepted['digest']:
            self.journal.close()
            raise d.Rejected('GRANT_ALTERED')
        try:  # an acceptance never carries over to a different delivered candidate
            if not imported:
                d.require(_sidecar(repo, directory)['binding']['sha'] == self.accepted['candidate_sha']
                          and self.accepted.get('trunk_security_checks') == self.trunk_security, 'ACCEPTANCE_STALE')
        except BaseException:
            self.journal.close()
            raise

    def _events(self, name, step=None):
        return [e for e in self.journal.entries[1:] if e['event'] == name and (step is None or e['step'] == step)]

    def _append(self, event, **fields):
        self.journal.append(event, grant_sha256=self.accepted['digest'], **fields)

    def _done(self, step, value):
        if not self._events('done', step):
            if not self._events('begin', step):
                self._append('begin', step=step)
            self._append('done', step=step, value=value)

    def _check_replacements(self):
        git_dir = Path(os.path.normpath(os.path.join(str(self.repo), _line(self.repo, 'rev-parse', '--git-common-dir'))))
        refuse_replacements(git_dir, lambda *args: _git(self.repo, *args))

    def step(self, name, observe, guard, mutate):
        """Observe, and mutate once only when no attempt was ever recorded. Nothing is replayed."""
        d.require(not self.journal.failed, 'JOURNAL_APPEND_FAILED')  # before any observation: recorded steps may be unconfirmed
        value = observe()
        if value is not None:
            self._done(name, value)
            return value
        d.require(not self._events('done', name), 'CLOSURE_STATE_REGRESSED')
        d.require(not self._events('begin', name), 'CLOSURE_OUTCOME_UNRESOLVED')
        d.require(self.clock() < self.accepted['expires_at'], 'GRANT_EXPIRED')
        self._check_replacements()
        guard()
        self._append('begin', step=name)
        cause = None
        try:
            mutate()
        except d.Rejected as error:
            cause = str(error)  # the command may still have applied; observation decides
        value = observe()
        if value is None:
            if cause and REASON.fullmatch(cause):
                self._append('stop', reason=cause)
            raise d.Rejected('CLOSURE_OUTCOME_UNRESOLVED')
        self._done(name, value)
        return value

    def run(self):
        d.require(not self.journal.failed, 'JOURNAL_APPEND_FAILED')  # before any read or launch: recorded steps may be unconfirmed
        self._check_replacements()
        accepted, request = self.accepted, self.request
        candidate, number = accepted['candidate_sha'], accepted['pr_number']
        remote = native.NativeRemote(self.repo, request, str(self.directory))
        remote.requires_authority = True  # the acceptance must still hold when each mutating process is created
        remote.authority = lambda: d.require(self.clock() < accepted['expires_at'], 'GRANT_EXPIRED')
        remote.preflight()

        def state():
            value = remote.pr_state(number)
            d.require(value['head'] == candidate, 'REMOTE_HEAD_CHANGED')
            d.require(value['state'] in ('OPEN', 'MERGED'), 'PR_NOT_OPEN')
            return value

        def readied():
            value = state()
            return 'ready' if value['state'] == 'MERGED' or not value['draft'] else None

        def merged():
            value = state()
            if value['state'] != 'MERGED':
                return None
            d.require(d.oid(value['merge_sha']), 'MERGE_IDENTITY_UNKNOWN')
            return value['merge_sha']

        try:
            self.step('ready', readied, lambda: _acceptable(remote, request, accepted, True, self.security),
                      lambda: remote.mark_ready(number))
            merge = self.step('merge', merged, lambda: _acceptable(remote, request, accepted, False, self.security),
                              lambda: remote.merge(number, candidate))
            commit = remote.commit_object(merge)
            d.require(commit['parents'] == [accepted['base_sha'], candidate], 'TRUNK_PARENTS_MISMATCH')
            d.require(commit['tree'] == accepted['tree'], 'TRUNK_TREE_MISMATCH')
            d.require(remote.contains(merge, accepted['pr_base']), 'TRUNK_MERGE_NOT_ON_BASE')
            done_receipt = self._events('done', 'receipt')
            done_trunk = self._events('done', 'trunk_verify')
            path = self.directory / 'closure-receipt.json'
            if done_receipt:
                d.require(len(done_receipt) == 1 and len(done_trunk) == 1
                          and done_trunk[0]['value'] == merge, 'RECEIPT_CONFLICT')
                d.require(d.present(path), 'RECEIPT_CONFLICT')
                receipt = _private(path, 'RECEIPT_CONFLICT', exact_mode=0o600)
                raw = d.read(path)
                d.require(hashlib.sha256(raw).hexdigest() == done_receipt[0]['value']
                          and d.canonical(receipt) + b'\n' == raw, 'RECEIPT_CONFLICT')
                expected_receipt = dict(
                    contract=LIFECYCLE_CONTRACT, status='CLOSED', repository=accepted['repository'],
                    candidate_sha=candidate, tree=accepted['tree'], merge_sha=merge, parents=commit['parents'],
                    pull_request=number, gate1_sha256=accepted['gate1_sha256'], gate2_sha256=accepted['digest'],
                    approver=accepted['approver'], assurance=accepted['assurance'], independent_review='NOT_RUN')
                min_checks = (set(accepted['required_checks'])
                              | set(self.trunk_security or self.security)
                              | set(accepted.get('branch_check_policy', ())))
                d.require(isinstance(receipt, dict)
                          and set(receipt) == set(expected_receipt) | {'trunk_checks'}
                          and all(_strict_equal(receipt[k], v) for k, v in expected_receipt.items())
                          and type(receipt['trunk_checks']) is dict
                          and min_checks <= set(receipt['trunk_checks'].keys())
                          and all(d.text(k) and type(v) is str and v == 'pass'
                                  for k, v in receipt['trunk_checks'].items()),
                          'RECEIPT_CONFLICT')
            else:
                security = self.trunk_security or self.security  # candidate names unless the owner named trunk ones
                integrations = _merge_branch_policies(accepted.get('branch_check_policy'),
                                                      remote.branch_check_policy(accepted['pr_base']))
                required = sorted(set(accepted['required_checks']) | set(security) | set(integrations.keys()))
                checks = remote.commit_checks(merge, required, unique=True, required_integrations=integrations)
                _evidence(self.directory, 'trunk', dict(merge_sha=merge, checks=checks, observed_at=int(self.clock())))
                if any(v == 'fail' for v in checks.values()):
                    raise d.Rejected('TRUNK_CHECKS_FAILED')
                if any(v != 'pass' for v in checks.values()):
                    return dict(phase='AWAITING_TRUNK_CHECKS', merge_sha=merge, checks=checks, reasons=[],
                                next=command('resume', self.repo, self.directory))
                self._done('trunk_verify', merge)
                receipt = dict(
                    contract=LIFECYCLE_CONTRACT, status='CLOSED', repository=accepted['repository'],
                    candidate_sha=candidate, tree=accepted['tree'], merge_sha=merge, parents=commit['parents'],
                    pull_request=number, trunk_checks=checks, gate1_sha256=accepted['gate1_sha256'],
                    gate2_sha256=accepted['digest'], approver=accepted['approver'], assurance=accepted['assurance'],
                    independent_review='NOT_RUN')
                data = d.canonical(receipt) + b'\n'
                if d.present(path):
                    _private(path, 'RECEIPT_CONFLICT', exact_mode=0o600)
                    d.require(d.read(path) == data, 'RECEIPT_CONFLICT')
                else:
                    _write(path, data)
                _private(path, 'RECEIPT_CONFLICT', exact_mode=0o600)
                d.require(d.read(path) == data, 'RECEIPT_CONFLICT')
                self._done('receipt', hashlib.sha256(data).hexdigest())
            retirement = self.retire(remote) if accepted['retire'] else 'NOT_GRANTED'
            _evidence(self.directory, 'closure', dict(receipt=receipt, retirement=retirement))
            return dict(phase='CLOSED', candidate_sha=candidate, merge_sha=merge, receipt=str(path),
                        retirement=retirement, reasons=[])
        except d.Rejected as error:
            if REASON.fullmatch(str(error)):
                self._append('stop', reason=str(error))
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt):
            with contextlib.suppress(Exception):  # a note for diagnosis; the original failure still surfaces
                self._append('stop', reason='CLOSURE_INTERRUPTED')
            raise

    def retire(self, remote):
        """Closure stands whatever happens here; a failed prerequisite keeps the branch and says why."""
        def gone():
            return 'absent' if remote.ref(remote.destination, remote.ref_name) is None else None

        try:
            self.step('retire', gone,
                      lambda: _retirable(self.repo, self.directory, remote, self.accepted),
                      lambda: remote.delete_ref(self.accepted['candidate_sha']))
        except d.Rejected as error:
            reason = str(error)
            if REASON.fullmatch(reason):
                self._append('stop', reason=reason)
            return 'RETAINED:' + reason
        return 'RETIRED'


def resume(repo, directory, message=None, body='', executor=None):
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    d.require(directory.is_dir(), 'GRANT_MISSING')
    d.require(not d.present(directory / 'end.json'), 'MISSION_ENDED')
    if executor is not None:
        d.require(d.text(executor), 'USAGE')
        with m.Mission(repo, directory):
            pass  # a declaration is preserved only for a valid mission
        _evidence(directory, 'executor', dict(declared_executor=executor, declared_at=int(time.time())))
    if d.present(directory / 'acceptance.json') or d.present(directory / 'closure.jsonl'):
        d.require(message is None, 'CANDIDATE_ALREADY_ACCEPTED')
        closure = Closure(repo, directory)
        try:
            return closure.run()
        except d.Rejected as error:
            if str(error) in ('REQUIRED_CHECKS_PENDING', 'SECURITY_CHECKS_PENDING'):
                return dict(phase='AWAITING_CHECKS', reasons=[str(error)], next=command('resume', repo, directory))
            raise
        finally:
            closure.journal.close()
    if d.present(directory / RECONCILIATION_FILE):
        d.require(message is None and not body, 'OPERATION_NOT_GRANTED')
        reconciled = _validate_imported_reconciliation(directory)
        return dict(phase='RECONCILED', candidate_sha=reconciled['candidate_sha'], reasons=[],
                    next=command('accept', repo, directory) + " --security-check 'NAME'")
    return _deliver(repo, directory, message, body)


# ---- bounded waiting ----

def wait(repo, directory, seconds, message=None, body='', executor=None, facts=None, clock=time.monotonic,
         sleep=time.sleep):
    """Stay in the foreground until the grant appears or pending checks settle, at most `seconds`. No daemon.

    Only waiting states are polled. Any refusal or failure ends the wait; nothing is retried."""
    deadline, announced = clock() + seconds, False
    while True:
        if any(d.present(directory / name) for name in ('context.json', 'acceptance.json', RECONCILIATION_FILE)):
            result = resume(repo, directory, message, body, executor)
            message = executor = None
            if result['phase'] not in WAITING or clock() >= deadline:
                return result
        else:
            if not announced:
                announced = True
                print('Waiting for Gate 1 at a trusted terminal:\n  ' + (
                    grant_command(repo, directory, *facts) if facts else command('grant', repo, directory) + ' ...'),
                    file=sys.stderr, flush=True)
            d.require(clock() < deadline, 'GRANT_MISSING')
        sleep(max(0.0, min(POLL_SECONDS, deadline - clock())))


# ---- guided owner invocation and mission preparation ----

def _source_metadata(source):
    origin = _line(source, 'config', '--get', 'remote.origin.url', ok=(0, 1))
    identity = {key: _line(source, 'config', '--get', key, global_config=True, ok=(0, 1))
                for key in ('user.name', 'user.email')}
    d.require(all(d.text(value) for value in identity.values()), 'AUTHOR_IDENTITY_UNKNOWN')
    d.require(bool(origin)
              and re.fullmatch(r'https://github\.com/[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*', origin)
              and not origin.endswith('/.git'), 'NATIVE_DESTINATION_UNSUPPORTED')
    return origin, identity


def _require_external_dir(path, code):
    from .result_template import _require_external, _vs

    d.safe_path(path)
    d.require(d.present(path) and stat.S_ISDIR(path.lstat().st_mode), code)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_external(fd)
    except _vs.Blocked:
        raise d.Rejected(code) from None
    finally:
        os.close(fd)


def _clone_checkout(source, target, start, branch, origin, identity, mismatch_code):
    _git(source, 'clone', '--no-local', '--no-checkout', '--template=', '--', str(source), str(target))
    _git(target, 'remote', 'set-url', 'origin', origin)
    for key, value in identity.items():
        _git(target, 'config', '--local', '--', key, value)
    _git(target, 'switch', '--no-track', '-c', branch, start)
    git_dir = target / '.git'
    d.require(d.present(git_dir) and stat.S_ISDIR(git_dir.lstat().st_mode), 'UNSUPPORTED_GIT_LAYOUT')
    d.require(_line(target, 'rev-parse', '--verify', 'HEAD') == start and not _changed(target), mismatch_code)


def _check_prepare_directory(source, target, directory, is_default):
    d.require(source not in directory.parents and directory != source
              and target not in directory.parents and directory != target, 'JOURNAL_INSIDE_REPOSITORY')
    current = Path(directory.anchor)
    deepest = current
    for part in directory.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        d.require(not stat.S_ISLNK(info.st_mode), 'UNSAFE_PATH')
        d.require(stat.S_ISDIR(info.st_mode), 'NATIVE_PRIVATE_JOURNAL_REQUIRED')
        deepest = current
    _require_external_dir(deepest, 'JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED')
    if d.present(directory):
        info = directory.lstat()
        d.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                  'NATIVE_PRIVATE_JOURNAL_REQUIRED')
    else:
        d.require(is_default, 'NATIVE_PRIVATE_JOURNAL_REQUIRED')


def _verify_existing_baseline(baseline_path, start):
    data = _private(baseline_path, 'PREPARE_BASELINE_UNSAFE')
    d.require(isinstance(data, dict) and data.get('schema') == 'ai-sdlc-lite-baseline/1', 'PREPARE_BASELINE_MISMATCH')
    claimed = data.get('digest')
    body = {key: value for key, value in data.items() if key != 'digest'}
    d.require(isinstance(claimed, str) and d.digest(body) == claimed, 'PREPARE_BASELINE_UNSAFE')
    d.require(data.get('baseline_sha') == start and data.get('baseline_dirty_paths') == []
              and data.get('baseline_dirty_sha256') == {} and data.get('baseline_dirty_state') == {},
              'PREPARE_BASELINE_MISMATCH')
    return data


def _check_mission_binding(target, branch, start, origin, mission_dir):
    """Verify any existing mission metadata in mission_dir matches this exact checkout and mission."""
    repo_url = origin[:-4] if origin.endswith('.git') else origin
    bound, grant_data = False, None
    grant_path = mission_dir / 'grant.json'
    if d.present(grant_path):
        grant_data = _private(grant_path, 'PREPARE_IDENTITY_MISMATCH')
        d.require(isinstance(grant_data, dict) and grant_data.get('repository') == repo_url
                  and grant_data.get('branch') == branch and grant_data.get('base_sha') == start
                  and grant_data.get('mission_directory') == str(mission_dir), 'PREPARE_IDENTITY_MISMATCH')
        bound = True
    context_path = mission_dir / 'context.json'
    if d.present(context_path):
        ctx = _private(context_path, 'PREPARE_IDENTITY_MISMATCH')
        d.require(grant_data is not None and isinstance(ctx, dict)
                  and ctx.get('grant_sha256') == grant_data.get('digest'), 'PREPARE_IDENTITY_MISMATCH')
    for journal_name in ('mission.jsonl', 'closure.jsonl'):
        jpath = mission_dir / journal_name
        if d.present(jpath):
            info = d.safe_path(jpath).lstat()
            d.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                      and info.st_nlink == 1 and not info.st_mode & 0o077, 'PREPARE_IDENTITY_MISMATCH')
            lines = d.read(jpath).decode('utf-8').splitlines()
            d.require(bool(lines), 'PREPARE_IDENTITY_MISMATCH')
            try:
                header = json.loads(lines[0], object_pairs_hook=d.object_pairs)
            except (ValueError, UnicodeError):
                raise d.Rejected('PREPARE_IDENTITY_MISMATCH') from None
            d.require(isinstance(header, dict) and header.get('event') == 'header'
                      and header.get('repository') == repo_url and header.get('root') == str(target),
                      'PREPARE_IDENTITY_MISMATCH')
            bound = True
    return bound


def _capture_staged_baseline(target, mission_dir, start, publish_to=None):
    with tempfile.TemporaryDirectory(prefix='.baseline-', dir=mission_dir) as stage:
        os.chmod(stage, 0o700)
        staged = Path(stage) / 'baseline.json'
        _scope_command('baseline', target, mission_dir, out=staged)
        staged.chmod(0o600)
        data = _verify_existing_baseline(staged, start)
        if publish_to is not None:
            try:
                os.link(staged, publish_to)
            except FileExistsError:
                raise d.Rejected('PREPARE_BASELINE_EXISTS') from None
    if publish_to is not None:
        dir_fd = os.open(mission_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return _verify_existing_baseline(publish_to, start)
    return data


def _check_existing_checkout(source, target, start, branch, origin):
    d.safe_path(target)
    d.require(stat.S_ISDIR(target.lstat().st_mode), 'PREPARE_CHECKOUT_INCOMPATIBLE')
    git_dir = target / '.git'
    d.require(d.present(git_dir) and stat.S_ISDIR(git_dir.lstat().st_mode), 'UNSUPPORTED_GIT_LAYOUT')
    active_ops = ('MERGE_HEAD', 'REBASE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG',
                  'rebase-merge', 'rebase-apply')
    d.require(not any(d.present(git_dir / name) for name in active_ops), 'PREPARE_CHECKOUT_INCOMPATIBLE')
    d.require(not _changed(target), 'PREPARE_CHECKOUT_DIRTY')
    d.require(_line(target, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1)) == origin,
              'PREPARE_IDENTITY_MISMATCH')
    d.require(_branch(target) == branch, 'PREPARE_BRANCH_MISMATCH')
    d.require(_line(target, 'rev-parse', '--verify', 'HEAD') == start, 'PREPARE_BASELINE_MISMATCH')
    identity = {key: _line(target, 'config', '--get', key, global_config=True, ok=(0, 1))
                for key in ('user.name', 'user.email')}
    d.require(all(d.text(value) for value in identity.values()), 'AUTHOR_IDENTITY_UNKNOWN')


def prepare(source, target, branch, start=None, base=None, directory=None, provider=None):
    """Prepare or idempotently verify an isolated ordinary mission checkout and private baseline record."""
    from . import adapters

    source = d.safe_path(source)
    d.require(d.ref('refs/heads/' + branch), 'USAGE')
    if provider is not None:
        d.require(provider in adapters.SUPPORTED_PROFILE_PROVIDERS, 'USAGE')
    actual = _line(source, 'rev-parse', '--verify', 'HEAD')
    if start is None:
        start = actual
    else:
        d.require(d.oid(start), 'USAGE')
        d.require(actual == start, 'PREPARE_BASELINE_MISMATCH')
    d.require(not _changed(source), 'PREPARE_BASELINE_MISMATCH')
    if base is not None:
        d.require(d.ref('refs/heads/' + base) and branch != base, 'USAGE')
    else:
        head = _line(source, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', ok=(0, 1))
        if head.startswith('origin/'):
            base = head[len('origin/'):]
            d.require(branch != base, 'PREPARE_BRANCH_MISMATCH')
    origin, identity = _source_metadata(source)
    raw_target = str(target)
    d.require(raw_target.strip() and '..' not in Path(raw_target).parts and not any(ord(c) < 32 for c in raw_target),
              'UNSAFE_PATH')
    target = Path(os.path.abspath(os.path.expanduser(raw_target)))
    d.require(target != source and target not in source.parents and source not in target.parents,
              'PREPARE_CHECKOUT_UNSAFE')
    _require_external_dir(target.parent, 'PREPARE_CHECKOUT_UNSAFE')

    default = current_directory(target, branch)
    if mission_state(target, default) in ('ENDED', 'CLOSED'):
        default = next_directory(target, branch)
    if directory is None:
        mission_dir = default
    else:
        raw_dir = str(directory)
        d.require(raw_dir.strip() and '..' not in Path(raw_dir).parts and not any(ord(c) < 32 for c in raw_dir),
                  'UNSAFE_PATH')
        mission_dir = Path(os.path.abspath(os.path.expanduser(raw_dir)))
    is_default = mission_dir == default
    d.require(is_default or mission_dir.parent != default.parent, 'PREPARE_IDENTITY_MISMATCH')
    d.require(not d.present(mission_dir / 'end.json'), 'MISSION_ENDED')
    _check_prepare_directory(source, target, mission_dir, is_default)
    bound = _check_mission_binding(target, branch, start, origin, mission_dir) if d.present(mission_dir) else False
    baseline_path = mission_dir / 'baseline.json'
    existed = d.present(target)
    if not existed:
        d.require(not d.present(baseline_path), 'PREPARE_BASELINE_EXISTS')
        if provider == 'copilot':
            _, err = adapters._copilot_context(source)
            if err:
                raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                                 else 'COPILOT_CONTEXT_UNAVAILABLE')
        _clone_checkout(source, target, start, branch, origin, identity, 'PREPARE_BASELINE_MISMATCH')
        checkout_state = 'CREATED'
    else:
        _check_existing_checkout(source, target, start, branch, origin)
        checkout_state = 'REUSED'

    context = None
    if provider == 'copilot':
        context, err = adapters._copilot_context(target)
        if err:
            raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                             else 'COPILOT_CONTEXT_UNAVAILABLE')

    if not d.present(mission_dir):
        _init_default_directory(target, mission_dir)
        _check_prepare_directory(source, target, mission_dir, is_default)
    if d.present(baseline_path):
        d.require(is_default or bound, 'PREPARE_IDENTITY_MISMATCH')
        existing = _verify_existing_baseline(baseline_path, start)
        live = _capture_staged_baseline(target, mission_dir, start)
        d.require(existing == live, 'PREPARE_BASELINE_MISMATCH')
        baseline_state = 'REUSED'
    else:
        _capture_staged_baseline(target, mission_dir, start, publish_to=baseline_path)
        baseline_state = 'CREATED'

    tree_sha = _line(target, 'rev-parse', '--verify', 'HEAD^{tree}')
    return dict(
        phase='PREPARED', checkout=str(target), checkout_state=checkout_state, branch=branch, base=base,
        baseline_sha=start, tree_sha=tree_sha, mission_dir=str(mission_dir),
        baseline_record=str(baseline_path), baseline_state=baseline_state, provider=provider,
        context=context, authorization='NONE', reasons=[],
        next=command('grant', target, mission_dir),
    )


def _guided_checkout(source, target, start, branch, base):
    m.require_terminal()
    d.require(d.oid(start) and d.ref('refs/heads/' + branch) and d.ref('refs/heads/' + base)
              and branch != base, 'USAGE')
    actual = _line(source, 'rev-parse', '--verify', 'HEAD')
    d.require(actual == start and not _changed(source), 'GUIDED_BASELINE_MISMATCH')
    origin, identity = _source_metadata(source)
    _require_external_dir(target.parent, 'GUIDED_CHECKOUT_EXISTS_OR_UNSAFE')
    d.require(not d.present(target) and target not in source.parents and source not in target.parents,
              'GUIDED_CHECKOUT_EXISTS_OR_UNSAFE')
    _clone_checkout(source, target, start, branch, origin, identity, 'GUIDED_BASELINE_MISMATCH')


def _scope_command(action, repo, directory, **files):
    # Use the invoking installation's verifier, never an executable from the worker checkout.
    from .cli import VERIFIER

    argv = [sys.executable, '-I', '-B', str(VERIFIER), action, '--repo', str(repo)]
    for flag, path in files.items():
        argv += ['--' + flag.replace('_', '-'), str(path)]
    done = subprocess.run(argv, cwd=directory, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=60, check=False)
    d.require(done.returncode == 0, 'GUIDED_' + action.upper() + '_FAILED')


def _verify_guided(repo, directory, gate1, context):
    baseline = _private(directory / 'baseline.json', 'GUIDED_BASELINE_UNSAFE')
    result = directory / 'worker' / 'result.json'
    d.require(d.present(result), 'GUIDED_RESULT_MISSING')
    d.safe_path(result)
    d.require(stat.S_ISREG(result.lstat().st_mode), 'GUIDED_RESULT_UNSAFE')
    d.require(baseline.get('baseline_sha') == gate1['base_sha'], 'GUIDED_BASELINE_MISMATCH')
    declaration = d.load(result)
    d.require(isinstance(declaration, dict) and declaration.get('baseline_sha') == gate1['base_sha']
              and declaration.get('execution_state') == 'complete'
              and declaration.get('allowed_paths') == gate1['allowed_paths']
              and declaration.get('required_verification') == context['verification']
              and all(path in gate1['allowed_paths'] for path in declaration.get('allowed_sensitive_paths', [])),
              'GUIDED_RESULT_SCOPE_MISMATCH')
    _require_declared_scope(declaration, gate1, 'GUIDED_RESULT_SCOPE_MISMATCH')
    _require_reconciled(repo, gate1, declaration, baseline)
    _scope_command('verify', repo, directory, result=result, baseline_record=directory / 'baseline.json')


# ---- grant-bound scope ----
# The grant, not the result file, says what may change, and the files are compared here without Git configuration,
# attributes, filters or index flags deciding what counts as a change.

def _strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _literal(path):
    return path.isprintable() and not any(char in path for char in '*?\\')


def _covered(path, allowed):
    """Exact path, or anything below an entry that ends with '/'. Entries are never patterns."""
    return any(path == item or (item.endswith('/') and path.startswith(item)) for item in allowed)


def _require_declared_scope(declaration, gate1, code, artifacts=()):
    """The result file repeats the grant's scope and widens it nowhere."""
    allowed = gate1['allowed_paths']
    d.require(all(_literal(item) for item in allowed), 'GRANT_PATH_NOT_LITERAL')
    declared, sensitive = declaration.get('allowed_paths'), declaration.get('allowed_sensitive_paths', [])
    d.require(declaration.get('baseline_sha') == gate1['base_sha'] and _strings(declared)
              and sorted(declared) == sorted(allowed) and _strings(sensitive)
              and all(_literal(item) and _covered(item, allowed) for item in sensitive), code)
    d.require(declaration.get('ignorable_paths', []) == list(artifacts),
              code if artifacts else 'RESULT_IGNORABLE_PATHS')


def _tree(repo, revision):
    entries = {}
    for item in _git(repo, 'ls-tree', '-r', '-z', '--full-tree', revision).split('\0'):
        if item:
            head, path = item.split('\t', 1)
            mode, _, oid = head.split()
            entries[path] = (mode, oid)
    return entries


def _file_differs(repo, path, mode, oid):
    """True unless the working file holds exactly the recorded bytes, kind and owner executable bit."""
    current = repo
    try:
        for part in path.split('/')[:-1]:
            current = current / part
            if not stat.S_ISDIR(os.lstat(str(current)).st_mode):
                return True
        info = os.lstat(str(repo / path))
        if mode == '120000':
            if not stat.S_ISLNK(info.st_mode):
                return True
            data = os.fsencode(os.readlink(str(repo / path)))
        else:
            if not stat.S_ISREG(info.st_mode) or bool(info.st_mode & stat.S_IXUSR) != (mode == '100755'):
                return True
            data = (repo / path).read_bytes()
    except FileNotFoundError:
        return True
    return hashlib.new('sha1' if len(oid) == 40 else 'sha256', b'blob %d\0' % len(data) + data).hexdigest() != oid


def _changed_since(repo, base, ignored):
    """Every path that differs from `base` in HEAD, the index or the files, and every untracked path not already
    ignored when the baseline was captured. Line-ending or filter conversion counts as a difference."""
    recorded = _tree(repo, base)
    d.require(all(mode != '160000' for mode, _ in recorded.values()), 'GRANT_SUBMODULES_UNSUPPORTED')
    changed, index = set(), {}
    for item in _git(repo, 'ls-files', '-s', '-z').split('\0'):
        if item:
            head, path = item.split('\t', 1)
            mode, oid, stage = head.split()
            index[path] = (mode, oid)
            if stage != '0':
                changed.add(path)
    for other in (_tree(repo, 'HEAD'), index):
        changed.update(path for path in set(recorded) | set(other) if recorded.get(path) != other.get(path))
    changed.update(path for path, entry in recorded.items() if _file_differs(repo, path, *entry))
    # Enumerate every untracked file with ignoreCase off and no ignore filtering so newly ignored files
    # (including case-variants under core.ignorecase=true or nested .gitignore rules) cannot hide.
    untracked = _git(repo, '-c', 'core.ignoreCase=false', '-c', 'core.untrackedCache=false', 'ls-files', '-o', '-z')
    changed.update(path for path in untracked.split('\0') if path and path not in ignored)
    return sorted(changed)


def _excused_artifacts(repo, base, changed, patterns):
    """{path: pattern} of changed paths that are only new, ignored, untracked build output."""
    if not patterns:
        return {}
    ignored = {p for p in _git(repo, 'ls-files', '-o', '-i', '--exclude-standard', '-z').split('\0') if p}
    recorded = set(_tree(repo, base)) | set(_tree(repo, 'HEAD'))
    found = {path: protect.artifact_of(path, patterns) for path in changed
             if path in ignored and path not in recorded and protect.plain_file(repo, path)}
    return {path: pattern for path, pattern in found.items() if pattern}


class _Unreconciled(d.Rejected):
    def __init__(self, reasons, paths):
        super().__init__(reasons[0])
        self.reasons, self.paths = reasons, paths


def _require_reconciled(repo, gate1, declaration, baseline, artifacts=()):
    """Every change since the granted start commit is inside the grant and named by the result."""
    d.require(not baseline.get('baseline_ignored_truncated') and _strings(baseline.get('baseline_ignored_paths')),
              'BASELINE_IGNORED_UNAVAILABLE')
    changed = _changed_since(repo, gate1['base_sha'], set(baseline['baseline_ignored_paths']))
    excused = _excused_artifacts(repo, gate1['base_sha'], changed, artifacts)
    unsafe = protect.unsafe_objects(repo, artifacts)
    changed = sorted(set(changed).difference(excused).union(unsafe))
    reported = declaration.get('modified_paths')
    reported = set(reported) if _strings(reported) else set()
    outside = [path for path in changed if not _covered(path, gate1['allowed_paths'])]
    unreported = [path for path in changed if path not in reported]
    reasons = ['CHANGE_OUTSIDE_GRANT'] * bool(outside) + ['CHANGE_NOT_REPORTED'] * bool(unreported)
    reasons += ['ARTIFACT_OBJECT_UNSAFE'] * bool(unsafe)
    if reasons:
        raise _Unreconciled(reasons, sorted(set(outside + unreported + unsafe)))
    return changed


def _repo_identity(repo):
    """Canonical repository identity: origin URL without .git when configured, else local:<resolved-path>."""
    origin = _line(repo, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1))
    return origin.removesuffix('.git') if origin else 'local:' + str(repo)


def _require_live_binding(repo, held):
    """The grant is unexpired and this is the checkout it was recorded for. Commits after the start are expected."""
    held._live()
    gate1 = held.grant
    repo_id = _repo_identity(repo)
    d.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink()
              and _line(repo, 'rev-parse', '--show-toplevel') == str(repo)
              and _branch(repo) == gate1['branch'] and repo_id == gate1['repository'],
              'GRANT_REPOSITORY_MISMATCH')
    try:
        _git(repo, 'merge-base', '--is-ancestor', gate1['base_sha'], 'HEAD')
    except d.Rejected:
        raise d.Rejected('GRANT_REPOSITORY_MISMATCH') from None


def _grant_verification(repo, directory, result, *, timeout=300):
    from .cli import VERIFIER

    protect.refuse_repository_programs(repo)
    with m.Mission(repo, directory) as held:
        _require_live_binding(repo, held)
        gate1 = held.grant
        d.require(all(_literal(item) for item in gate1['allowed_paths']), 'GRANT_PATH_NOT_LITERAL')
        d.require(d.present(result), 'RESULT_MISSING')
        d.safe_path(result)
        d.require(stat.S_ISREG(result.lstat().st_mode) and repo not in result.parents, 'RESULT_UNSAFE')
        declared_bytes = d.read(result)
        declaration = d.load(result)
        d.require(isinstance(declaration, dict), 'RESULT_UNSAFE')
        record = directory / 'baseline.json'
        d.require(d.present(record), 'BASELINE_MISSING')
        baseline = _verify_existing_baseline(record, gate1['base_sha'])
        from . import check

        artifacts = check.bound_artifacts(directory, gate1)
        _require_declared_scope(declaration, gate1, 'RESULT_SCOPE_MISMATCH', artifacts)
        agent_changes = check.agent_changes(repo, directory, gate1)
        try:
            changed = _require_reconciled(repo, gate1, declaration, baseline, artifacts)
        except _Unreconciled as exc:
            if not agent_changes:
                raise
            raise _Unreconciled(exc.reasons + ['AGENT_FILES_CHANGED'],
                                sorted(set(exc.paths) | set(agent_changes))) from None
        if agent_changes:
            raise _Unreconciled(['AGENT_FILES_CHANGED'], agent_changes)
        done = subprocess.run([sys.executable, '-I', '-B', str(VERIFIER), 'verify', '--repo', str(repo), '--result',
                               str(result), '--baseline-record', str(record), '--format', 'json'],
                              cwd=str(directory), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                              check=False)
        report = json.loads(done.stdout.decode('utf-8'))
        if done.returncode != 0 or report.get('status') != 'PASS':
            failure = _Unreconciled(['VERIFIER_NOT_PASS'], [])
            failure.verifier = report.get('failure_reasons', [])
            raise failure
        d.require(d.read(result) == declared_bytes, 'RESULT_CHANGED')
        _require_live_binding(repo, held)
        return dict(report, contract=GRANT_VERIFICATION_CONTRACT, reasons=[], changed_paths=changed,
                    grant_sha256=gate1['digest'], head=_line(repo, 'rev-parse', '--verify', 'HEAD'),
                    head_tree=_line(repo, 'rev-parse', '--verify', 'HEAD^{tree}'))


def verify_main(argv):
    """`kw verify --mission DIR`: PASS (exit 0) only when every check holds, otherwise BLOCKED (exit 2)."""
    import argparse

    parser = argparse.ArgumentParser(prog='kw verify', allow_abbrev=False,
                                     description='Verify a change against the persisted mission grant.')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--result', required=True)
    parser.add_argument('--mission', required=True, help='mission folder holding grant.json and baseline.json')
    parser.add_argument('--format', choices=('json', 'summary'), default='json')
    parser.add_argument('--out', help='also write the JSON report to a NEW file outside the repository')
    args = parser.parse_args(argv)
    repo = None
    try:
        repo, directory = d.safe_path(args.repo), d.safe_path(args.mission)
        report = _grant_verification(repo, directory, Path(os.path.abspath(args.result)))
    except (d.Rejected, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        reasons = getattr(exc, 'reasons', [str(exc) if isinstance(exc, d.Rejected) else 'VERIFICATION_ERROR'])
        report = dict(contract=GRANT_VERIFICATION_CONTRACT, status='BLOCKED', reasons=reasons,
                      paths=getattr(exc, 'paths', []), verifier_failure_reasons=getattr(exc, 'verifier', []))
    if args.out:
        out = Path(os.path.realpath(args.out))
        try:
            if repo is None or repo == out or repo in out.parents:
                raise OSError('the report must be outside the repository')
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
            with os.fdopen(os.open(args.out, flags, 0o600), 'w', encoding='utf-8') as stream:
                stream.write(json.dumps(report, indent=2, sort_keys=True) + '\n')
        except OSError:
            report = dict(contract=GRANT_VERIFICATION_CONTRACT, status='BLOCKED', reasons=['OUTPUT_UNSAFE'], paths=[])
    if args.format == 'summary':
        lines = ['Grant-bound verification: %s' % report['status']]
        lines += ['reason: ' + reason for reason in report['reasons']]
        lines += ['path: ' + ascii(path) for path in report.get('paths') or report.get('changed_paths', [])]
        if report['status'] == 'PASS':
            lines.append('head: ' + report['head'])
            lines.append('head tree: ' + report['head_tree'])
            lines.append('grant sha256: ' + report['grant_sha256'])
        print('\n'.join(lines))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['status'] == 'PASS' else 2


def _codex_config(exe, repo, env):
    '''Read native configuration through stdio only. Never start a thread or model turn.'''
    with subprocess.Popen([exe, 'app-server', '--listen', 'stdio://'], cwd=repo, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
        deadline = time.monotonic() + 15
        pending = bytearray()
        received = 0

        def send(method, params, identity=None):
            request = {'method': method, 'params': params}
            if identity is not None:
                request['id'] = identity
            server.stdin.write((json.dumps(request) + '\n').encode())
            server.stdin.flush()

        def invalid_constant(value):
            raise ValueError('invalid native configuration constant: ' + value)

        def read(identity):
            nonlocal received
            while time.monotonic() < deadline:
                end = pending.find(b'\n')
                if end < 0:
                    ready, _, _ = select.select([server.stdout], [], [], max(0, deadline - time.monotonic()))
                    if not ready:
                        break
                    chunk = os.read(server.stdout.fileno(), 65536)
                    received += len(chunk)
                    if not chunk or received > 1024 * 1024:
                        break
                    pending.extend(chunk)
                    continue
                try:
                    value = json.loads(pending[:end].decode('utf-8'), object_pairs_hook=d.object_pairs,
                                       parse_constant=invalid_constant)
                except (d.Rejected, RecursionError) as exc:
                    raise ValueError('malformed native configuration response') from exc
                del pending[:end + 1]
                if (isinstance(value, dict) and isinstance(value.get('method'), str)
                        and not {'id', 'error', 'result'}.intersection(value)):
                    continue
                if (not isinstance(value, dict) or type(value.get('id')) is not int or value['id'] != identity
                        or 'error' in value or 'method' in value or not isinstance(value.get('result'), dict)):
                    break
                return value['result']
            raise ValueError('native configuration unavailable')

        try:
            send('initialize', {'clientInfo': {'name': 'kuwaken', 'title': 'KUWAKEN', 'version': '1'},
                                'capabilities': {'experimentalApi': True}}, 0)
            identity = read(0)
            agent = identity.get('userAgent')
            if not isinstance(agent, str) or identity.get('platformOs') != 'linux':
                raise ValueError('unsupported native Codex version or platform')
            product, _, details = agent.partition(' ')
            client, _, version = product.partition('/')
            if client != 'kuwaken' or version not in ('0.174.0', '0.178.0', '0.179.0', '0.180.0') or not details.strip():
                raise ValueError('unsupported native Codex version or platform')
            send('initialized', {})
            send('config/read', {'cwd': str(repo), 'includeLayers': False}, 1)
            config = read(1)['config']
            send('configRequirements/read', {}, 2)
            requirements = read(2)['requirements']
            if not isinstance(config, dict) or (requirements is not None and not isinstance(requirements, dict)):
                raise ValueError('invalid native configuration or requirements')
            return config, requirements, version
        finally:
            # The probe owns only this short-lived stdio process.
            if server.poll() is None:
                server.kill()


def _parse_codex_usage(log_path):
    usage = 'UNKNOWN'
    with log_path.open('rb') as log:
        for line in log:
            with contextlib.suppress(ValueError, UnicodeError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get('type') == 'turn.completed':
                    counts = event.get('usage')
                    fields = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                              'output_tokens', 'reasoning_output_tokens')
                    if isinstance(counts, dict):
                        sample = {name: counts[name] for name in fields if name in counts}
                        if (all(name in sample for name in ('input_tokens', 'cached_input_tokens', 'output_tokens'))
                                and all(type(n) is int and n >= 0 for n in sample.values()) and any(sample.values())):
                            usage = sample
    return usage


def _parse_copilot_observations(log_path, usage_path, usage_before):
    from .cli import _verify_usage_artifact

    denials = 0
    with log_path.open('rb') as log:
        for line in log:
            with contextlib.suppress(ValueError, UnicodeError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get('type') == 'tool.execution_complete':
                    err = event.get('data', {}).get('error')
                    if isinstance(err, dict) and err.get('code') == 'denied':
                        denials += 1
    status = _verify_usage_artifact(usage_path, usage_before)
    usage = 'UNKNOWN'
    if status.startswith('OBSERVED '):
        payload = d.load(Path(usage_path))
        sample = {'dollar_cost': 'UNKNOWN'}
        for key in ('totalUserRequests', 'totalPremiumRequestCost', 'totalNanoAiu', 'totalApiDurationMs'):
            if key in payload and type(payload[key]) is int and payload[key] >= 0:
                sample[key] = payload[key]
        if isinstance(payload.get('tokenDetails'), dict):
            sample['tokenDetails'] = payload['tokenDetails']
        if len(sample) > 1:
            usage = sample
    return usage, status, denials


_SHELL_OPERATORS = frozenset((';', '&', '&&', '|', '||', '<', '>', '>>', '(', ')'))
_DISALLOWED_VERIFY_SHELLS = frozenset(('sh', 'bash', 'dash', 'zsh', 'fish', 'ksh', 'csh', 'tcsh'))
_VERIFY_ENV_ALLOWLIST = ('HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'TMPDIR', 'TERM')


def _without_repository_bytecode(argv, env, cache):
    """Point a check at the empty `cache` so Python compiles source instead of reading bytecode left beside it.

    The variable reaches child interpreters. `-I` and `-E` ignore it, so a directly invoked interpreter also gets
    the `-X` option. Not isolation: a nested `-I`/`-E` interpreter, sourceless modules and other caches remain."""
    if re.fullmatch(r'(python|pypy)[0-9.]*', os.path.basename(argv[0])):
        argv = [argv[0], '-X', 'pycache_prefix=' + cache, *argv[1:]]
    return argv, dict(env, PYTHONPYCACHEPREFIX=cache)


def _parse_verify_commands(commands):
    d.require(isinstance(commands, list) and bool(commands), 'GUIDED_VERIFY_COMMAND_UNSAFE')
    parsed = []
    for raw in commands:
        d.require(isinstance(raw, str) and d.text(raw), 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require('`' not in raw and '$(' not in raw, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        try:
            lexer = shlex.shlex(raw, posix=True, punctuation_chars=';&|<>()')
            lexer.whitespace_split = True
            tokens = list(lexer)
            argv = shlex.split(raw, posix=True)
        except ValueError:
            raise d.Rejected('GUIDED_VERIFY_COMMAND_UNSAFE') from None
        d.require(bool(argv) and tokens == argv, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require(not any(tok in _SHELL_OPERATORS for tok in tokens), 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require(os.path.basename(argv[0]) not in _DISALLOWED_VERIFY_SHELLS, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        parsed.append((raw, argv))
    return parsed


def _path_overlaps(candidate, *roots):
    cand_real = Path(os.path.realpath(str(candidate)))
    for root in roots:
        root_real = Path(os.path.realpath(str(root)))
        if (candidate == root or root in candidate.parents or candidate in root.parents
                or cand_real == root_real or root_real in cand_real.parents or cand_real in root_real.parents):
            return True
    return False


def _is_trusted_executable_mode(st):
    """Reject world-writable paths; accept group-writable only when st_gid is a verified single-user primary group."""
    if (st.st_mode & 0o002) != 0:
        return False
    if (st.st_mode & 0o020) == 0:
        return True
    if not hasattr(os, 'geteuid'):
        return False
    euid = os.geteuid()
    if st.st_uid != euid:
        return False
    try:
        import grp
        import pwd
    except ImportError:
        return False
    try:
        me = pwd.getpwuid(euid)
        if st.st_gid != me.pw_gid:
            return False
        group = grp.getgrgid(st.st_gid)
        all_users = pwd.getpwall()
    except (KeyError, OSError):
        return False
    allowed_names = {me.pw_name, 'root'}
    if any(member not in allowed_names for member in group.gr_mem):
        return False
    if any(entry.pw_gid == st.st_gid and entry.pw_uid not in (euid, 0) for entry in all_users):
        return False
    return True


def _trusted_launch_path(repo, mission_dir, raw_path=None):
    source = os.environ.get('PATH', '') if raw_path is None else raw_path
    kept, seen = [], set()
    for entry in source.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        p = Path(os.path.abspath(entry))
        try:
            real_p = Path(os.path.realpath(str(p)))
            st = real_p.stat()
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or not _is_trusted_executable_mode(st):
            continue
        if _path_overlaps(p, repo, mission_dir) or _path_overlaps(real_p, repo, mission_dir):
            continue
        text = str(p)
        if text not in seen:
            seen.add(text)
            kept.append(text)
    if not kept:
        for fallback in ('/usr/bin', '/bin'):
            try:
                st = Path(os.path.realpath(fallback)).stat()
                if stat.S_ISDIR(st.st_mode) and _is_trusted_executable_mode(st):
                    kept.append(fallback)
            except OSError:
                pass
    return os.pathsep.join(kept)


def _sanitized_verify_env(trusted_path, base_env=None, git_mode=False):
    source = os.environ if base_env is None else base_env
    env = {key: source[key] for key in _VERIFY_ENV_ALLOWLIST if key in source and isinstance(source[key], str)}
    env['PATH'] = trusted_path
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    if git_mode:
        env['GIT_CONFIG_NOSYSTEM'] = '1'
        env['GIT_CONFIG_GLOBAL'] = os.devnull
        env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def _resolve_trusted_executable(raw_prog, repo, mission_dir, trusted_path, code='GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
    d.require(isinstance(raw_prog, str) and d.text(raw_prog), code)
    if os.sep in raw_prog or '/' in raw_prog:
        d.require(os.path.isabs(raw_prog), code)
        found = raw_prog
    else:
        found = shutil.which(raw_prog, path=trusted_path)
    d.require(bool(found), code)
    found_path = Path(os.path.abspath(found))
    d.require(not _path_overlaps(found_path, repo, mission_dir), code)
    try:
        canonical = Path(os.path.realpath(str(found_path)))
        found_parent_st = Path(os.path.realpath(str(found_path.parent))).stat()
        canon_parent_st = canonical.parent.stat()
    except OSError:
        raise d.Rejected(code) from None
    d.require(not _path_overlaps(canonical, repo, mission_dir), code)
    d.require(_is_trusted_executable_mode(found_parent_st) and _is_trusted_executable_mode(canon_parent_st), code)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(canonical), flags)
    except OSError:
        raise d.Rejected(code) from None
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        d.require(stat.S_ISREG(st.st_mode) and _is_trusted_executable_mode(st) and os.access(str(canonical), os.X_OK), code)
        digest = hashlib.sha256(stream.read()).hexdigest()
    return dict(exec_path=str(found_path), canonical=str(canonical), sha256=digest, dev=st.st_dev, ino=st.st_ino)


def _verify_executable_identity(spec, repo, mission_dir):
    code = 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'
    d.require(isinstance(spec, dict), code)
    live = _resolve_trusted_executable(spec.get('exec_path', ''), repo, mission_dir, '', code=code)
    d.require(live['canonical'] == spec.get('canonical')
              and live['sha256'] == spec.get('sha256')
              and live['dev'] == spec.get('dev')
              and live['ino'] == spec.get('ino'), code)
    return live['exec_path']


def _verify_runner_state(directory, repo, expected_sha256=None, expected_identity=None,
                         code='GUIDED_VERIFY_RUNNER_UNSAFE'):
    directory = d.safe_path(directory)
    repo = d.safe_path(repo)
    d.require(not _path_overlaps(directory, repo), code)
    d.require(d.present(directory), code)
    dir_st = directory.lstat()
    d.require(stat.S_ISDIR(dir_st.st_mode) and not stat.S_ISLNK(dir_st.st_mode), code)
    if hasattr(os, 'geteuid'):
        d.require(dir_st.st_uid == os.geteuid(), code)
    d.require((dir_st.st_mode & 0o077) == 0, code)
    runner = directory / 'verify-runner'
    fail_code = 'GUIDED_VERIFY_RUNNER_TAMPERED' if expected_sha256 else code
    d.require(d.present(runner), fail_code)
    try:
        file_st = runner.lstat()
    except OSError:
        raise d.Rejected(fail_code) from None
    d.require(stat.S_ISREG(file_st.st_mode) and not stat.S_ISLNK(file_st.st_mode) and file_st.st_nlink == 1, fail_code)
    if hasattr(os, 'geteuid'):
        d.require(file_st.st_uid == os.geteuid(), fail_code)
    # Mode 0500 is defense-in-depth only, not an immutability boundary for same-UID processes.
    d.require((file_st.st_mode & 0o277) == 0 and (file_st.st_mode & 0o100) != 0, fail_code)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(runner), flags)
    except OSError:
        raise d.Rejected(fail_code) from None
    with os.fdopen(fd, 'rb') as stream:
        open_st = os.fstat(stream.fileno())
        d.require(stat.S_ISREG(open_st.st_mode) and (open_st.st_dev, open_st.st_ino) == (file_st.st_dev, file_st.st_ino),
                  fail_code)
        data = stream.read()
    digest = hashlib.sha256(data).hexdigest()
    identity = (file_st.st_dev, file_st.st_ino)
    if expected_sha256 is not None:
        d.require(digest == expected_sha256, 'GUIDED_VERIFY_RUNNER_TAMPERED')
    if expected_identity is not None:
        d.require(identity == expected_identity, 'GUIDED_VERIFY_RUNNER_TAMPERED')
    return runner, digest, identity


def _create_verify_runner(repo, directory, captured, verification):
    parsed = _parse_verify_commands(verification)
    directory = d.safe_path(directory)
    repo = d.safe_path(repo)
    d.require(not _path_overlaps(directory, repo), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    dir_st = directory.lstat()
    d.require(stat.S_ISDIR(dir_st.st_mode) and not stat.S_ISLNK(dir_st.st_mode) and (dir_st.st_mode & 0o077) == 0,
              'GUIDED_VERIFY_RUNNER_UNSAFE')
    if hasattr(os, 'geteuid'):
        d.require(dir_st.st_uid == os.geteuid(), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    runner = directory / 'verify-runner'
    d.require(not d.present(runner), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    trusted_path = _trusted_launch_path(repo, directory)
    d.require(bool(trusted_path), 'GUIDED_VERIFY_EXECUTABLE_UNSAFE')
    interp_spec = _resolve_trusted_executable(sys.executable, repo, directory, trusted_path,
                                              code='GUIDED_VERIFY_RUNNER_UNSAFE')
    interp = interp_spec['canonical']
    d.require(bool(interp) and not any(c.isspace() for c in interp), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    git_spec = _resolve_trusted_executable('git', repo, directory, trusted_path)
    resolved_commands = []
    for raw, argv in parsed:
        exe_spec = _resolve_trusted_executable(argv[0], repo, directory, trusted_path)
        resolved_commands.append((raw, exe_spec, argv[1:]))
    pinned_env = _sanitized_verify_env(trusted_path)
    kuwaken_root = str(Path(__file__).resolve().parents[1])
    script = (
        f'#!{interp} -IB\n'
        'import os, sys\n'
        'sys.dont_write_bytecode = True\n'
        'if len(sys.argv) != 1:\n'
        '    sys.stderr.write("verify-runner: unauthorized arguments rejected\\n")\n'
        '    sys.exit(2)\n'
        f'if os.path.realpath(__file__) != os.path.realpath({str(runner)!r}):\n'
        '    sys.stderr.write("verify-runner: runner path mismatch\\n")\n'
        '    sys.exit(2)\n'
        f'sys.path.insert(0, {kuwaken_root!r})\n'
        'from kuwaken import mission_run\n'
        'sys.exit(mission_run.run_verify_runner(\n'
        f'    {str(runner)!r}, {str(directory)!r}, {str(repo)!r},\n'
        f'    {captured["digest"]!r}, {captured["base_sha"]!r}, {captured["branch"]!r},\n'
        f'    {captured["repository"]!r}, {list(verification)!r},\n'
        f'    {git_spec!r}, {resolved_commands!r}, {pinned_env!r},\n'
        '))\n'
    ).encode('utf-8')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(runner), flags, 0o500)
    except OSError:
        raise d.Rejected('GUIDED_VERIFY_RUNNER_UNSAFE') from None
    with os.fdopen(fd, 'wb') as stream:
        stream.write(script)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(str(runner), 0o500)
    return _verify_runner_state(directory, repo)


def _pinned_git_line(git_exe, repo, git_env, *args, ok=(0,)):
    done = subprocess.run([git_exe, '-C', str(repo), *args], env=git_env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    d.require(done.returncode in ok, 'GIT_UNAVAILABLE')
    return done.stdout.strip()


def run_verify_runner(expected_runner, expected_mission, expected_repo, expected_grant_sha256,
                      expected_base_sha, expected_branch, expected_repository, expected_verification,
                      git_spec, resolved_commands, pinned_env, clock=time.time):
    """Revalidate live mission authority and execute only the exact launch-pinned Gate-1 verification commands."""
    try:
        mission_dir = Path(expected_mission)
        repo = Path(expected_repo)
        runner_path, _, _ = _verify_runner_state(mission_dir, repo)
        d.require(str(runner_path) == str(expected_runner), 'GUIDED_VERIFY_RUNNER_UNSAFE')
        d.require(isinstance(pinned_env, dict) and isinstance(pinned_env.get('PATH'), str) and bool(pinned_env['PATH']),
                  'GUIDED_VERIFY_RUNNER_UNSAFE')
        # Re-apply explicit allowlist defensively in case of tampered runner arguments.
        clean_env = _sanitized_verify_env(pinned_env['PATH'], base_env=pinned_env, git_mode=False)
        git_env = _sanitized_verify_env(pinned_env['PATH'], base_env=pinned_env, git_mode=True)
        git_exe = _verify_executable_identity(git_spec, repo, mission_dir)
        with m.Mission(repo, mission_dir, clock=clock) as held:
            held._live()
            grant_live = held.grant
            d.require(grant_live['digest'] == expected_grant_sha256
                      and grant_live['base_sha'] == expected_base_sha
                      and grant_live['branch'] == expected_branch
                      and grant_live['repository'] == expected_repository, 'GRANT_BINDING_CHANGED')
            context = _context(mission_dir, grant_live)
        branch = _pinned_git_line(git_exe, repo, git_env, 'symbolic-ref', '--quiet', '--short', 'HEAD', ok=(0, 1))
        head = _pinned_git_line(git_exe, repo, git_env, 'rev-parse', '--verify', 'HEAD')
        d.require(branch == expected_branch and head == expected_base_sha, 'GRANT_BINDING_CHANGED')
        origin = _pinned_git_line(git_exe, repo, git_env, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1))
        repo_url = origin[:-4] if origin.endswith('.git') else origin
        d.require(repo_url == expected_repository, 'GRANT_REPOSITORY_MISMATCH')
        d.require(_private(mission_dir / 'baseline.json', 'GUIDED_BASELINE_UNSAFE').get('baseline_sha')
                  == expected_base_sha, 'GUIDED_BASELINE_MISMATCH')
        d.require(context.get('verification') == list(expected_verification), 'MISSION_CONTEXT_MISMATCH')
        parsed = _parse_verify_commands(context['verification'])
        d.require(isinstance(resolved_commands, list) and len(resolved_commands) == len(parsed),
                  'GUIDED_VERIFY_RUNNER_TAMPERED')
        plan = []
        for (raw, argv), item in zip(parsed, resolved_commands):
            d.require(isinstance(item, (list, tuple)) and len(item) == 3, 'GUIDED_VERIFY_RUNNER_TAMPERED')
            item_raw, exe_spec, item_args = item
            d.require(item_raw == raw and list(item_args) == argv[1:], 'GUIDED_VERIFY_RUNNER_TAMPERED')
            verified_exe = _verify_executable_identity(exe_spec, repo, mission_dir)
            plan.append((raw, [verified_exe, *argv[1:]]))
    except (d.Rejected, OSError) as error:
        sys.stderr.write('verify-runner: blocked (%s)\n' % error)
        return 2
    for raw, argv in plan:
        sys.stdout.write('$ %s\n' % raw)
        sys.stdout.flush()
        try:
            with tempfile.TemporaryDirectory(prefix='kw-pyc-') as cache:
                run_argv, run_env = _without_repository_bytecode(argv, clean_env, cache)
                done = subprocess.run(run_argv, cwd=str(repo), env=run_env, stdin=subprocess.DEVNULL, shell=False)
        except FileNotFoundError:
            sys.stderr.write('verify-runner: authorized executable not found\n')
            return 127
        if done.returncode != 0:
            return done.returncode
    return 0


def _run_guided_worker(repo, directory, captured, executable, verification, provider='codex'):
    from . import adapters
    from .cli import _confirm_launch, _native_invocation, _resolve_profile, _usage_fingerprint

    d.require(provider in adapters.GUIDED_PROVIDERS, 'USAGE')
    _require_launcher()  # it may have gone while the owner was at the Gate 1 prompt; record no worker then
    baseline, worker = directory / 'baseline.json', directory / 'worker'
    d.require(not d.present(worker), 'GUIDED_WORKER_ALREADY_RAN')
    if provider == 'copilot':
        d.require(_private(baseline, 'GUIDED_BASELINE_UNSAFE').get('baseline_sha') == captured['base_sha'],
                  'GUIDED_BASELINE_MISMATCH')
    worker.mkdir(mode=0o700)
    objective = captured['mission'].split(GUIDED_BINDING, 1)[0]
    prompt = (
        f'Implement this authorized mission: {objective}\n'
        f'Allowed paths: {json.dumps(captured["allowed_paths"])}. Baseline: {baseline}. '
        f'The owner handles all Git/GitHub delivery and gates. Do not commit, push, accept, launch '
        f'another worker, or call mission resume. Run these authorized checks on the final edits: '
        f'{json.dumps(verification)}. Save check output in {worker / "verification.log"} and use this exact '
        f'required_verification list in {worker / "result.json"} under RESULT_CONTRACT.md. '
        'Use the exact allowed paths above. Finish only after verification.'
    )
    runner_sha256, runner_identity = None, None
    if provider == 'codex':
        flags = ['--repo', str(repo), '--mission', str(directory), '--mode', 'implement', '--evidence', str(worker)]
        profile, _, _, meta, error = _resolve_profile('codex', flags, allow_mode_and_format=True)
        d.require(error is None and profile['grant_sha256'] == captured['digest'], error or 'GRANT_BINDING_CHANGED')
        argv, env, native_version = _native_invocation('codex', executable, repo, profile, meta[1],
                                                       ('exec', '--ephemeral', '--json', prompt))
        log_path, usage_before = worker / 'codex.jsonl', None
    else:
        with m.Mission(repo, directory) as held:
            held._live()
            grant_live = held.grant
            d.require(grant_live['digest'] == captured['digest'], 'GRANT_BINDING_CHANGED')
            d.require(_branch(repo) == grant_live['branch']
                      and _line(repo, 'rev-parse', '--verify', 'HEAD') == grant_live['base_sha'],
                      'GRANT_BINDING_CHANGED')
            origin = _line(repo, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1))
            repo_url = origin[:-4] if origin.endswith('.git') else origin
            d.require(repo_url == grant_live['repository'], 'GRANT_REPOSITORY_MISMATCH')
        verify_runner, runner_sha256, runner_identity = _create_verify_runner(repo, directory, captured, verification)
        profile, error = adapters.derive_profile(
            provider='copilot', repo=repo, mode='implement', grant=captured,
            evidence_dir=worker, mission_dir=directory, no_auto_update=True, guided_evidence_write=True,
            verify_runner=verify_runner)
        d.require(error is None and profile['grant_sha256'] == captured['digest'], error or 'GRANT_BINDING_CHANGED')
        d.require(not d.present(worker / 'result.json') and not d.present(worker / 'verification.log')
                  and not d.present(Path(profile['usage_file'])), 'GUIDED_STALE_ARTIFACT')
        prompt = (
            f'Implement this authorized mission: {objective}\n'
            f'Allowed paths: {json.dumps(captured["allowed_paths"])}. Baseline: {baseline}. '
            f'The owner handles all Git/GitHub delivery and gates. Do not commit, push, accept, launch '
            f'another worker, or call mission resume. Run this mission-bound verification runner with no arguments '
            f'on the final edits: {verify_runner} (executes authorized checks: {json.dumps(verification)}). '
            f'Save actual check output in {worker / "verification.log"} and use this exact '
            f'required_verification list in {worker / "result.json"} under RESULT_CONTRACT.md with actual exit '
            f'codes (never claim PASS if any check failed or did not run). '
            'Use the exact allowed paths above. Finish only after verification.'
        )
        usage_before = _usage_fingerprint(profile['usage_file'])
        argv, env, _ = _native_invocation('copilot', executable, repo, profile, None,
                                          ('--output-format', 'json', '-p', prompt))
        log_path = worker / 'copilot.jsonl'

    _confirm_launch(provider, repo, profile, meta[1] if provider == 'codex' else None)
    started = time.monotonic()
    with os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as log:
        with subprocess.Popen(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, start_new_session=True) as worker_process:
            try:
                exit_code = worker_process.wait(timeout=MAX_WAIT)
            except (KeyboardInterrupt, subprocess.TimeoutExpired):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(worker_process.pid, signal.SIGKILL)
                exit_code = worker_process.wait()
                _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                          elapsed_ms=int((time.monotonic() - started) * 1000),
                                                          reported_usage='UNKNOWN', native_approval_prompts='UNKNOWN'))
                raise d.Rejected('GUIDED_WORKER_INTERRUPTED') from None
    if provider == 'codex':
        usage = _parse_codex_usage(log_path)
        _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                                  reported_usage=usage, native_approval_prompts='UNKNOWN',
                                                  native_version=native_version))
    else:
        usage, usage_status, denials = _parse_copilot_observations(log_path, profile['usage_file'], usage_before)
        runner_intact = True
        try:
            _verify_runner_state(directory, repo, expected_sha256=runner_sha256, expected_identity=runner_identity)
        except d.Rejected:
            runner_intact = False
        _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                                  reported_usage=usage, usage_artifact=usage_status,
                                                  runtime_denials=denials, native_approval_prompts='UNKNOWN',
                                                  verify_runner_sha256=runner_sha256,
                                                  verify_runner_integrity='INTACT' if runner_intact else 'TAMPERED'))
        d.require(runner_intact, 'GUIDED_VERIFY_RUNNER_TAMPERED')
        d.require(not usage_status.startswith(('STALE', 'INVALID')), 'GUIDED_USAGE_ARTIFACT_INVALID')
    d.require(exit_code == 0, 'GUIDED_WORKER_FAILED')


def _require_launcher():
    """The guided worker is a native session: refuse before any checkout or grant is created."""
    from .cli import _resolve_kuwaken_bin
    d.require(_resolve_kuwaken_bin() is not None, 'LAUNCHER_NOT_IDENTIFIED')


def _guided(repo, directory, values, seconds):
    from . import adapters
    from .cli import _native_executable

    provider = values.get('--provider', 'codex')
    d.require(provider in adapters.GUIDED_PROVIDERS, 'USAGE')
    _require_launcher()
    checks = dict(security_checks=sorted(set(values['--security-check'])),
                  verification=list(dict.fromkeys(values['--verify-command'])))
    if values['--trunk-security-check']:
        checks['trunk_security_checks'] = sorted(set(values['--trunk-security-check']))
    executable = _native_executable(provider)
    d.require(executable is not None, 'CODEX_UNAVAILABLE' if provider == 'codex' else 'COPILOT_UNAVAILABLE')
    if provider == 'copilot':
        parsed_checks = _parse_verify_commands(checks['verification'])
        _, err = adapters._copilot_context(repo)
        if err:
            raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                             else 'COPILOT_CONTEXT_UNAVAILABLE')
        trusted_path = _trusted_launch_path(repo, directory)
        d.require(bool(trusted_path), 'GUIDED_VERIFY_EXECUTABLE_UNSAFE')
        _resolve_trusted_executable('git', repo, directory, trusted_path)
        for _, argv in parsed_checks:
            _resolve_trusted_executable(argv[0], repo, directory, trusted_path)
    captured, _ = grant(repo, directory, values['--mission-text'], values['--allow'], values['--check'],
                        base=values['--base'], guided_checks=checks)
    _scope_command('baseline', repo, directory, out=directory / 'baseline.json')
    (directory / 'baseline.json').chmod(0o600)
    if provider == 'codex':
        _run_guided_worker(repo, directory, captured, executable, checks['verification'])
    else:
        _run_guided_worker(repo, directory, captured, executable, checks['verification'], provider=provider)
    result = wait(repo, directory, seconds, message=values.get('--message', values['--mission-text']))
    if result['phase'] != 'AWAITING_GATE_2':
        return result
    print(render(result, directory), file=sys.stderr, flush=True)
    accept(repo, directory)
    return wait(repo, directory, seconds)


# ---- terminal summary ----
# It goes to stderr beside the unchanged JSON result. Journal contents are this mission's own declarations, not
# fresh remote observations, and nothing rendered here is read back as authority. Rendering never fails a command.

OUTCOMES = {
    'PREPARED': 'Isolated mission checkout and private baseline prepared. No authority granted.',
    'GATE_1_GRANTED': 'Gate 1 captured for delivery. This is not acceptance.',
    'NEEDS_CANDIDATE': 'Nothing delivered yet; the candidate needs a one-line description.',
    'AWAITING_CI': 'Candidate delivered; required checks are still running.',
    'AWAITING_SECURITY_CHECKS': 'Candidate security checks are still running.',
    'AWAITING_GATE_2': 'Candidate delivered and required checks pass. It is not accepted.',
    'CI_FAILED': 'Candidate delivered; a required check failed.',
    'CI_UNKNOWN': 'Candidate delivered; the state of required checks is unknown.',
    'AWAITING_CHECKS': 'Accepted; closure waits for checks before the next step.',
    'AWAITING_TRUNK_CHECKS': 'Merged; closure waits for trunk checks.',
    'CLOSED': 'Merged, trunk verified and receipt written.',
    'HANDOFF': 'Stopped: this session lacks a capability. Run the next command where it is available.',
    'BLOCKED': 'Stopped by a safety condition. No success is claimed.',
    'UNKNOWN': 'Interrupted or unreadable. Do not repeat any step by hand; resume observes before it acts.',
}
DECISIONS = {
    'PREPARED': 'Gate 1: capture a bounded mission grant before implementation',
    'NEEDS_CANDIDATE': 'none from the owner',
    'AWAITING_GATE_2': 'Gate 2: review the pull request, then accept this exact commit or not',
    'CI_FAILED': 'none yet; correct the candidate if the grant allows another, or stop',
}


def _printable(value):
    """One printable line: journals and results may hold text this process did not write."""
    return ''.join(c if unicodedata.category(c)[0] != 'C' else '?' for c in str(value))


def _entries(path):
    try:
        if not d.present(path):
            return []
        rows = [json.loads(line) for line in d.read(path).decode('utf-8').splitlines()]
        return [row for row in rows if isinstance(row, dict)]
    except Exception:  # an unreadable journal is reported by the command itself
        return []


def _first(entries, event, **match):
    for entry in entries:
        if entry.get('event') == event and all(entry.get(k) == v for k, v in match.items()):
            return entry
    return {}


def _span(start, end):
    if type(start.get('ts')) is int and type(end.get('ts')) is int:
        return '%ds' % (end['ts'] - start['ts'])
    return 'UNKNOWN'


def _lines(result, directory, failure):
    phase = result.get('phase', 'UNKNOWN')
    lines = ['KUWAKEN mission: %s' % phase, 'Outcome:      %s' % OUTCOMES.get(phase, 'UNKNOWN')]
    attempt, delivered, closure = None, [], []
    if directory is not None:
        directory = Path(directory)
        try:
            attempt = m.latest_attempt(directory)
        except Exception:
            attempt = None
        if attempt:
            delivered = _entries(directory / m.journal_name(attempt))
        closure = _entries(directory / 'closure.jsonl')
    observed = ([e for e in delivered if e.get('event') == 'observed'] or [{}])[-1]
    candidate = result.get('candidate_sha') or observed.get('candidate')
    if candidate:
        lines.append('Candidate:    %s (attempt %s)' % (candidate, attempt or 'UNKNOWN'))
    if result.get('receipt'):
        lines.append('Receipt:      %s' % result['receipt'])
    if result.get('security_checks'):
        lines.append('Security:     ' + ', '.join('%s=%s' % item for item in sorted(result['security_checks'].items())))
    if result.get('pull_request'):
        lines.append('Pull request: %s' % result['pull_request'])
    checks = result.get('ci') or observed.get('ci')
    if result.get('checks'):
        checks = 'trunk ' + ', '.join('%s=%s' % item for item in sorted(result['checks'].items()))
    elif result.get('merge_sha') and phase == 'CLOSED':
        checks = 'trunk required checks passed on %s' % result['merge_sha']
    lines.append('Verification: required checks %s; %s' %
                 (checks or 'NOT_OBSERVED', 'scope and supplied local evidence verified'
                  if result.get('scope_verified') else 'local verification is not run or recorded by this command'))
    if closure:
        accepted = d.present(directory / 'acceptance.json') and bool(_first(closure, 'accept'))
        done = [s for s in ClosureJournal.STEPS if _first(closure, 'done', step=s)]
        open_steps = [s for s in ClosureJournal.STEPS if _first(closure, 'begin', step=s) and s not in done]
        lines.append('Acceptance:   %s' % ('persisted' if accepted else 'NOT persisted'))
        lines.append('Closure:      done %s; begun without a recorded outcome %s'
                     % (', '.join(done) or 'none', ', '.join(open_steps) or 'none'))
    if result.get('retirement'):
        kept = result['retirement'].startswith('RETAINED')
        lines.append('Branch:       %s%s' % (result['retirement'], '; closure stands and no action is required'
                                             if kept else ''))
    if result.get('reasons'):
        lines.append('Reasons:      %s' % ', '.join(result['reasons']))
    if failure:
        lines.append('Interrupted:  %s' % failure)
    lines.append('Limitations:  gates are POLICY_ONLY; no independent authorization, isolation or review')
    grant = _first(delivered, 'grant')
    sealed = _first(delivered, 'sealed')
    passed = _first(delivered, 'observed', ci='CI_PASS')
    accept = _first(closure, 'accept')
    receipt = _first(closure, 'done', step='receipt')
    if sealed:
        lines.append('Latency:      grant to delivery %s; delivery to checks pass %s; acceptance to receipt %s; '
                     'tokens and cost UNKNOWN' % (_span(grant, sealed), _span(sealed, passed), _span(accept, receipt)))
    decision = DECISIONS.get(phase)
    if 'GRANT_MISSING' in result.get('reasons', ()):
        decision = 'Gate 1: grant this mission at a trusted terminal, or not'
    elif 'NO_CHANGES_TO_DELIVER' in result.get('reasons', ()):
        decision = 'Edit authorized paths and verify locally before running mission resume --message'
    lines.append('Decision:     %s' % (decision or 'none'))
    lines.append('Next:         %s' % (result.get('next') or 'none'))
    steps = result.get('recovery') or []
    for step in [steps] if isinstance(steps, str) else steps:
        lines.append('Recovery:     %s' % step)
    return lines


def render(result, directory, failure=None):
    try:
        return '\n'.join(_printable(line) if line.startswith(('Next:', 'Recovery:')) else _printable(line)[:400]
                         for line in _lines(result, directory, failure))
    except Exception:
        return 'KUWAKEN mission: summary unavailable; the JSON result is authoritative'


# ---- command line ----

def _options(argv, single, repeated=(), switches=()):
    values = {name: [] for name in repeated}
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag in switches and flag not in values:
            values[flag] = True
            index += 1
            continue
        d.require(index + 1 < len(argv) and (flag in repeated or (flag in single and flag not in values)), 'USAGE')
        if flag in repeated:
            values[flag].append(argv[index + 1])
        else:
            values[flag] = argv[index + 1]
        index += 2
    return values


def _count(raw, default, limit):
    if raw is None:
        return default
    d.require(raw.isdigit() and 1 <= int(raw) <= limit, 'USAGE')
    return int(raw)


def _hours(raw, default):
    if raw is None:
        return default
    d.require(raw.isdigit() and 1 <= int(raw) <= m.MAX_LIFETIME // 3600, 'USAGE')
    return int(raw)


END_USAGE = ('usage: kw mission end --outcome COMPLETED|ABANDONED|INTEGRATED_OUTSIDE [--repo PATH] [--mission DIR]\n'
             '\nEnd a mission so that another can start on the same branch. Owner only, at a terminal. No record is\n'
             'deleted and nothing is accepted.\n')


def end_main(argv):
    try:
        values = _options(argv, ('--repo', '--mission', '--outcome'))
        d.require(values.get('--outcome') in END_OUTCOMES, 'USAGE')
        repo = d.safe_path(values.get('--repo', '.'))
        directory = values.get('--mission')
        directory = (current_directory(repo, _branch(repo)) if directory is None
                     else Path(os.path.abspath(os.path.expanduser(directory))))
        value = end_mission(repo, directory, values['--outcome'])
    except d.Rejected as error:
        if str(error) == 'USAGE':
            print(END_USAGE, file=sys.stderr)
        else:
            print(json.dumps(dict(phase='BLOCKED', reasons=[str(error)]), sort_keys=True))
        return 2
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt):
        print(json.dumps(dict(phase='UNKNOWN', reasons=['MISSION_UNREADABLE_OR_INTERRUPTED']), sort_keys=True))
        return 3
    print(json.dumps(dict(phase='ENDED', outcome=value['outcome'], mission=str(directory), unsettled=value['unsettled'],
                          note='Owner declaration only: not acceptance.'), sort_keys=True))
    return 0


def main(argv):
    for name in DROPPED_ENVIRONMENT:
        os.environ.pop(name, None)
    if argv[0] == 'end':
        return end_main(argv[1:])
    action, repo, directory, failure, facts = argv[0], None, None, None, None
    guided = False
    try:
        if action == 'prepare':
            values = _options(argv[1:], ('--repo', '--checkout', '--branch', '--start-sha', '--base',
                                         '--mission', '--provider'))
            d.require(values.get('--checkout') and values.get('--branch'), 'USAGE')
        elif action == 'grant':
            values = _options(argv[1:], ('--repo', '--mission', '--mission-text', '--base', '--approver', '--hours',
                                         '--attempts'), ('--allow', '--check'))
            d.require('--mission-text' in values and values['--allow'], 'USAGE')
            given = (values.get('--mission-text'), values['--allow'], values['--check'])
            facts = given + tuple(values.get(flag) for flag in ('--attempts', '--base', '--approver', '--hours')) \
                if all(given) else None
        elif action == 'reconcile':
            values = _options(argv[1:], ('--repo', '--mission', '--delivery', '--authorization', '--candidate'))
        elif action == 'resume':
            guided = '--guided' in argv[1:]
            if guided:
                values = _options(argv[1:], ('--repo', '--message', '--wait', '--mission-text', '--start-sha',
                                             '--checkout', '--branch', '--base', '--provider'),
                                  ('--allow', '--check', '--security-check', '--trunk-security-check',
                                   '--verify-command'),
                                  ('--guided', '--no-security-checks'))
                d.require(all(values.get(flag) for flag in ('--mission-text', '--start-sha', '--checkout',
                                                            '--branch', '--base', '--allow', '--check',
                                                            '--verify-command')), 'USAGE')
                if '--provider' in values:
                    from . import adapters
                    d.require(values['--provider'] in adapters.GUIDED_PROVIDERS, 'USAGE')
                d.require(all(d.text(value) for key in ('--security-check', '--trunk-security-check',
                                                        '--verify-command') for value in values[key]), 'USAGE')
                d.require(bool(values['--security-check']) != bool(values.get('--no-security-checks')), 'USAGE')
                d.require(values['--security-check'] or not values['--trunk-security-check'], 'USAGE')
            else:
                values = _options(argv[1:], ('--repo', '--mission', '--message', '--body', '--executor', '--wait',
                                             '--mission-text', '--attempts'), ('--allow', '--check'))
        else:
            d.require(action == 'accept', 'USAGE')
            values = _options(argv[1:], ('--repo', '--mission', '--approver', '--hours', '--wait'),
                              ('--security-check', '--trunk-security-check'), ('--retire-branch',))
        repo = d.safe_path(values.get('--repo', '.'))
        if action == 'prepare':
            result = prepare(repo, values['--checkout'], values['--branch'], start=values.get('--start-sha'),
                             base=values.get('--base'), directory=values.get('--mission'),
                             provider=values.get('--provider'))
            directory = Path(result['mission_dir'])
        elif guided:
            seconds = _count(values.get('--wait'), 900, MAX_WAIT)
            if values.get('--provider', 'codex') == 'copilot':
                _parse_verify_commands(values['--verify-command'])
            target = Path(values['--checkout']).expanduser().absolute()
            _require_launcher()
            _guided_checkout(repo, target, values['--start-sha'], values['--branch'], values['--base'])
            repo = target
            directory = values.get('--mission')
            if directory is None:
                directory = next_directory(repo, _branch(repo))
            directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
            result = _guided(repo, directory, values, seconds)
        else:
            directory = values.get('--mission')
            if directory is None:
                find = next_directory if action == 'grant' else current_directory
                directory = find(repo, _branch(repo))
            directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
            if action == 'grant':
                captured, directory = grant(repo, directory, values['--mission-text'], values['--allow'], values['--check'],
                                            values.get('--base'), values.get('--approver'), _hours(values.get('--hours'), 72),
                                            attempts=_count(values.get('--attempts'), 1, m.MAX_CANDIDATES))
                result = dict(phase='GATE_1_GRANTED', grant_sha256=captured['digest'], assurance=m.ASSURANCE, reasons=[],
                              next=command('resume', repo, directory) + " --message 'ONE LINE'")
            elif action == 'reconcile':
                result = reconcile_external(repo, directory, values['--delivery'], values['--authorization'],
                                            values['--candidate'])
            elif action == 'resume':
                given = (values.get('--mission-text'), values['--allow'], values['--check'])
                facts = given + (values.get('--attempts'),) if all(given) else None
                arguments = (values.get('--message'), values.get('--body', ''), values.get('--executor'))
                if '--wait' in values:
                    result = wait(repo, directory, _count(values['--wait'], None, MAX_WAIT), *arguments, facts=facts)
                else:
                    result = resume(repo, directory, *arguments)
            else:
                seconds = _count(values.get('--wait'), None, MAX_WAIT)
                accept(repo, directory, '--retire-branch' in values, values.get('--approver'),
                       _hours(values.get('--hours'), 24), security_checks=values['--security-check'],
                       trunk_security_checks=values['--trunk-security-check'])
                result = wait(repo, directory, seconds) if seconds else resume(repo, directory)
        phase = result['phase']
        code = 1 if phase in WAITING else 4 if phase == 'CI_FAILED' else 3 if phase == 'CI_UNKNOWN' \
            else 2 if phase == 'NEEDS_CANDIDATE' else 0
    except d.Rejected as error:
        reason = str(error)
        if reason == 'USAGE':
            print(USAGE, file=sys.stderr)
            return 2
        result = dict(phase='HANDOFF' if reason in HANDOFF else 'BLOCKED', reasons=[reason])
        code = 2
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt) as error:
        result, code = dict(phase='UNKNOWN', reasons=['MISSION_UNREADABLE_OR_INTERRUPTED']), 3
        failure = type(error).__name__  # the class only: messages may carry untrusted bytes
    over = {'MISSION_ENDED', 'MISSION_CLOSED', 'MISSION_AMBIGUOUS', 'MISSION_UNFINISHED', 'MISSION_INCOMPLETE'}
    if result['phase'] in ('HANDOFF', 'UNKNOWN', 'BLOCKED') and repo is not None and directory is not None \
            and not over & set(result['reasons']):  # repeating a command cannot help there
        if action == 'grant':
            unsafe = {'UNSAFE_PATH', 'JOURNAL_INSIDE_REPOSITORY', 'JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED',
                      'NATIVE_PRIVATE_JOURNAL_REQUIRED'}
            if facts and result['reasons'] == ['UNTRACKED_OUTSIDE_SCOPE']:
                result['next'], result['recovery'] = _untracked_recovery(repo, directory, facts)
            elif not (unsafe & set(result['reasons'])) and d.present(directory / 'grant.json'):
                result['next'] = command('resume', repo, directory)
            elif facts:
                target = directory
                if unsafe & set(result['reasons']):
                    with contextlib.suppress(d.Rejected):
                        target = default_directory(repo, _branch(repo))
                result['next'] = grant_command(repo, target, *facts)
        elif guided and result['reasons'] == ['LAUNCHER_NOT_IDENTIFIED']:
            if d.present(directory / 'grant.json'):  # no command is valid from here: state the prerequisite
                result['recovery'] = GUIDED_LAUNCHER_RECOVERY
        elif not guided or d.present(directory / 'context.json'):
            pending_accept = action == 'accept' or guided and result['reasons'] == ['APPROVAL_REQUIRED']
            again = 'accept' if pending_accept and not d.present(directory / 'acceptance.json') else 'resume'
            result['next'] = command(again, repo, directory)
            if guided and again == 'resume' and not d.present(directory / _names(1)[0]):
                result['next'] += ' --message ' + shlex.quote(values.get('--message', values['--mission-text']))
            if facts and result['reasons'] == ['GRANT_MISSING']:
                result['next'] = grant_command(repo, directory, *facts)
    print(render(result, directory, failure), file=sys.stderr, flush=True)
    print(json.dumps(dict(result, contract=LIFECYCLE_CONTRACT), sort_keys=True))
    return code
