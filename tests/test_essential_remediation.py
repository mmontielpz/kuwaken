"""I4 essential remediation: authorization at launch, durable acceptance, recovery and API identity.

Deterministic fixtures only: disposable repositories and hosted test doubles. Nothing here observes or
qualifies a live service."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_delivery_native_integration as fx  # noqa: E402
import test_mission_run as mt  # noqa: E402

from kuwaken import delivery_native as native  # noqa: E402
from kuwaken import mission as m  # noqa: E402
from kuwaken import mission_run as run  # noqa: E402
from kuwaken import native_git as ng  # noqa: E402

d = native.d
FAR = 10 ** 7


class AuthorizedDouble(mt.LifecycleDouble):
    """The lifecycle double whose push asks the adapter's authority first, as the real adapter does."""

    def _guarded_push(self, destination, ref, sha, expected, *rest):
        self._authorize()  # the real adapter asks inside run(), directly before it creates the push process
        return super()._guarded_push(destination, ref, sha, expected)


class Lifecycle(unittest.TestCase):
    """Borrow the lifecycle harness without collecting its cases a second time."""
    git = fx.NativeCLITests.git
    fresh = mt.LifecycleTests.fresh
    invoke, here, grant, delivered, accept, blocked = (
        mt.LifecycleTests.invoke, mt.LifecycleTests.here, mt.LifecycleTests.grant, mt.LifecycleTests.delivered,
        mt.LifecycleTests.accept, mt.LifecycleTests.blocked)

    def setUp(self):
        mt.LifecycleTests.setUp(self)
        self.host = AuthorizedDouble(self.repo, self.request)
        self.late = False
        real = run.Closure.__init__

        def bound(closure, repo, directory, clock=time.time):
            real(closure, repo, directory, clock=lambda: clock() + (FAR if self.late else 0))

        patcher = patch.object(run.Closure, '__init__', bound)
        patcher.start()
        self.addCleanup(patcher.stop)

    def late_after(self, owner, name, when=lambda *a, **k: True):
        """Time passes right after the named call returns: the grant has expired from then on."""
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            value = real(*args, **kwargs)
            if when(*args, **kwargs):
                self.late = True
            return value

        patcher = patch.object(owner, name, wrapper)
        patcher.start()
        self.addCleanup(patcher.stop)


class AuthorizationAtLaunchTests(Lifecycle):
    """I4-A: an expired grant prevents dispatch at the last application-controlled boundary."""

    def test_expiry_after_the_attempt_is_recorded_prevents_ready(self):
        self.delivered()
        before = list(self.host.mutations)
        self.late_after(run.ClosureJournal, 'append', lambda s, event, **f: event == 'begin' and f['step'] == 'ready')
        code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], before), result)

    def test_expiry_after_the_attempt_is_recorded_prevents_merge(self):
        self.delivered()
        self.late_after(run.ClosureJournal, 'append', lambda s, event, **f: event == 'begin' and f['step'] == 'merge')
        code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations),
                         (['GRANT_EXPIRED'], ['push', 'create', 'ready']), result)

    def test_expiry_while_the_guard_runs_records_no_attempt(self):
        self.delivered()
        self.in_step = False
        real = run.Closure.step

        def step(closure, *args, **kwargs):
            self.in_step = True
            try:
                return real(closure, *args, **kwargs)
            finally:
                self.in_step = False

        patcher = patch.object(run.Closure, 'step', step)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.late_after(run, '_acceptable', lambda remote, request, accepted, draft, *r: self.in_step and draft is True)
        code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], ['push', 'create']), result)
        with run.ClosureJournal(self.directory / 'closure.jsonl', self.request['repository'], self.repo,
                                create=False) as journal:
            self.assertEqual([e['event'] for e in journal.entries[1:]].count('begin'), 0)

    def test_a_refused_launch_is_never_dispatched_later(self):
        self.delivered()
        self.late_after(run.ClosureJournal, 'append', lambda s, event, **f: event == 'begin' and f['step'] == 'ready')
        self.accept()
        self.late = False
        before = list(self.host.mutations)
        code, result, _ = self.here('resume')
        self.assertEqual((result['reasons'], self.host.mutations), (['CLOSURE_OUTCOME_UNRESOLVED'], before), result)

    def test_valid_authorization_preserves_the_supported_operations(self):
        self.delivered()
        code, result, _ = self.accept()
        self.assertEqual((code, result['phase'], self.host.mutations), (0, 'CLOSED', mt.CLOSURE_MUTATIONS), result)

    def test_delivery_binds_the_adapter_to_the_grant_and_push_asks_it(self):
        self.grant()
        real = m.Mission.consume

        def consume(held, *args):
            value = real(held, *args)
            if args[0] == 'push':
                held.clock = lambda: held.grant['expires_at'] + 1  # the grant lapses after it was spent
            return value

        with patch.object(m.Mission, 'consume', consume):
            code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual(result['reasons'], ['REMOTE_OUTCOME_AMBIGUOUS'], result)  # the executor cannot know
        self.assertEqual(self.host.mutations, [])

    def test_delivery_creation_of_the_pull_request_asks_the_adapter(self):
        self.grant()
        real = m.Mission.consume

        def consume(held, *args):
            value = real(held, *args)
            if args[0] == 'pull_request':
                held.clock = lambda: held.grant['expires_at'] + 1
            return value

        with patch.object(m.Mission, 'consume', consume):
            code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual(result['reasons'], ['REMOTE_OUTCOME_AMBIGUOUS'], result)
        self.assertEqual(self.host.mutations, ['push'])


class RealAdapterLaunchTests(unittest.TestCase):
    """The real adapter asks its authority immediately before creating any mutating process."""
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(self.repo, self.request, self.private)
        self.calls, self.asked, self.frames = [], [], []
        self.remote.authority = self.authority
        self.remote.check_base = lambda sha: None
        self.remote.ref = lambda *a: self.sha
        self.remote.find_pr = lambda identity: None
        self.remote.check_hooks = lambda: None
        self.sha = 'a' * 40
        self.expired = False

    def authority(self):
        # the only caller may be run(): after every argument is prepared, directly before the process is created
        self.frames.append(sys._getframe(2).f_code.co_name)
        self.asked.append(len(self.calls))
        if self.expired:
            raise d.Rejected('GRANT_EXPIRED')

    def fake_run(self, argv, **kwargs):
        self.calls.append([str(a) for a in argv])
        return subprocess.CompletedProcess(argv, 0, b'', b'')

    def launch(self, action):
        with patch('kuwaken.delivery_native.subprocess.run', self.fake_run):
            if action == 'ready':
                self.remote.mark_ready(7)
            elif action == 'merge':
                self.remote.merge(7, self.sha)
            elif action == 'create':
                self.remote.create_pr(self.remote.identity(self.sha))
            elif action == 'push':
                self.remote._guarded_push(self.remote.destination, self.remote.ref_name, self.sha, None)
            else:
                self.remote.delete_ref(self.sha)

    MUTATING = {'ready': ('pr', 'ready'), 'merge': ('pr', 'merge'), 'create': ('pr', 'create'),
                'push': ('push',), 'delete': ('push',)}

    def mutating(self, action):
        words = self.MUTATING[action]
        return [c for c in self.calls if all(w in c for w in words)]

    def test_each_launch_asks_authority_first_and_expiry_creates_no_process(self):
        for action in self.MUTATING:
            for expired in (False, True):
                self.calls.clear()
                self.asked.clear()
                self.expired = expired
                with self.subTest(action=action, expired=expired):
                    if expired:
                        with self.assertRaisesRegex(d.Rejected, '^GRANT_EXPIRED$'):
                            self.launch(action)
                        self.assertEqual(self.mutating(action), [])
                    else:
                        self.launch(action)
                        self.assertEqual(len(self.mutating(action)), 1)
                        # asked after everything that preceded it and before the mutating process
                        index = self.calls.index(self.mutating(action)[0])
                        self.assertIn(index, self.asked)
                        self.assertEqual(set(self.frames), {'run'}, 'asked from the launch boundary only')


class AcceptancePublicationTests(Lifecycle):
    """I4-B: serialized, ordered, durable acceptance; no false acceptance from an interrupted publication."""

    def test_a_concurrent_publisher_is_refused_and_nothing_is_published(self):
        self.delivered()
        fd = os.open(str(self.directory), os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = list(self.host.mutations)
        code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['ACCEPTANCE_LOCKED'], before), result)
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_an_fsync_failure_at_any_point_never_leaves_a_usable_unsynced_record(self):
        failed_at, step = [], 0
        while True:
            step += 1
            self.fresh()
            self.delivered()
            seen = {'n': 0, 'path': None}
            real = os.fsync

            def flaky(fd, seen=seen, real=real, step=step):
                seen['n'] += 1
                if seen['n'] == step:
                    seen['path'] = os.readlink('/proc/self/fd/%d' % fd)
                    raise OSError(5, 'injected')
                return real(fd)

            with patch.object(os, 'fsync', flaky):
                code, result, _ = self.accept()
            if seen['path'] is None:
                break  # every durability point was exercised
            with self.subTest(step=step, failed=seen['path'].rsplit('/', 1)[-1]):
                record, journal = self.directory / 'acceptance.json', self.directory / 'closure.jsonl'
                self.assertNotEqual(result.get('phase'), 'CLOSED')
                if seen['path'].endswith('acceptance.json') and '.pending-' in seen['path'] or (
                        seen['path'].endswith('/acceptance.json') and not record.exists()):
                    self.assertFalse(record.exists(), 'a record whose own sync failed must not be usable')
                if record.exists():
                    self.assertTrue(journal.exists(), 'a record is published only after its journal')
                    with run.ClosureJournal(journal, self.request['repository'], self.repo, create=False) as held:
                        self.assertEqual([e['event'] for e in held.entries[1:2]], ['accept'])
                begun = 0
                if journal.exists():
                    with run.ClosureJournal(journal, self.request['repository'], self.repo, create=False) as held:
                        begun = [e['event'] for e in held.entries].count('begin')
                self.assertLessEqual(len(self.host.mutations) - 2, begun, 'no dispatch without a recorded attempt')
            failed_at.append(seen['path'])
        self.assertGreaterEqual(len(failed_at), 4)

    def test_admission_does_not_dispatch_when_names_cannot_be_made_durable(self):
        self.delivered()
        real_init, real_sync = run.Closure.__init__, os.fsync

        def armed(closure, *args, **kwargs):
            def failing(fd):
                if os.path.isdir('/proc/self/fd/%d' % fd):
                    raise OSError(5, 'injected')
                return real_sync(fd)
            with patch.object(os, 'fsync', failing):
                return real_init(closure, *args, **kwargs)

        with patch.object(run.Closure, '__init__', armed):
            code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['ACCEPTANCE_DURABILITY_UNKNOWN'],
                                                                     ['push', 'create']), result)

    def test_publication_order_is_content_then_journal_then_record_each_synced(self):
        self.delivered()
        order = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            order.append('sync:' + os.readlink('/proc/self/fd/%d' % fd).rsplit('/', 1)[-1])
            return real_fsync(fd)

        def replace(source, target, *a, **k):
            order.append('rename:' + Path(str(target)).name)
            return real_replace(source, target, *a, **k)

        with patch.object(os, 'fsync', fsync), patch.object(os, 'replace', replace), \
                patch.object(run.Closure, '__init__', side_effect=d.Rejected('STOP_AFTER_PUBLICATION')):
            self.accept()  # publication only: admission's own syncs must not satisfy the order below
        first = order.index('rename:closure.jsonl')
        record = order.index('rename:acceptance.json')
        self.assertLess(order.index('sync:.pending-acceptance.json'), first)
        self.assertLess(order.index('sync:.pending-closure.jsonl'), first)
        self.assertLess(first, record)
        self.assertIn('sync:' + self.directory.name, order[first:record], 'the journal name must be synced first')
        self.assertIn('sync:' + self.directory.name, order[record:], 'the record name must be synced after it')

    def test_admission_syncs_both_records_and_the_names_before_any_dispatch(self):
        self.delivered()
        seen = []
        real_fsync, real_done = os.fsync, run.ClosureJournal.append

        def fsync(fd):
            seen.append(os.readlink('/proc/self/fd/%d' % fd).rsplit('/', 1)[-1])
            return real_fsync(fd)

        def append(journal, event, **fields):
            if event == 'begin':
                self.assertIn('acceptance.json', seen)
                self.assertEqual(seen.count('closure.jsonl') >= 1, True)
                self.assertIn(self.directory.name, seen)
            return real_done(journal, event, **fields)

        with patch.object(os, 'fsync', fsync), patch.object(run.ClosureJournal, 'append', append):
            self.assertEqual(self.accept()[1]['phase'], 'CLOSED')

    def test_a_journal_bound_to_another_candidate_is_refused(self):
        self.delivered()
        with patch.object(run.os, 'replace', mt._interrupted_record):
            self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        pending = json.loads((self.directory / '.pending-acceptance.json').read_bytes())
        (self.directory / 'closure.jsonl').unlink()
        with run.ClosureJournal(self.directory / 'closure.jsonl', self.request['repository'], self.repo) as forged:
            forged.append('accept', grant_sha256=pending['digest'], candidate='f' * 40)
        os.replace(str(self.directory / '.pending-acceptance.json'), str(self.directory / 'acceptance.json'))
        before = list(self.host.mutations)
        code, result, _ = self.here('resume')
        self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_ALTERED'], before), result)

    def test_the_receipt_is_synced_before_closure_relies_on_it(self):
        self.delivered()
        order = []
        real_fsync, real_done = os.fsync, run.Closure._done

        def spy(fd):
            order.append('sync:' + os.readlink('/proc/self/fd/%d' % fd).rsplit('/', 1)[-1])
            return real_fsync(fd)

        def done(closure, step, value=None):
            order.append('done:' + step)
            return real_done(closure, step, value)

        with patch.object(os, 'fsync', spy), patch.object(run.Closure, '_done', done):
            self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        receipt = [i for i, e in enumerate(order) if e.startswith('sync:') and 'receipt' in e]
        self.assertTrue(receipt)
        done = order.index('done:receipt')
        self.assertLess(receipt[-1], done)
        self.assertIn('sync:' + self.directory.name, order[receipt[-1]:done], 'the receipt name must be synced too')

    def test_closure_admission_honors_the_publication_lock(self):
        self.delivered()
        with patch.object(run.Closure, '__init__', side_effect=d.Rejected('STOP_AFTER_PUBLICATION')):
            self.accept()
        fd = os.open(str(self.directory), os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = list(self.host.mutations)
        code, result, _ = self.here('resume')
        self.assertEqual((result['reasons'], self.host.mutations), (['ACCEPTANCE_LOCKED'], before), result)

    def test_a_failed_buffered_write_of_the_record_publishes_nothing(self):
        self.delivered()
        real = os.fdopen

        class Failing:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.stream.close()

            def write(self, data):
                return self.stream.write(data)

            def flush(self):
                raise OSError(28, 'injected')

            def fileno(self):
                return self.stream.fileno()

        with patch.object(os, 'fdopen', lambda fd, mode='r', *a, **k: (Failing if mode.startswith('w') else (lambda s: s))(
                real(fd, mode, *a, **k))):
            code, result, _ = self.accept()
        self.assertEqual((result['phase'], (self.directory / 'acceptance.json').exists(),
                          (self.directory / 'closure.jsonl').exists()), ('UNKNOWN', False, False), result)
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')

    def sweep(self, after):
        """Interrupt the nth sync or rename, before it happens or right after it has happened."""
        step = 0
        while True:
            step += 1
            self.fresh()
            self.delivered()
            seen = {'n': 0, 'hit': False}

            def counted(real, seen=seen, step=step):
                def wrapper(*args, **kwargs):
                    seen['n'] += 1
                    hit = seen['n'] == step
                    if hit and not after:
                        seen['hit'] = True
                        raise KeyboardInterrupt
                    value = real(*args, **kwargs)
                    if hit:
                        seen['hit'] = True
                        raise KeyboardInterrupt  # the effect is durable; the process stops before it can say so
                    return value
                return wrapper

            with patch.object(os, 'fsync', counted(os.fsync)), patch.object(os, 'replace', counted(os.replace)), \
                    patch.object(run.Closure, '__init__', side_effect=d.Rejected('STOP_AFTER_PUBLICATION')):
                code, result, _ = self.accept()  # the publication window only; closure interruptions are tested apart
            if not seen['hit']:
                break
            with self.subTest(step=step, after=after):
                self.assertNotEqual(result['phase'], 'CLOSED')
                if (self.directory / 'acceptance.json').exists():  # published: closure resumes, never twice
                    self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
                else:  # never published, an orphaned journal may remain: a clean capture must succeed
                    self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
                self.assertEqual(self.host.mutations, mt.CLOSURE_MUTATIONS)
        self.assertGreater(step, 6)

    def test_interrupting_every_publication_step_leaves_no_unrecoverable_state(self):
        self.sweep(after=False)

    def test_interrupting_right_after_every_publication_step_leaves_no_unrecoverable_state(self):
        self.sweep(after=True)

    def test_a_partial_buffered_write_beside_an_orphaned_journal_publishes_nothing(self):
        self.delivered()
        with patch.object(run.os, 'replace', mt._interrupted_record):  # journal published, record never is
            self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        orphan = (self.directory / 'closure.jsonl').read_bytes()
        self.assertFalse((self.directory / 'acceptance.json').exists())
        real = os.fdopen

        class Partial:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.stream.close()

            def write(self, data):
                self.stream.write(data[:len(data) // 2])  # only the first half reaches the file
                self.stream.flush()
                raise OSError(28, 'injected')

            def flush(self):
                self.stream.flush()

            def fileno(self):
                return self.stream.fileno()

        with patch.object(os, 'fdopen', lambda fd, mode='r', *a, **k: (Partial if mode.startswith('w') else (
                lambda s: s))(real(fd, mode, *a, **k))):
            result = self.accept()[1]
        self.assertEqual((result['phase'], (self.directory / 'acceptance.json').exists()), ('UNKNOWN', False), result)
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')  # the orphan is archived, never reused or overwritten
        self.assertIn(orphan, [p.read_bytes() for p in self.directory.glob('closure.interrupted-*.jsonl')])
        self.assertEqual(self.host.mutations, mt.CLOSURE_MUTATIONS)

    def test_a_failed_journal_write_forbids_every_further_append(self):
        self.delivered()
        failed = {'on': False}
        real = run.ClosureJournal.append

        def append(journal, event, **fields):
            if event == 'done' and fields.get('step') == 'merge' and not failed['on']:
                failed['on'] = True
                with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
                    return real(journal, event, **fields)
            return real(journal, event, **fields)

        sizes = []
        with patch.object(run.ClosureJournal, 'append', append):
            code, result, _ = self.accept()
            path = self.directory / 'closure.jsonl'
            sizes.append(len(path.read_bytes().splitlines()))
        self.assertTrue(failed['on'])
        self.assertEqual((result['phase'], result['reasons']), ('UNKNOWN', ['MISSION_UNREADABLE_OR_INTERRUPTED']),
                         'the original failure surfaces; the journal refusal must not mask it')
        text = [json.loads(line)['event'] for line in path.read_bytes().splitlines()]
        # the failed append may have reached the file, but nothing was written after it
        self.assertEqual(text[-1], 'done')
        self.assertEqual(self.host.mutations, ['push', 'create', 'ready', 'merge'])

    def test_a_journal_that_failed_to_append_refuses_the_next_append(self):
        path = Path(self.tmp.name) / 'private' / 'j.jsonl'
        with run.ClosureJournal(path, self.request['repository'], self.repo) as journal:
            with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
                with self.assertRaises(OSError):
                    journal.append('accept', grant_sha256='a' * 64, candidate='b' * 40)
            lines = path.read_bytes().count(b'\n')
            with self.assertRaisesRegex(d.Rejected, '^JOURNAL_APPEND_FAILED$'):
                journal.append('stop', grant_sha256='a' * 64, reason='X_Y')
            self.assertEqual(path.read_bytes().count(b'\n'), lines)

    def test_an_archived_interrupted_journal_is_never_overwritten(self):
        self.delivered()
        real, frozen, kept = run.accept, int(time.time()), []

        def same_second(*args, **kwargs):
            return real(*args, clock=lambda: frozen, **kwargs)

        with patch.object(run, 'accept', same_second):
            for _ in range(2):  # two captures interrupted within one second, then a completed one
                with patch.object(run.os, 'replace', mt._interrupted_record):
                    self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
                kept.append((self.directory / 'closure.jsonl').read_bytes())
            self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        archives = sorted(self.directory.glob('closure.interrupted-*.jsonl'))
        self.assertEqual(len(archives), 2, 'each interrupted journal is archived under its own name')
        self.assertEqual(sorted(p.read_bytes() for p in archives), sorted(kept))

    def test_an_interrupted_append_cannot_fork_the_journal(self):
        path = Path(self.tmp.name) / 'private' / 'j.jsonl'
        real = os.fsync
        with run.ClosureJournal(path, self.request['repository'], self.repo) as journal:
            def interrupted(fd):
                real(fd)
                raise KeyboardInterrupt  # the entry is durable; the process is stopped before it can say so
            with patch.object(os, 'fsync', interrupted):
                with self.assertRaises(KeyboardInterrupt):
                    journal.append('accept', grant_sha256='a' * 64, candidate='b' * 40)
            with self.assertRaisesRegex(d.Rejected, '^JOURNAL_APPEND_FAILED$'):
                journal.append('stop', grant_sha256='a' * 64, reason='X_Y')
        with run.ClosureJournal(path, self.request['repository'], self.repo, create=False) as again:
            self.assertEqual([e['event'] for e in again.entries], ['header', 'accept'])

    def test_an_interrupt_between_the_durable_write_and_the_bookkeeping_cannot_fork_the_journal(self):
        path = Path(self.tmp.name) / 'private' / 'j.jsonl'

        class Interrupting(list):
            armed = False

            def append(self, value):
                if self.armed:
                    self.armed = False
                    raise KeyboardInterrupt
                super().append(value)

        with run.ClosureJournal(path, self.request['repository'], self.repo) as journal:
            journal.entries = Interrupting(journal.entries)
            journal.entries.armed = True
            with self.assertRaises(KeyboardInterrupt):
                journal.append('accept', grant_sha256='a' * 64, candidate='b' * 40)
            with self.assertRaisesRegex(d.Rejected, '^JOURNAL_APPEND_FAILED$'):
                journal.append('stop', grant_sha256='a' * 64, reason='X_Y')
        with run.ClosureJournal(path, self.request['repository'], self.repo, create=False) as again:
            self.assertEqual([e['event'] for e in again.entries], ['header', 'accept'])

    def test_closure_interrupted_after_a_durable_entry_leaves_a_loadable_journal(self):
        self.delivered()
        real_append, real_fsync = run.ClosureJournal.append, os.fsync
        armed = {'on': False}

        def append(journal, event, **fields):
            if event == 'begin' and fields.get('step') == 'ready':
                armed['on'] = True
            return real_append(journal, event, **fields)

        def fsync(fd):
            real_fsync(fd)
            if armed['on']:
                armed['on'] = False
                raise KeyboardInterrupt

        with patch.object(run.ClosureJournal, 'append', append), patch.object(os, 'fsync', fsync):
            self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        with run.ClosureJournal(self.directory / 'closure.jsonl', self.request['repository'], self.repo,
                                create=False) as held:
            self.assertEqual([e['event'] for e in held.entries][-1], 'begin')
        self.assertNotIn('ready', self.host.mutations)


class RecoveryTests(Lifecycle):
    """I4-C: an attempt whose effect is unknown is reconciled by observation, never redispatched blindly."""

    def test_an_interrupted_attempt_resolves_by_observation_without_a_second_dispatch(self):
        self.delivered()
        self.host.crash = ('after', 'merge')
        self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        self.host.crash = None
        before = list(self.host.mutations)
        code, result, _ = self.here('resume')
        self.assertEqual((result['phase'], self.host.mutations), ('CLOSED', before), result)

    def test_an_indeterminate_observation_stops_safely(self):
        self.delivered()
        self.host.crash = ('after', 'ready')
        self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        self.host.crash = None
        before = list(self.host.mutations)
        with patch.object(self.host, 'pr_state', side_effect=d.Rejected('GH_RESPONSE_INVALID')):
            code, result, _ = self.here('resume')
        self.assertEqual((result['reasons'], self.host.mutations), (['GH_RESPONSE_INVALID'], before), result)
        self.assertNotEqual(result['phase'], 'CLOSED')


class ExactIdentityTests(Lifecycle):
    """I4-D: candidate, base and trunk are verified against the explicitly bound repository API."""

    def test_closure_reads_no_ref_through_git_transport(self):
        self.delivered()
        self.host.no_ref_reads = True
        code, result, _ = self.accept()
        self.assertEqual((code, result['phase']), (0, 'CLOSED'), result)

    def test_checks_observed_for_a_head_that_moved_cannot_credit_the_candidate(self):
        self.delivered()
        before = list(self.host.mutations)
        real = self.host.ci

        def moved(sha):
            value = real(sha)
            self.host.pr['headRefOid'] = 'f' * 40  # the pull request head moves while its checks are read
            return value

        with patch.object(self.host, 'ci', moved):
            code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['REMOTE_HEAD_CHANGED'], before), result)

    def test_a_moved_base_or_changed_head_cannot_pass(self):
        for field, reason, value in (('base', 'REMOTE_BASE_MOVED', 'c' * 40), ('head', 'REMOTE_HEAD_CHANGED', 'd' * 40)):
            with self.subTest(field=field):
                self.fresh()
                self.delivered()
                before = list(self.host.mutations)
                api = (lambda name, tip, f=field, v=value: {'ref': 'refs/' + name, 'object': {
                    'type': 'commit', 'sha': v if name == ('heads/master' if f == 'base' else 'heads/' + self.host.head)
                    else tip}})
                self.host.ref_answer = api
                code, result, _ = self.accept()
                self.assertEqual((result['reasons'], self.host.mutations), ([reason], before), result)

    def test_an_ambiguous_or_incomplete_ref_answer_is_never_success(self):
        wrong = {'ref': 'refs/heads/other', 'object': {'type': 'commit', 'sha': 'a' * 40}}
        answers = {
            'other branch': lambda n, t: wrong,
            'not a commit': lambda n, t: {'ref': 'refs/' + n, 'object': {'type': 'tag', 'sha': t}},
            'short sha': lambda n, t: {'ref': 'refs/' + n, 'object': {'type': 'commit', 'sha': t[:12]}},
            'missing object': lambda n, t: {'ref': 'refs/' + n},
            'list instead of object': lambda n, t: [{'ref': 'refs/' + n, 'object': {'type': 'commit', 'sha': t}}],
            'missing sha': lambda n, t: {'ref': 'refs/' + n, 'object': {'type': 'commit'}},
        }
        for label, api in answers.items():
            with self.subTest(label):
                self.fresh()
                self.delivered()
                before = list(self.host.mutations)
                self.host.ref_answer = api
                code, result, _ = self.accept()
                self.assertEqual(self.host.mutations, before, result)
                self.assertNotEqual(result['phase'], 'CLOSED')

    def test_an_unavailable_api_fails_closed(self):
        self.delivered()
        before = list(self.host.mutations)

        def down(name, tip):
            raise d.Rejected('NATIVE_COMMAND_FAILED')

        self.host.ref_answer = down
        code, result, _ = self.accept()
        self.assertEqual((result['reasons'], self.host.mutations), (['NATIVE_COMMAND_FAILED'], before), result)


class ContainmentTests(unittest.TestCase):
    """Containment is proven from the compared commits themselves, never inferred."""
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(self.repo, self.request, self.private)
        self.sha, self.tip = 'a' * 40, 'b' * 40

    def contains(self, ref_answer, compare_answer):
        def api(path):
            if path.startswith('git/ref/'):
                return ref_answer
            return compare_answer
        with patch.object(self.remote, 'api', api):
            return self.remote.contains(self.sha, 'master')

    def ref(self, **over):
        value = {'ref': 'refs/heads/master', 'object': {'type': 'commit', 'sha': self.tip}}
        if 'sha' in over:
            value['object']['sha'] = over.pop('sha')
        value.update(over)
        return value

    def compare(self, status, base=None, merge_base=None, ahead=1, behind=0):
        return {'status': status, 'base_commit': {'sha': base or self.sha},
                'merge_base_commit': {'sha': merge_base or self.sha}, 'ahead_by': ahead, 'behind_by': behind}

    def test_only_a_consistent_ahead_or_identical_comparison_proves_containment(self):
        self.tip = 'b' * 40
        self.assertTrue(self.contains(self.ref(), self.compare('ahead')))
        self.tip = self.sha
        self.assertTrue(self.contains(self.ref(sha=self.sha), self.compare('identical', ahead=0)))
        self.tip = 'b' * 40
        self.assertFalse(self.contains(self.ref(), self.compare('behind', merge_base='c' * 40, ahead=0, behind=2)))
        self.assertFalse(self.contains(self.ref(), self.compare('diverged', merge_base='c' * 40, ahead=1, behind=2)))

    def test_contradictory_comparisons_are_rejected(self):
        self.tip = 'b' * 40  # a different commit than the one asked about
        for compare in (self.compare('identical', ahead=0),  # a different tip is not identical
                        self.compare('ahead', merge_base='c' * 40),
                        self.compare('ahead', merge_base=self.tip),
                        self.compare('ahead', base='c' * 40),  # the comparison started somewhere else
                        self.compare('ahead', ahead=0, behind=2),  # nothing ahead, and behind
                        self.compare('ahead', ahead=1, behind=2),
                        self.compare('ahead', ahead=-1),
                        dict(self.compare('ahead'), ahead_by='1'),
                        {k: v for k, v in self.compare('ahead').items() if k != 'base_commit'},
                        {k: v for k, v in self.compare('ahead').items() if k != 'behind_by'}):
            with self.subTest(compare=compare):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    self.contains(self.ref(), compare)
        self.tip = self.sha  # the same commit cannot be strictly ahead of itself
        with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
            self.contains(self.ref(), self.compare('ahead'))

    def test_malformed_comparisons_and_refs_are_rejected_not_false(self):
        for compare in ({}, {'status': 'ahead'}, dict(self.compare('ahead'), merge_base_commit='x'),
                        dict(self.compare('ahead'), status=5), self.compare('unheard-of'), []):
            with self.subTest(compare=compare):
                with self.assertRaises(d.Rejected):
                    self.contains(self.ref(), compare)
        with self.assertRaises(d.Rejected):
            self.contains(self.ref(ref='refs/heads/main'), self.compare('ahead'))


class CheckRowIdentityTests(unittest.TestCase):
    """A passing row proves nothing about a commit unless the row names that commit."""
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(self.repo, self.request, self.private)
        self.sha = 'a' * 40

    def answer(self, head):
        rows = [{'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': head}]
        return {'total_count': 1, 'check_runs': rows}

    def test_rows_for_another_commit_are_refused_by_both_readers(self):
        for reader in (lambda: self.remote.commit_checks(self.sha, ['ci-gate']),
                       lambda: self.remote.commit_checks(self.sha, ['ci-gate'], 'TRUNK_CHECK_AMBIGUOUS')):
            with patch.object(self.remote, 'api', lambda path: self.answer('b' * 40)):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    reader()
            with patch.object(self.remote, 'api', lambda path: self.answer(self.sha)):
                self.assertEqual(reader(), {'ci-gate': 'pass'})
            with patch.object(self.remote, 'api', lambda path: {'total_count': 1, 'check_runs': [
                    {'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success'}]}):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    reader()


class CandidateCheckEvidenceTests(Lifecycle):
    """Required checks are evidence only when read for the exact candidate commit, once per required name."""

    A, B = None, 'b' * 40

    def reads(self):
        paths = []
        real = self.host.api

        def spy(path):
            paths.append(path)
            return real(path)

        patcher = patch.object(self.host, 'api', spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return paths

    def test_a_pull_request_head_going_a_b_a_cannot_borrow_the_checks_of_b(self):
        self.delivered()
        a = self.host.remote_head
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]  # A is not finished
        self.host.foreign = {'ci-gate': ('completed', 'success')}  # B passed
        self.host.pr_checks_head = self.B  # what a `gh pr checks` summary would report while the head is at B
        paths = self.reads()
        self.blocked('REQUIRED_CHECKS_PENDING', 'accept')
        runs = [p for p in paths if '/check-runs' in p or p.startswith('commits/')]
        self.assertTrue(runs and all(('commits/' + a + '/') in p for p in runs), runs)

    def test_valid_exact_candidate_evidence_is_accepted(self):
        self.delivered()
        self.host.foreign = {'ci-gate': ('completed', 'failure')}  # another commit failing changes nothing
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')

    def test_missing_unfinished_unsuccessful_or_mismatched_evidence_is_never_a_pass(self):
        self.delivered()
        a = self.host.remote_head
        cases = (('missing', b"no required checks reported on the 'feature/test' branch\n", 'REQUIRED_CHECKS_PENDING'),
                 ('unfinished', [{'name': 'ci-gate', 'bucket': 'pending'}], 'REQUIRED_CHECKS_PENDING'),
                 ('unsuccessful', [{'name': 'ci-gate', 'bucket': 'fail'}], 'REQUIRED_CHECKS_FAILED'),
                 ('unreadable', b'authorization unavailable\n', 'REQUIRED_CHECKS_UNKNOWN'))
        for name, rows, reason in cases:
            with self.subTest(name):
                self.host.ci_rows = rows
                self.blocked(reason, 'accept')
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        real = self.host.check_runs
        with patch.object(self.host, 'check_runs', lambda sha: [dict(r, head_sha=self.B) for r in real(sha)]):
            self.blocked('REQUIRED_CHECKS_UNKNOWN', 'accept')  # rows that name another commit
        self.assertEqual(self.host.remote_head, a)

    def test_duplicate_successful_required_runs_are_ambiguous_for_the_candidate(self):
        self.delivered()
        real = self.host.check_runs
        twin = lambda sha: real(sha) + [dict(real(sha)[0], id=2)]
        with patch.object(self.host, 'check_runs', twin):
            self.blocked('REQUIRED_CHECKS_UNKNOWN', 'accept')

    def test_duplicate_successful_candidate_security_runs_are_ambiguous_too(self):
        remote = native.NativeRemote.__new__(native.NativeRemote)
        sha = 'a' * 40
        rows = [{'name': 'CodeQL', 'status': 'completed', 'conclusion': 'success', 'head_sha': sha}] * 2
        with patch.object(remote, 'api', lambda path: {'total_count': 2, 'check_runs': rows}):
            with self.assertRaisesRegex(d.Rejected, '^CHECK_AMBIGUOUS$'):
                remote.commit_checks(sha, ['CodeQL'])
            with self.assertRaisesRegex(d.Rejected, '^TRUNK_CHECK_AMBIGUOUS$'):
                remote.commit_checks(sha, ['CodeQL'], 'TRUNK_CHECK_AMBIGUOUS')


class CheckBracketTests(unittest.TestCase):
    """`gh pr checks` names no commit, so the head is observed before and after it."""

    def run_guard(self, states, draft=True):
        candidate, base = 'a' * 40, 'c' * 40
        reads = iter(states)

        class Remote:
            destination, ref_name = 'https://example.invalid/o/r.git', 'refs/heads/feature/test'

            def pr_state(self, number):
                head, state = next(reads)
                return {'state': state, 'draft': draft, 'head': head, 'merge_sha': None}

            def api_ref(self, ref):
                return candidate if ref == self.ref_name else base

            def ci(self, sha):
                return 'CI_PASS'

        accepted = {'candidate_sha': candidate, 'pr_number': 7, 'base_sha': base}
        run._acceptable(Remote(), {'pull_request': {'base': 'master'}}, accepted, draft)
        return list(reads)

    def test_the_head_must_be_the_candidate_on_both_sides_of_the_check_observation(self):
        a, b = 'a' * 40, 'b' * 40
        self.assertEqual(self.run_guard([(a, 'OPEN'), (a, 'OPEN')]), [])
        for second in ((b, 'OPEN'), (a, 'MERGED'), (a, 'CLOSED')):
            with self.subTest(second=second):
                with self.assertRaisesRegex(d.Rejected, '^REMOTE_HEAD_CHANGED$'):
                    self.run_guard([(a, 'OPEN'), second])


class CompatibilityTests(Lifecycle):
    """I4-E: the persistent /1 records keep their shape."""

    def test_acceptance_record_journal_and_receipt_keep_their_v1_shape(self):
        self.delivered()
        code, result, _ = self.accept()
        record = json.loads((self.directory / 'acceptance.json').read_bytes())
        self.assertEqual(sorted(record), sorted(
            'approver assurance backend base_sha branch candidate_sha captured_at contract digest expires_at gate gate1_sha256 mission_directory '
            'operations pr_base pr_number repository required_checks retire tree'.split()), sorted(record))
        entries = [json.loads(line) for line in (self.directory / 'closure.jsonl').read_bytes().splitlines()]
        self.assertEqual(entries[0]['contract'], run.CLOSURE_JOURNAL_CONTRACT)
        self.assertEqual(sorted(entries[1]), sorted('v seq prev ts event hash grant_sha256 candidate'.split()))
        receipt = json.loads(Path(result['receipt']).read_bytes())
        self.assertEqual(receipt['assurance'], 'POLICY_ONLY')


if __name__ == '__main__':
    unittest.main()
