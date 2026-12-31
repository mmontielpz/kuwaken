"""Bounded Gate 1 mission grants and the mission journal (docs/DELIVERY_EXECUTOR.md).

A grant replaces per-mutation prompts for delivery inside one captured envelope. It is never acceptance.
Capture through a terminal is POLICY_ONLY: a process running as the same user can write these files."""
import json
import os
from pathlib import Path
import sys
import time
import unicodedata

from . import delivery as d
from .native_git import REASON, Journal, clean
from . import safety

GRANT_CONTRACT = 'kuwaken-grant/1'
MISSION_JOURNAL_CONTRACT = 'kuwaken-mission-journal/1'
OPERATIONS = ('stage', 'commit', 'push', 'pull_request')
BACKEND, ASSURANCE = 'trusted-terminal', 'POLICY_ONLY'
NATIVE, NATIVE_WINDOW = 'claude-native', 900  # the adapter's backend; seconds a shown proposal stays valid
ASSURANCE_LEVELS = (ASSURANCE, 'TECHNICALLY_ENFORCED')
MAX_LIFETIME = 7 * 24 * 3600
# One initial candidate and one correction. The grant's attempt_limit may narrow this, never widen it.
MAX_CANDIDATES = 2
ENVELOPE = ('contract gate tier mission repository base_sha branch pr_base allowed_paths operations '
            'required_checks expires_at attempt_limit minimum_assurance')
CAPTURE = 'backend assurance approver captured_at mission_directory'
SOURCES = ('local-journal', 'local-git', 'remote-readback')
USAGE = ('usage: kw mission start|prepare|grant|resume|accept (see docs/DELIVERY_EXECUTOR.md)\n'
         '       kw mission start --mission-text TEXT --allow PATH ... --check CMD ... [--init-baseline]\n'
         '       kw mission grant --repo PATH --envelope FILE --mission DIR --approver NAME\n'
         '       kw mission status [--repo PATH] [--mission DIR]\n'
         '       kw mission handoff [--record] [--repo PATH] [--mission DIR]')


def mission_text(value):
    """The owner's objective, in any language. Every other grant string stays printable ASCII (`delivery.text`).

    Letters, marks, numbers, punctuation, symbols and spaces are accepted as written, never normalized. Control,
    line-separator, surrogate, private-use and unassigned code points are refused, as are format characters (they
    can reorder or hide what Gate 1 shows) except the two joiners that ordinary words and emoji need. Invisible
    letters and variation selectors are not format characters and are accepted."""
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and all(32 <= ord(c) < 127 if ord(c) < 128 else
                    unicodedata.category(c)[0] in 'LMNPS' or unicodedata.category(c) == 'Zs' or c in '\u200c\u200d'
                    for c in value))


def validate_envelope(value):
    d.keys(value, ENVELOPE)
    d.require(value['contract'] == GRANT_CONTRACT, 'GRANT_CONTRACT_UNSUPPORTED')
    d.require(value['gate'] == 'gate1' and value['tier'] == 'supervised', 'GRANT_GATE_MISMATCH')
    d.require(mission_text(value['mission'])
              and all(d.text(value[k]) for k in ('repository', 'branch', 'pr_base')), 'GRANT_INVALID')
    d.require(d.ref('refs/heads/' + value['branch']) and d.ref('refs/heads/' + value['pr_base']), 'GRANT_INVALID')
    d.require(d.oid(value['base_sha']), 'GRANT_INVALID')
    paths = value['allowed_paths']
    d.require(isinstance(paths, list) and paths
              and all(isinstance(p, str) and d.relative(p[:-1] if p.endswith('/') else p) for p in paths)
              and paths == sorted(set(paths)), 'GRANT_INVALID')
    operations = value['operations']
    # An empty list is a grant for work and verification only: every delivery operation then refuses it.
    d.require(isinstance(operations, list) and all(o in OPERATIONS for o in operations), 'OPERATION_NOT_GRANTABLE')
    d.require(len(operations) == len(set(operations)), 'GRANT_INVALID')
    local_only = ('push' not in operations and 'pull_request' not in operations)
    d.require(local_only or value['branch'] != value['pr_base'], 'GRANT_INVALID')
    checks = value['required_checks']
    d.require(isinstance(checks, list) and all(d.text(c) for c in checks)
              and checks == sorted(set(checks)), 'GRANT_INVALID')
    d.require(type(value['expires_at']) is int and type(value['attempt_limit']) is int
              and 1 <= value['attempt_limit'] <= 3, 'GRANT_INVALID')
    d.require(value['minimum_assurance'] in ASSURANCE_LEVELS, 'GRANT_INVALID')
    # Only the terminal backend exists, so a stronger requirement cannot be satisfied.
    d.require(value['minimum_assurance'] == ASSURANCE, 'ASSURANCE_UNAVAILABLE')


def require_backend(record, code):
    """The one place a recorded backend is read back: only a known backend's exact labels pass."""
    d.require(record['backend'] in (BACKEND, NATIVE) and record['assurance'] == ASSURANCE, code)


def require_fresh(proposed, clock):
    """A native proposal is valid only shortly after it was shown: the window is far inside any grant's lifetime."""
    d.require(type(proposed) is dict and type(proposed.get('captured_at')) is int, 'NATIVE_PROPOSAL_STALE')
    d.require(0 <= int(clock()) - proposed['captured_at'] <= NATIVE_WINDOW, 'NATIVE_PROPOSAL_STALE')


class MissionJournal(Journal):
    """The delivery journal's hash chain, lock and fsync with a separate contract and event set."""

    FIELDS = {
        'header': 'repository root contract',
        'grant': 'grant_sha256 backend assurance expires_at',
        'sealed': 'grant_sha256 plan_digest head_sha delivery_journal',
        'consume': 'grant_sha256 operation plan_digest candidate',
        'settled': 'grant_sha256 operation source value',
        'observed': 'grant_sha256 candidate pr_number ci',
        'stop': 'grant_sha256 reason',
    }

    def append(self, event, **fields):
        if event == 'header':
            fields['contract'] = MISSION_JOURNAL_CONTRACT
        return super().append(event, **fields)

    def _check(self, entry, status):
        event = entry['event']
        clean(entry)
        if event == 'header':
            d.require(entry['contract'] == MISSION_JOURNAL_CONTRACT and d.text(entry['repository'])
                      and d.text(entry['root']), 'JOURNAL_INVALID')
            return
        grant = entry['grant_sha256']
        if event == 'grant':
            d.require('grant' not in status, 'JOURNAL_INVALID')
            require_backend(entry, 'JOURNAL_INVALID')
            status['grant'] = grant
            return
        d.require(status.get('grant') == grant, 'JOURNAL_INVALID')
        if event == 'sealed':
            d.require('sealed' not in status and d.oid(entry['head_sha']), 'JOURNAL_INVALID')
            status['sealed'] = entry['plan_digest']
        elif event in ('consume', 'settled'):
            operation = entry['operation']
            d.require('sealed' in status and operation in OPERATIONS, 'JOURNAL_INVALID')
            if event == 'consume':
                d.require(operation not in status and entry['plan_digest'] == status['sealed']
                          and d.oid(entry['candidate']), 'JOURNAL_INVALID')
                status[operation] = 'consumed'
            else:
                d.require(status.get(operation) == 'consumed' and entry['source'] in SOURCES, 'JOURNAL_INVALID')
                status[operation] = 'settled'
        elif event == 'stop':
            d.require(REASON.fullmatch(entry['reason']) is not None, 'JOURNAL_INVALID')


def journal_name(attempt):
    """Each candidate attempt has its own journal under the same captured grant."""
    return 'mission.jsonl' if attempt == 1 else 'mission-%d.jsonl' % attempt


def latest_attempt(directory):
    attempt = 1
    while d.present(Path(directory) / journal_name(attempt + 1)):
        attempt += 1
    return attempt


def _paths(repo, directory):
    from .delivery_native import _private_journal

    directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
    return (directory, _private_journal(repo, str(directory / 'grant.json')),
            _private_journal(repo, str(directory / 'mission.jsonl')))


def require_terminal():
    d.require(sys.stdin.isatty(), 'NON_INTERACTIVE_APPROVAL_REQUIRED')


def confirm(prompt):
    """Both gates end here, after require_terminal(): a typed YES. Nothing can be passed in to stand for it."""
    print(prompt, end='', flush=True, file=sys.stderr)
    d.require(sys.stdin.readline().rstrip('\r\n') == 'YES', 'APPROVAL_REQUIRED')


def derive_grant(repo, envelope, directory, approver, clock, backend):
    """The complete grant for one backend, checked and digested, with nothing yet written."""
    repo = d.safe_path(repo)
    validate_envelope(envelope)
    directory, grant_path, journal_path = _paths(repo, directory)
    d.require(not d.present(grant_path) and not d.present(journal_path), 'GRANT_EXISTS')
    now = int(clock())
    d.require(now < envelope['expires_at'] <= now + MAX_LIFETIME, 'GRANT_EXPIRY_INVALID')
    d.require(d.text(approver), 'GRANT_INVALID')
    grant = dict(envelope, backend=backend, assurance=ASSURANCE, approver=approver, captured_at=now,
                 mission_directory=str(directory))
    clean({k: v for k, v in grant.items() if k != 'mission'})  # `mission` passed `mission_text` above
    grant['digest'] = d.digest(grant)
    return repo, grant, grant_path, journal_path


def _fsync_dir(directory):
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record_grant(repo, grant, grant_path, journal_path):
    """Persist grant.json + parent-dir fsync before appending the durable grant commit event to mission.jsonl.

    Ordered commit-marker protocol (not an atomic multi-file transaction): an interruption after grant.json
    creation and before the journal commit event leaves an uncommitted orphaned grant that Mission refuses
    fail-closed (GRANT_MISSING / GRANT_ALTERED).
    """
    fd = os.open(str(grant_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(d.canonical(grant) + b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    _fsync_dir(grant_path.parent)
    with MissionJournal(journal_path, grant['repository'], repo) as journal:
        journal.append('grant', grant_sha256=grant['digest'], backend=grant['backend'], assurance=ASSURANCE,
                       expires_at=grant['expires_at'])
    _fsync_dir(journal_path.parent)


def capture(repo, envelope, directory, approver, clock=time.time):
    """Show the complete grant and record it only after typed confirmation at a terminal."""
    repo, grant, grant_path, journal_path = derive_grant(repo, envelope, directory, approver, clock, BACKEND)
    require_terminal()
    print(json.dumps(grant, sort_keys=True, indent=2), file=sys.stderr)
    confirm('Assurance is POLICY_ONLY. This is Gate 1 for delivery only, not acceptance.\n'
            'Type YES to grant this mission envelope: ')
    record_grant(repo, grant, grant_path, journal_path)
    return grant


class Mission:
    """One captured grant and its journal, held under the journal's exclusive lock."""

    def __init__(self, repo, directory, clock=time.time, readonly=False):
        repo = d.safe_path(repo)
        directory, grant_path, journal_path = _paths(repo, directory)
        d.require(d.present(grant_path) and d.present(journal_path), 'GRANT_MISSING')
        info = d.safe_path(grant_path).lstat()
        d.require(info.st_nlink == 1 and not info.st_mode & 0o077, 'GRANT_UNSAFE')
        grant = d.load(grant_path)
        d.keys(grant, ENVELOPE + ' ' + CAPTURE + ' digest')
        d.require(grant['digest'] == d.digest({k: v for k, v in grant.items() if k != 'digest'}), 'GRANT_ALTERED')
        validate_envelope({k: grant[k] for k in ENVELOPE.split()})
        require_backend(grant, 'ASSURANCE_LABEL_UNPROVEN')
        d.require(grant['mission_directory'] == str(directory), 'GRANT_RELOCATED')
        self.grant, self.clock, self.repo, self.directory = grant, clock, repo, directory
        self.attempt = latest_attempt(directory)
        d.require(self.attempt <= self.candidate_limit(), 'GRANT_ATTEMPT_EXCEEDED')
        self.base, previous = grant['base_sha'], None
        for attempt in range(1, self.attempt + 1):
            if previous is not None:
                # A correction builds on the candidate its predecessor delivered, with nothing left open.
                try:
                    d.require(not self.unsettled() and self._events('observed'), 'CORRECTION_PRIOR_ATTEMPT_UNSETTLED')
                    self.base = self._events('observed')[-1]['candidate']
                finally:
                    self.close()
            path = _paths(repo, directory)[2].with_name(journal_name(attempt))
            self.journal = previous = MissionJournal(path, grant['repository'], repo, create=False, readonly=readonly)
            captured = self._events('grant')
            if len(captured) != 1 or captured[0]['grant_sha256'] != grant['digest']:
                self.close()
                raise d.Rejected('GRANT_ALTERED')

    def candidate_limit(self):
        return min(self.grant['attempt_limit'], MAX_CANDIDATES)

    def correctable(self):
        """Everything the journals must show before another candidate may be started."""
        self._live()
        d.require(self.attempt < self.candidate_limit(), 'GRANT_ATTEMPT_EXHAUSTED')
        d.require(self._events('sealed') and not self.unsettled() and self._events('observed'),
                  'CORRECTION_PRIOR_ATTEMPT_UNSETTLED')
        return self._events('observed')[-1]

    def start_correction(self):
        """Open the next attempt's journal. It starts empty: nothing of the earlier attempt carries over."""
        self.correctable()
        path = _paths(self.repo, self.directory)[2].with_name(journal_name(self.attempt + 1))
        d.require(not d.present(path), 'GRANT_EXISTS')
        with MissionJournal(path, self.grant['repository'], self.repo) as journal:
            journal.append('grant', grant_sha256=self.grant['digest'], backend=self.grant['backend'], assurance=ASSURANCE,
                           expires_at=self.grant['expires_at'])

    def close(self):
        self.journal.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _events(self, name):
        return [e for e in self.journal.entries[1:] if e['event'] == name]

    def _append(self, event, **fields):
        return self.journal.append(event, grant_sha256=self.grant['digest'], **fields)

    def _live(self):
        """Every use of authority passes here: a mission the owner ended, or that closed, has none left."""
        d.require(not d.present(self.directory / 'end.json'), 'MISSION_ENDED')
        d.require(not d.present(self.directory / 'closure-receipt.json'), 'MISSION_CLOSED')
        d.require(self.clock() < self.grant['expires_at'], 'GRANT_EXPIRED')

    def check_plan(self, plan, attempt, delivery_journal):
        """The sealed plan must be a subset of the captured envelope."""
        grant, request = self.grant, plan['request']
        d.require(request['repository'] == grant['repository'], 'GRANT_REPOSITORY_MISMATCH')
        d.require(request['base_sha'] == self.base, 'GRANT_BASE_MISMATCH')
        d.require(request['expected_branch'] == grant['branch']
                  and request['pull_request']['base'] == grant['pr_base'], 'GRANT_BRANCH_MISMATCH')
        for path in request['authorized_files']:
            d.require(any(path == allowed or (allowed.endswith('/') and path.startswith(allowed))
                          for allowed in grant['allowed_paths']), 'GRANT_PATH_OUTSIDE')
        needed = set(request['operations'])
        if 'commit' in needed:
            needed.add('stage')
        d.require(needed <= set(grant['operations']), 'OPERATION_NOT_GRANTED')
        d.require('pull_request' not in needed or request['pull_request']['draft'] is True, 'OPERATION_NOT_GRANTED')
        d.require(request['required_ci'] == grant['required_checks'], 'GRANT_CHECKS_MISMATCH')
        d.require(attempt <= grant['attempt_limit'], 'GRANT_ATTEMPT_EXCEEDED')
        sealed = self._events('sealed')
        if sealed:
            d.require(sealed[0]['plan_digest'] == plan['digest'], 'PLAN_CHANGED_AFTER_SEAL')
            d.require(sealed[0]['delivery_journal'] == str(delivery_journal), 'MISSION_JOURNAL_MISMATCH')
        else:
            self._live()

    def seal(self, plan, head, delivery_journal, untouched):
        """Bind the one plan of this mission while nothing has been mutated for it."""
        if self._events('sealed'):
            return
        self._live()
        d.require(untouched and head == plan['request']['base_sha'], 'PLAN_SEALED_AFTER_MUTATION')
        self._append('sealed', plan_digest=plan['digest'], head_sha=head, delivery_journal=str(delivery_journal))

    def unsettled(self):
        settled = {e['operation'] for e in self._events('settled')}
        return [e for e in self._events('consume') if e['operation'] not in settled]

    def settle(self, operation, source, value):
        self._append('settled', operation=operation, source=source, value=value)

    def consume(self, operation, plan_digest, candidate):
        """Spend the grant for one operation. Callers ask only when no durable attempt is recorded for it.

        An unsettled consumption of the same identity is therefore reused, never duplicated."""
        self._live()
        d.require(operation in self.grant['operations'], 'OPERATION_NOT_GRANTED')
        open_entries = self.unsettled()
        d.require(all(e['operation'] == operation for e in open_entries), 'MISSION_OUTCOME_UNRESOLVED')
        if operation in ('push', 'pull_request'):
            d.require(all(e['candidate'] == candidate for e in self._events('consume')
                          if e['operation'] in ('push', 'pull_request')), 'MISSION_CANDIDATE_CHANGED')
        if open_entries:
            entry = open_entries[0]
            d.require(entry['plan_digest'] == plan_digest and entry['candidate'] == candidate,
                      'MISSION_OPERATION_CONSUMED')
            return
        d.require(all(e['operation'] != operation for e in self._events('consume')), 'MISSION_OPERATION_CONSUMED')
        self._append('consume', operation=operation, plan_digest=plan_digest, candidate=candidate)

    def authorization(self, operation):
        """The adapter's authorization identity, only for an operation consumed and not yet settled."""
        if any(e['operation'] == operation for e in self.unsettled()):
            return 'grant-' + self.grant['digest'][:32]
        return False

    def observe(self, candidate, number, ci):
        value = dict(candidate=candidate, pr_number=number, ci=ci)
        previous = self._events('observed')
        if not previous or {k: previous[-1][k] for k in value} != value:
            self._append('observed', **value)

    def stop(self, reason):
        if REASON.fullmatch(reason):
            self._append('stop', reason=reason)

    def declarations(self):
        """What the journal says. None of it is a fresh remote fact."""
        keep = ('event', 'ts', 'operation', 'source', 'value', 'candidate', 'pr_number', 'ci', 'reason', 'plan_digest')
        return {'contract': MISSION_JOURNAL_CONTRACT, 'grant_sha256': self.grant['digest'],
                'assurance': self.grant['assurance'], 'expires_at': self.grant['expires_at'],
                'declared': [{k: e[k] for k in keep if k in e} for e in self.journal.entries[2:]],
                'unsettled': [e['operation'] for e in self.unsettled()],
                'remote': 'NOT_OBSERVED', 'acceptance': 'PENDING'}


def inspect_status(repo, directory, *, branch=None, head=None, clock=time.time):
    """Canonical read-only grant classification for `kw status` using `Mission(..., readonly=True)`.

    Returns None when no grant or mission journal exists (absent), else
    ('GRANT_RECORDED', None), ('GRANT_EXPIRED', 'GRANT_EXPIRED'), or ('GRANT_INVALID', <reason>).
    Never writes files and never invokes Git.
    """
    import stat

    raw = Path(os.path.abspath(os.path.expanduser(str(directory))))
    cur = Path(raw.anchor)
    for part in raw.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(str(cur))
        except FileNotFoundError:
            return None
        except OSError:
            return ('GRANT_INVALID', 'MISSION_DIRECTORY_UNSAFE')
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return ('GRANT_INVALID', 'MISSION_DIRECTORY_UNSAFE')

    has_grant = d.present(raw / 'grant.json')
    has_journal = d.present(raw / 'mission.jsonl')
    if not has_grant and not has_journal:
        return None
    try:
        resolved_repo = d.safe_path(repo)
        with Mission(resolved_repo, raw, clock=clock, readonly=True) as held:
            if branch is not None and held.grant['branch'] != branch:
                return ('GRANT_INVALID', 'GRANT_BRANCH_MISMATCH')
            if head is None:
                return ('GRANT_INVALID', 'GRANT_HEAD_UNBORN')
            if held.grant['repository'].startswith('local:') and held.grant['repository'] != 'local:' + str(resolved_repo):
                return ('GRANT_INVALID', 'GRANT_REPOSITORY_MISMATCH')
            try:
                held._live()
            except d.Rejected as exp_err:
                if str(exp_err) == 'GRANT_EXPIRED':
                    return ('GRANT_EXPIRED', 'GRANT_EXPIRED')
                return ('GRANT_INVALID', str(exp_err))
            return ('GRANT_RECORDED', None)
    except d.Rejected as exc:
        return ('GRANT_INVALID', str(exc))
    except (OSError, ValueError, TypeError, KeyError):
        return ('GRANT_INVALID', 'GRANT_UNREADABLE')


def _status_target(flags):
    """Explicit flags first, then the launched session's environment, then this branch's default directory."""
    from . import mission_run

    session_repo = os.environ.get('KUWAKEN_REPO') or ''
    repo = flags.get('--repo') or session_repo or '.'
    directory = flags.get('--mission')
    if directory is None and '--repo' not in flags:
        directory = os.environ.get('KUWAKEN_MISSION_DIR') or None
    if directory is None:
        resolved = d.safe_path(repo)
        directory = mission_run.current_directory(resolved, mission_run._branch(resolved))
    return repo, directory


def main(argv):
    if argv and argv[0] == 'end':
        from . import mission_run

        return mission_run.main(argv)
    if argv and argv[0] in ('resume', 'accept', 'reconcile') and argv[1:] not in (['-h'], ['--help']):
        code = safety.HEADLESS if '--guided' in argv else safety.DELIVERY
        print(json.dumps(dict(phase='BLOCKED', reasons=[code]), sort_keys=True))
        return 2
    if argv and argv[0] in ('start', 'handoff'):
        from . import check

        return (check.start_main if argv[0] == 'start' else check.handoff_main)(argv[1:])
    if argv and (argv[0] in ('prepare', 'resume', 'accept') or (argv[0] == 'grant' and '--envelope' not in argv)):
        from . import mission_run

        return mission_run.main(argv)
    try:
        if len(argv) == 9 and argv[0] == 'grant' and argv[1::2] == ['--repo', '--envelope', '--mission', '--approver']:
            from . import mission_run

            repo, envelope = d.safe_path(argv[2]), d.load(argv[4])
            with mission_run.slot_lock(repo):
                branch = envelope.get('branch') if isinstance(envelope, dict) else None
                if d.text(branch):
                    mission_run.require_startable(repo, branch, Path(os.path.abspath(os.path.expanduser(argv[6]))))
                grant = capture(argv[2], envelope, argv[6], argv[8])
            print(json.dumps({'contract': GRANT_CONTRACT, 'status': 'GRANTED', 'grant_sha256': grant['digest'],
                              'assurance': ASSURANCE, 'acceptance': 'PENDING'}, sort_keys=True))
            return 0
        flags = dict(zip(argv[1::2], argv[2::2]))
        if (argv and argv[0] == 'status' and len(argv) % 2 == 1 and set(flags) <= {'--repo', '--mission'}
                and len(flags) == len(argv) // 2):
            from . import check

            repo, directory = _status_target(flags)
            with Mission(repo, directory) as mission:
                report = mission.declarations()
            print(json.dumps(dict(report, **check.status_summary(directory)), sort_keys=True))
            return 0
        print(USAGE, file=sys.stderr)
        return 2
    except d.Rejected as error:
        code, status, reason = 2, 'BLOCKED', str(error)
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt):
        code, status, reason = 3, 'UNKNOWN', 'MISSION_UNREADABLE_OR_INTERRUPTED'
    print(json.dumps({'contract': GRANT_CONTRACT, 'status': status, 'reasons': [reason]}, sort_keys=True))
    return code
