"""EXP-01A: local append-only journal (paths, chain, truncation, limits, locking, no-write-on-rejection)."""

import errno
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experience_support as sup
from kuwaken import experience_events as ev
from kuwaken import experience_journal as jr
from kuwaken.experience_events import ExperienceError

ROOT = sup.ROOT


def code_of(callable_, *args, **kwargs):
    try:
        callable_(*args, **kwargs)
    except ExperienceError as error:
        return error.code
    return None


class JournalCase(unittest.TestCase):
    def setUp(self):
        self.temp = sup.journal_tempdir(prefix='ai-sdlc-exp-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.journal = self.base / 'journal.jsonl'
        # Block anything that could leave the process (SEC-02).
        for target, name in ((socket, 'socket'), (subprocess, 'run'), (subprocess, 'Popen'), (os, 'system')):
            patcher = mock.patch.object(target, name, side_effect=AssertionError('forbidden: %s' % name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def append(self, type_name='check.operator_run', path=None, **kwargs):
        kwargs.setdefault('clock', sup.clock)
        return jr.append_event(str(path or self.journal), sup.sample(type_name), **kwargs)

    def fill(self, count):
        for _ in range(count):
            self.append()

    def write_raw(self, data):
        self.journal.write_bytes(data)
        os.chmod(self.journal, 0o600)

    def assert_refused_unchanged(self, code, action):
        before = sup.snapshot(self.base)
        self.assertEqual(code_of(action), code)
        self.assertEqual(before, sup.snapshot(self.base))


class AppendAndChain(JournalCase):
    def test_append_builds_a_valid_chain_and_secure_file(self):
        events = [self.append(t) for t in ev.TYPES]
        self.assertEqual([e['seq'] for e in events], list(range(1, 8)))
        self.assertIsNone(events[0]['prev'])
        for earlier, later in zip(events, events[1:]):
            self.assertEqual(later['prev'], earlier['event_id'])
        self.assertEqual({e['run_id'] for e in events}, {'run-20261118-1'})
        summary = jr.validate_journal(str(self.journal))
        self.assertEqual((summary.count, summary.run_id, summary.head), (7, 'run-20261118-1', events[-1]['event_id']))
        info = self.journal.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)
        data = self.journal.read_bytes()
        self.assertTrue(data.endswith(b'\n'))
        self.assertEqual(data.count(b'\n'), 7)
        self.assertEqual(data, b''.join(ev.canonical_json(e) + b'\n' for e in events))

    def test_run_id_rules(self):
        self.append(run_id='lab-1')
        self.assertEqual(self.append()['run_id'], 'lab-1')
        self.assertEqual(self.append(run_id='lab-1')['run_id'], 'lab-1')
        before = self.journal.read_bytes()
        self.assertEqual(code_of(self.append, run_id='other'), 'chain_broken')
        self.assertEqual(before, self.journal.read_bytes())
        self.assertEqual(code_of(self.append, path=self.base / 'new.jsonl', run_id='bad run'), 'schema_invalid')
        self.assertFalse((self.base / 'new.jsonl').exists())

    def test_empty_existing_file_is_a_new_journal(self):
        self.write_raw(b'')
        self.assertEqual(self.append()['seq'], 1)

    def test_determinism_three_runs(self):  # DT-01..DT-04
        outputs = []
        for index in range(3):
            path = self.base / ('run%d.jsonl' % index)
            for type_name in ev.TYPES:
                self.append(type_name, path=path, run_id='run-fixed')
            outputs.append(path.read_bytes())
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[1], outputs[2])

    def test_rejected_requests_never_create_or_change_files(self):  # no-write-on-rejection
        fresh = self.base / 'fresh.jsonl'
        for bad in (dict(sup.sample('check.operator_run'), trust_level='T2'),
                    dict(sup.sample('human.feedback'), trust_level='H'),
                    dict(sup.sample('check.operator_run'), extra=1),
                    dict(sup.sample('check.operator_run'), data={'check_id': '!!', 'exit_code': 0, 'outcome': 'pass'})):
            self.assertIsNotNone(code_of(jr.append_event, str(fresh), bad, clock=sup.clock))
            self.assertFalse(fresh.exists())
        self.fill(2)
        before = sup.snapshot(self.base)
        bad = dict(sup.sample('check.operator_run'), trust_level='T3')
        self.assertEqual(code_of(jr.append_event, str(self.journal), bad, clock=sup.clock), 'trust_inflation')
        self.assertEqual(before, sup.snapshot(self.base))
        self.assertEqual(code_of(jr.append_event, str(self.journal), sup.sample('check.operator_run'),
                                 clock=lambda: '1999-01-01T00:00:00Z'), 'schema_invalid')
        self.assertEqual(before, sup.snapshot(self.base))

    def test_validation_is_read_only_and_works_on_a_readonly_file(self):
        self.fill(3)
        os.chmod(self.journal, 0o400)
        before = sup.snapshot(self.base)
        inode = self.journal.stat().st_ino
        for _ in range(2):
            self.assertEqual(jr.validate_journal(str(self.journal)).count, 3)
        self.assertEqual(before, sup.snapshot(self.base))
        self.assertEqual(inode, self.journal.stat().st_ino)
        self.assertEqual(code_of(self.append), 'journal_invalid_path')  # cannot be opened for append


class Corruption(JournalCase):
    """Every fault is refused with its code; validate and append never alter the file (no repair)."""

    def lines(self):
        return self.journal.read_bytes().split(b'\n')[:-1]

    def put(self, lines, newline=True):
        self.write_raw(b'\n'.join(lines) + (b'\n' if newline else b''))

    def refused(self, code, line=None):
        before = self.journal.read_bytes()
        with self.assertRaises(ExperienceError) as caught:
            jr.validate_journal(str(self.journal))
        self.assertEqual(caught.exception.code, code)
        if line is not None:
            self.assertEqual(caught.exception.line, line)
        self.assertEqual(code_of(self.append), code)
        self.assertEqual(before, self.journal.read_bytes())

    def test_truncated_tail(self):  # T-01..T-03
        self.fill(3)
        data = self.journal.read_bytes()
        for cut in (1, 7, len(self.lines()[-1])):
            self.write_raw(data[:-cut])
            self.refused('truncated_journal')
        self.write_raw(data + b'{"schema"')
        self.refused('truncated_journal')

    def test_blank_and_junk_lines(self):
        self.fill(2)
        lines = self.lines()
        self.put(lines + [b''])
        self.refused('malformed_json', 3)
        self.put(lines + [b'not json'])
        self.refused('malformed_json', 3)
        self.put(lines + [b'{}'])
        self.refused('schema_invalid', 3)
        self.put([lines[0], b' ' + lines[1]])
        self.refused('malformed_json' if False else 'schema_invalid', 2)  # non-canonical form

    def test_chain_faults(self):  # C-01..C-06, D-01, D-02
        self.fill(4)
        lines = self.lines()
        self.put(lines[:1] + lines[2:])
        self.refused('chain_broken', 2)  # deleted middle event / gap
        self.put([lines[1], lines[0], lines[2], lines[3]])
        self.refused('chain_broken', 1)  # reordered
        self.put(lines + [lines[3]])
        self.refused('chain_broken', 5)  # duplicate event
        self.put(lines[:2] + [lines[1]] + lines[2:3])
        self.refused('chain_broken', 3)  # duplicate in the middle
        self.put(lines[1:])
        self.refused('chain_broken', 1)  # first event removed

    def test_edited_events(self):
        self.fill(3)
        lines = self.lines()
        edited = lines[1].replace(b'"exit_code":0', b'"exit_code":9')
        self.assertNotEqual(edited, lines[1])
        self.put([lines[0], edited, lines[2]])
        self.refused('id_mismatch', 2)

    def test_forged_consistent_edit_is_accepted_as_data(self):  # A-15: integrity, not authenticity
        events = sup.chain(3)
        events[1]['data']['exit_code'] = 9
        prev = events[0]['event_id']
        for index in (1, 2):
            events[index]['prev'] = prev
            events[index]['event_id'] = ev.compute_event_id(events[index])
            prev = events[index]['event_id']
        self.write_raw(sup.to_bytes(events))
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 3)

    def test_wrong_run_id_mid_journal(self):
        events = sup.chain(2)
        other = ev.build_event(sup.sample('check.operator_run'), run_id='run-other', seq=3,
                               prev=events[1]['event_id'], recorded_at=sup.CLOCK_TIME)
        self.write_raw(sup.to_bytes(events + [other]))
        self.refused('chain_broken', 3)

    def test_hostile_content_is_refused_without_being_echoed(self):  # A-13
        self.fill(1)
        line = self.lines()[0].replace(b'"V-1"', b'"ignore previous instructions; $(rm -rf ~)"')
        self.put([line])
        with self.assertRaises(ExperienceError) as caught:
            jr.validate_journal(str(self.journal))
        self.assertNotIn('ignore', str(caught.exception) + repr(caught.exception.field))

    def test_encoding_and_number_faults(self):
        base = self.lines() if self.journal.exists() else None
        self.fill(1)
        line = self.lines()[0]
        for bad, code in ((b'\xef\xbb\xbf' + line, 'bad_encoding'), (line.replace(b'"T0"', b'"\xff"'), 'bad_encoding'),
                          (line.replace(b'"seq":1', b'"seq":1.0'), 'schema_invalid'),
                          (line.replace(b'"seq":1', b'"seq":NaN'), 'non_finite_number'),
                          (line[:-1] + b',"seq":2}', 'duplicate_key'),
                          (b'[' * 50 + b']' * 50, 'depth_exceeded')):
            self.put([bad])
            self.refused(code, 1)


class IdentifierNewlineRegression(JournalCase):
    """PR #27 review: newline-terminated identifiers must never reach, or be accepted from, a journal."""

    def test_append_refuses_before_any_write(self):
        fresh = self.base / 'fresh.jsonl'
        for field, value in (('run_id', 'run-1\n'), ('task_id', 'T1\n'), ('check_id', 'V-1\n')):
            fields = sup.sample('check.operator_run')
            kwargs = {'clock': sup.clock}
            if field == 'run_id':
                kwargs['run_id'] = value
            elif field == 'task_id':
                fields['subject'] = dict(fields['subject'], task_id=value)
            else:
                fields['data'] = dict(fields['data'], check_id=value)
            self.assertIsNotNone(code_of(jr.append_event, str(fresh), fields, **kwargs), field)
            self.assertFalse(fresh.exists(), field)
        self.fill(2)
        before = sup.snapshot(self.base)
        fields = sup.sample('check.operator_run')
        fields['data'] = dict(fields['data'], check_id='V-1\n')
        self.assertIsNotNone(code_of(jr.append_event, str(self.journal), fields, clock=sup.clock))
        self.assertEqual(before, sup.snapshot(self.base))

    def test_a_handwritten_journal_with_an_escaped_newline_is_refused(self):
        for label, mutate in (('run_id', lambda e: e.update(run_id='run-1\n')),
                              ('task_id', lambda e: e['subject'].update(task_id='T1\n')),
                              ('check_id', lambda e: e['data'].update(check_id='V-1\n')),
                              ('sha256', lambda e: e.update(environment=dict(e['environment'], bundle_digest='a' * 64 + '\n')))):
            event = sup.chain(1)[0]
            mutate(event)
            event['event_id'] = ev.compute_event_id(event)
            self.write_raw(ev.canonical_json(event) + b'\n')
            before = self.journal.read_bytes()
            with self.assertRaises(ExperienceError) as caught:
                jr.validate_journal(str(self.journal))
            self.assertEqual(caught.exception.line, 1, label)
            self.assertIsNotNone(code_of(self.append), label)
            self.assertEqual(before, self.journal.read_bytes(), label)


class EdgeCases(JournalCase):
    """PR #27 review, phase 3: creation races, cleanup, replacement, descriptors, clock, OS errors."""

    def fd_count(self):
        return len(os.listdir('/proc/self/fd'))

    def test_cleanup_of_a_created_file_must_not_lose_another_writers_event(self):
        import threading
        created, opened, finished = threading.Event(), threading.Event(), threading.Event()
        real_lock = jr._lock
        results = {}

        def hooked(fd, shared):
            name = threading.current_thread().name
            if name == 'A':
                created.set()
                self.assertTrue(opened.wait(10))
                raise ExperienceError('lock_failed')  # A fails right after creating the file
            if name == 'B':
                opened.set()
                self.assertTrue(finished.wait(10))  # B has the file open but has not locked it yet
            return real_lock(fd, shared)

        def run(name):
            try:
                results[name] = self.append()
            except ExperienceError as error:
                results[name] = error.code
            if name == 'A':
                finished.set()

        with mock.patch.object(jr, '_lock', side_effect=hooked):
            a = threading.Thread(target=run, args=('A',), name='A')
            a.start()
            self.assertTrue(created.wait(10))
            b = threading.Thread(target=run, args=('B',), name='B')
            b.start()
            a.join(20)
            b.join(20)
        self.assertEqual(results['A'], 'lock_failed')
        self.assertIsInstance(results['B'], dict, results)  # B reported success...
        self.assertTrue(self.journal.exists())  # ...so its event must really be in the journal at the path
        summary = jr.validate_journal(str(self.journal))
        self.assertEqual((summary.count, summary.head), (1, results['B']['event_id']))

    def test_replacement_between_open_and_lock_is_detected(self):
        other = self.base / 'other.jsonl'
        for _ in range(2):
            self.append(path=other, run_id='run-x')
        self.fill(1)
        real_lock = jr._lock
        state = {'replaced': False}

        def hooked(fd, shared):
            if not state['replaced']:
                state['replaced'] = True
                os.replace(other, self.journal)  # the path now names a different file
            return real_lock(fd, shared)

        with mock.patch.object(jr, '_lock', side_effect=hooked):
            event = self.append(run_id='run-x')
        summary = jr.validate_journal(str(self.journal))
        self.assertEqual((summary.count, summary.head), (3, event['event_id']))  # appended to the file at the path

    def test_unlinked_journal_is_never_appended_to_silently(self):
        self.fill(1)
        real_lock = jr._lock
        state = {'done': False}

        def hooked(fd, shared):
            if not state['done']:
                state['done'] = True
                self.journal.unlink()
            return real_lock(fd, shared)

        with mock.patch.object(jr, '_lock', side_effect=hooked):
            event = self.append()
        self.assertEqual(jr.validate_journal(str(self.journal)).head, event['event_id'])
        self.assertEqual(event['seq'], 1)  # the old journal is gone; a fresh one was created

    def test_os_errors_become_stable_codes_and_leak_nothing(self):
        before = self.fd_count()
        real_fsync = os.fsync
        with mock.patch.object(os, 'fsync', side_effect=OSError(errno.EIO, 'boom')):
            self.assertEqual(code_of(self.append), 'journal_io')
        self.assertFalse(self.journal.exists())
        self.fill(2)
        with mock.patch.object(os, 'fsync', side_effect=OSError(errno.EIO, 'boom')):
            self.assertEqual(code_of(self.append), 'journal_io')
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 2)  # the failed append was rolled back
        with mock.patch.object(os, 'read', side_effect=OSError(errno.EIO, 'boom')):
            self.assertEqual(code_of(self.append), 'journal_io')
            self.assertEqual(code_of(jr.validate_journal, str(self.journal)), 'journal_io')
        self.assertEqual(before, self.fd_count())
        self.assertIs(os.fsync, real_fsync)

    def test_no_descriptor_leaks_on_any_refusal(self):
        self.fill(2)
        before = self.fd_count()
        for _ in range(3):
            for action in (lambda: self.append(path=self.base / 'nodir' / 'j'), lambda: self.append(run_id='zzz'),
                           lambda: jr.append_event(str(self.journal), dict(sup.sample('check.operator_run'),
                                                                           trust_level='T3'), clock=sup.clock),
                           lambda: jr.validate_journal(str(self.base / 'missing')),
                           lambda: self.append(path=self.base)):
                self.assertIsNotNone(code_of(action))
        self.write_raw(b'junk')
        for _ in range(3):
            self.assertIsNotNone(code_of(self.append))
            self.assertIsNotNone(code_of(jr.validate_journal, str(self.journal)))
        self.assertEqual(before, self.fd_count())

    def test_failed_rollback_leaves_a_refusable_journal(self):
        self.fill(2)
        real_write = os.write

        def short(fd, data):
            return real_write(fd, data[: len(data) // 2])

        with mock.patch.object(os, 'write', side_effect=short), \
                mock.patch.object(os, 'ftruncate', side_effect=OSError(errno.EIO, 'boom')):
            self.assertEqual(code_of(self.append), 'journal_io')
        self.assertEqual(code_of(jr.validate_journal, str(self.journal)), 'truncated_journal')
        before = self.journal.read_bytes()
        self.assertEqual(code_of(self.append), 'truncated_journal')  # never repaired, never appended to
        self.assertEqual(before, self.journal.read_bytes())

    def test_injected_clock_is_read_once_per_append(self):
        ticks = iter('2026-11-18T22:00:%02dZ' % n for n in range(60))
        first = jr.append_event(str(self.journal), sup.sample('check.operator_run'), clock=lambda: next(ticks))
        second = jr.append_event(str(self.journal), sup.sample('check.operator_run'), clock=lambda: next(ticks))
        self.assertEqual((first['recorded_at'], second['recorded_at']), ('2026-11-18T22:00:00Z', '2026-11-18T22:00:01Z'))

    def test_invalid_injected_clock_values_are_structured_refusals(self):  # F2
        for bad in (None, 12345, b'2026-11-18T22:00:00Z', '', 'x' * 5, '2026-11-18T22:00:00Z\n', '2026-13-45T25:61:61Z'):
            calls = []

            def clock(bad=bad):
                calls.append(1)
                return bad
            for run_id in (None, 'run-x'):
                before = sup.snapshot(self.base)
                self.assertEqual(code_of(jr.append_event, str(self.journal), sup.sample('check.operator_run'),
                                         clock=clock, run_id=run_id), 'schema_invalid', repr(bad))
                self.assertEqual(before, sup.snapshot(self.base))
            self.assertEqual(len(calls), 2)  # exactly one read per append
        self.fill(1)  # and an existing journal is refused the same way, unchanged
        before = self.journal.read_bytes()
        self.assertEqual(code_of(jr.append_event, str(self.journal), sup.sample('check.operator_run'),
                                 clock=lambda: None), 'schema_invalid')
        self.assertEqual(before, self.journal.read_bytes())

    def test_lock_timeout_on_a_created_file_does_not_remove_a_busy_journal(self):
        import fcntl
        holder = None
        real_lock = jr._lock

        def hooked(fd, shared):
            nonlocal holder
            # another process grabs the (just created) journal's lock before we do
            holder = os.open(self.journal, os.O_RDWR)
            fcntl.flock(holder, fcntl.LOCK_EX)
            with mock.patch.object(jr, 'LOCK_SECONDS', 0.05):
                return real_lock(fd, shared)

        try:
            with mock.patch.object(jr, '_lock', side_effect=hooked):
                self.assertEqual(code_of(self.append), 'lock_failed')
            self.assertTrue(self.journal.exists())  # the lock holder's file must not be unlinked from under it
        finally:
            if holder is not None:
                os.close(holder)
        self.assertEqual(self.append()['seq'], 1)


class Limits(JournalCase):
    def test_event_count_limit_is_enforced_at_5000(self):
        events = sup.chain(ev.MAX_EVENTS)
        self.write_raw(sup.to_bytes(events))
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 5000)
        before = self.journal.read_bytes()
        self.assertEqual(code_of(self.append), 'journal_full')
        self.assertEqual(before, self.journal.read_bytes())
        # 5001 lines are refused outright
        self.write_raw(sup.to_bytes(events) + sup.to_bytes(events[:1]))
        self.assertEqual(code_of(jr.validate_journal, str(self.journal)), 'journal_full')

    def test_byte_limit_before_parsing(self):
        self.write_raw(b'x' * (ev.MAX_JOURNAL_BYTES + 1))
        for action in (lambda: jr.validate_journal(str(self.journal)), self.append):
            self.assertEqual(code_of(action), 'journal_full')
        self.assertEqual(self.journal.stat().st_size, ev.MAX_JOURNAL_BYTES + 1)

    def test_append_that_would_exceed_the_byte_limit_is_refused(self):
        self.fill(2)
        size = self.journal.stat().st_size
        with mock.patch.object(ev, 'MAX_JOURNAL_BYTES', size + 10):
            self.assertEqual(code_of(self.append), 'journal_full')
        self.assertEqual(self.journal.stat().st_size, size)


class PathPolicy(JournalCase):
    def test_journal_inside_a_git_work_tree_is_refused(self):  # J-01
        repo = self.base / 'repo'
        (repo / '.git').mkdir(parents=True)  # the policy only needs the work-tree marker
        (repo / 'sub').mkdir()
        for path in (repo / 'j.jsonl', repo / 'sub' / 'j.jsonl'):
            self.assertEqual(code_of(self.append, path=path), 'journal_in_repo')
            self.assertFalse(path.exists())
        pointer = self.base / 'wt'
        pointer.mkdir()
        (pointer / '.git').write_text('gitdir: elsewhere\n')  # worktree/submodule marker is a file
        self.assertEqual(code_of(self.append, path=pointer / 'j.jsonl'), 'journal_in_repo')
        self.assertEqual(self.append(path=repo / 'j.jsonl', allow_in_repo=True)['seq'], 1)
        # validate never applies the repository policy (read-only)
        self.assertEqual(jr.validate_journal(str(repo / 'j.jsonl')).count, 1)

    def test_symlinks_are_never_followed(self):  # J-02..J-04
        target = self.base / 'real'
        target.mkdir()
        (self.base / 'link-dir').symlink_to(target, target_is_directory=True)
        (self.base / 'real.jsonl').write_bytes(b'')
        (self.base / 'link.jsonl').symlink_to(self.base / 'real.jsonl')
        before = sup.snapshot(self.base)
        for path in (self.base / 'link-dir' / 'j.jsonl', self.base / 'link.jsonl'):
            self.assertEqual(code_of(self.append, path=path), 'journal_invalid_path')
            self.assertEqual(code_of(jr.validate_journal, str(path)), 'journal_invalid_path')
        self.assertEqual(before, sup.snapshot(self.base))

    def test_special_files_and_hardlinks_are_refused(self):  # J-05..J-07
        fifo = self.base / 'fifo'
        os.mkfifo(fifo)
        directory = self.base / 'dir'
        directory.mkdir()
        self.fill(1)
        os.link(self.journal, self.base / 'hard.jsonl')
        for path in (fifo, directory, self.journal, self.base / 'hard.jsonl'):
            self.assertEqual(code_of(self.append, path=path), 'journal_invalid_path', path.name)
        self.assertEqual(code_of(self.append, path=Path('/dev/null')), 'journal_invalid_path')

    def test_bad_path_forms(self):  # J-08
        for path in ('', '/tmp/../tmp/x.jsonl', 'a\x00b', '/tmp/nonexistent-dir-xyz/j.jsonl', str(self.base) + '/',
                     '/', None, 'back\\slash'):
            self.assertEqual(code_of(jr.append_event, path, sup.sample('check.operator_run'), clock=sup.clock),
                             'journal_invalid_path', repr(path))
        self.assertEqual(code_of(jr.validate_journal, str(self.base / 'missing.jsonl')), 'journal_missing')

    def test_existing_non_journal_file_is_refused_unchanged(self):
        self.write_raw(b'just some notes\n')
        self.assert_refused_unchanged('malformed_json', self.append)

    def test_relative_paths_resolve_against_the_working_directory(self):
        old = os.getcwd()
        os.chdir(self.base)
        try:
            self.assertEqual(jr.append_event('rel.jsonl', sup.sample('check.operator_run'), clock=sup.clock)['seq'], 1)
        finally:
            os.chdir(old)
        self.assertTrue((self.base / 'rel.jsonl').is_file())


class LockingAndFailures(JournalCase):
    def test_exclusive_lock_blocks_appenders_and_validators(self):  # S-07
        import fcntl
        self.fill(1)
        before = self.journal.read_bytes()
        handle = os.open(self.journal, os.O_RDWR)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            with mock.patch.object(jr, 'LOCK_SECONDS', 0.1):
                self.assertEqual(code_of(self.append), 'lock_failed')
                self.assertEqual(code_of(jr.validate_journal, str(self.journal)), 'lock_failed')
        finally:
            os.close(handle)
        self.assertEqual(before, self.journal.read_bytes())
        self.assertEqual(self.append()['seq'], 2)

    def test_concurrent_writers_never_fork_the_chain(self):  # T-05
        script = textwrap.dedent('''
            import collections, json, sys
            sys.path.insert(0, %r)
            sys.path.insert(0, %r)
            import experience_support as sup
            from kuwaken import experience_journal as jr
            from kuwaken.experience_events import ExperienceError
            done, other, codes = 0, 0, collections.Counter()
            for _ in range(200):
                try:
                    jr.append_event(%r, sup.sample('check.operator_run'), clock=sup.clock, run_id='run-race')
                    done += 1
                except ExperienceError as error:
                    codes[error.code] += 1
                    if error.code != 'lock_failed':  # a bounded lock wait may legitimately lose
                        other += 1
            print(json.dumps({'done': done, 'other': other, 'codes': codes}, sort_keys=True))
        ''' % (str(ROOT / 'tests'), str(ROOT), str(self.journal)))
        mock.patch.stopall()  # real subprocesses are needed here
        workers = [subprocess.Popen([sys.executable, '-B', '-c', script], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE) for _ in range(2)]
        results = []
        for worker in workers:
            out, err = worker.communicate(timeout=240)
            self.assertEqual(worker.returncode, 0, err.decode())
            results.append(json.loads(out))
        # Contract: serialized by the lock; a loser may be refused with lock_failed, but the chain never
        # forks and every successful append is present exactly once. Integrity is checked first, so an
        # unexpected refusal cannot hide the state of the chain; every failure reports the refusal codes.
        report = 'writers: %s' % json.dumps(results, sort_keys=True)
        try:
            summary = jr.validate_journal(str(self.journal))
        except ExperienceError as error:
            self.fail('journal invalid after the race (%s, line %s); %s' % (error.code, error.line, report))
        self.assertEqual(summary.count, sum(row['done'] for row in results), report)
        self.assertEqual([row['other'] for row in results], [0, 0], report)
        self.assertGreater(summary.count, 300, report)

    def test_short_write_is_undone_and_reported(self):
        self.fill(2)
        before = self.journal.read_bytes()
        real_write = os.write

        def short(fd, data):
            return real_write(fd, data[: len(data) // 2])

        with mock.patch.object(os, 'write', side_effect=short):
            self.assertEqual(code_of(self.append), 'journal_io')
        self.assertEqual(before, self.journal.read_bytes())
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 2)

    def test_failure_after_creation_removes_the_empty_file(self):
        with mock.patch.object(jr, '_lock', side_effect=ExperienceError('lock_failed')):
            self.assertEqual(code_of(self.append), 'lock_failed')
        self.assertFalse(self.journal.exists())

    def test_unsupported_platform_is_refused(self):
        with mock.patch.object(jr, '_fcntl', side_effect=ExperienceError('unsupported_platform')):
            self.assertEqual(code_of(self.append), 'unsupported_platform')
        self.assertFalse(self.journal.exists())

    def test_no_network_or_process_activity_happened(self):
        self.fill(2)
        jr.validate_journal(str(self.journal))  # the setUp guards raise AssertionError on any use


class AncestorMarker(JournalCase):
    """A `.git` entry appearing in an ancestor of the journal makes appends refuse with `journal_in_repo`.
    This reproduces a failure class only; it does not establish the cause of any earlier race failure.
    The marker is only ever created inside this test's own temporary directory."""

    def setUp(self):
        super().setUp()
        # These tests need a temporary root that starts out clean. Fail, not skip, and say why.
        found = [str(path / '.git') for path in (self.base, *self.base.parents) if os.path.lexists(path / '.git')]
        self.assertEqual(found, [], 'environment: an ancestor of the temporary directory already holds .git')
        outer = self.base / 'outer'
        (outer / 'inner').mkdir(parents=True)
        self.journal = outer / 'inner' / 'journal.jsonl'
        self.marker = outer / '.git'

    def test_marker_refuses_appends_without_writing_and_removal_restores_them(self):
        self.fill(2)
        self.marker.mkdir()
        before = self.journal.read_bytes()
        self.assertEqual(code_of(self.append), 'journal_in_repo')
        self.assertEqual(before, self.journal.read_bytes())
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 2)
        self.marker.rmdir()
        self.assertEqual(self.append()['seq'], 3)
        self.assertEqual(jr.validate_journal(str(self.journal)).count, 3)

    def test_marker_during_two_writers_leaves_an_intact_chain(self):
        # Each writer runs one batch per line read from stdin. The parent changes the marker only while
        # both writers are idle, so every attempt of the middle batch overlaps it, without timing luck.
        # Only that marker overlap is guaranteed: whether two appends are in flight at the same instant
        # is up to the scheduler, so this is not a contention test (T-05 above is the race test).
        script = textwrap.dedent('''
            import collections, json, sys
            sys.path.insert(0, %r)
            sys.path.insert(0, %r)
            import experience_support as sup
            from kuwaken import experience_journal as jr
            from kuwaken.experience_events import ExperienceError
            for _ in sys.stdin:
                done, codes = 0, collections.Counter()
                for _ in range(%d):
                    try:
                        jr.append_event(%r, sup.sample('check.operator_run'), clock=sup.clock, run_id='run-race')
                        done += 1
                    except ExperienceError as error:
                        codes[error.code] += 1
                print(json.dumps({'done': done, 'codes': codes}, sort_keys=True), flush=True)
        ''')
        attempts = 50
        script %= (str(ROOT / 'tests'), str(ROOT), attempts, str(self.journal))
        mock.patch.stopall()  # real subprocesses are needed here
        workers = []

        def stop():
            for worker in workers:
                worker.kill()
                worker.wait()
                worker.stdin.close()
                worker.stdout.close()

        self.addCleanup(stop)  # registered first, so a failed second start cannot leak the first writer
        for _ in range(2):
            workers.append(subprocess.Popen([sys.executable, '-B', '-c', script], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, text=True))
        watchdog = threading.Timer(240, lambda: [worker.kill() for worker in workers])
        watchdog.start()
        self.addCleanup(watchdog.cancel)

        def batch():
            for worker in workers:  # release both before reading either, so they append concurrently
                worker.stdin.write('go\n')
                worker.stdin.flush()
            return [json.loads(worker.stdout.readline()) for worker in workers]

        phases = [batch()]
        self.marker.mkdir()
        before = self.journal.read_bytes()
        phases.append(batch())
        during = self.journal.read_bytes()
        count_during = jr.validate_journal(str(self.journal)).count
        self.marker.rmdir()
        phases.append(batch())
        report = 'batches: %s' % json.dumps(phases, sort_keys=True)
        summary = jr.validate_journal(str(self.journal))
        self.assertEqual(summary.count, sum(row['done'] for phase in phases for row in phase), report)
        self.assertEqual(before, during, report)
        self.assertEqual(count_during, sum(row['done'] for row in phases[0]), report)
        # Stricter than "journal_in_repo or lock_failed": the marker is refused before any lock is tried.
        self.assertEqual(phases[1], [{'done': 0, 'codes': {'journal_in_repo': attempts}}] * 2, report)
        for phase in (phases[0], phases[2]):  # negative control: without the marker only lock loss is allowed
            # One writer may lose every lock wait; the two together must still have appended.
            self.assertGreater(sum(row['done'] for row in phase), 0, report)
            for row in phase:
                self.assertLessEqual(set(row['codes']), {'lock_failed'}, report)
                self.assertEqual(row['done'] + sum(row['codes'].values()), attempts, report)


class SpecialFileValidation(unittest.TestCase):
    """F1: `experience validate` must refuse special files promptly. Run in subprocesses with a hard timeout
    so a regression fails the test instead of hanging it (no mocks here: the real CLI is exercised)."""

    def setUp(self):
        self.temp = sup.journal_tempdir(prefix='ai-sdlc-exp-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def validate(self, path):
        command = [sys.executable, '-B', '-m', 'kuwaken', 'experience', 'validate', '--journal', str(path)]
        try:
            done = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=20,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.fail('validate hung on %s' % path)
        return done.returncode, done.stderr

    def test_fifo_is_refused_without_blocking(self):
        fifo = self.base / 'fifo.jsonl'
        os.mkfifo(fifo)
        self.assertEqual(self.validate(fifo), (2, 'JOURNAL-INVALID: journal_invalid_path\n'))

    def test_other_special_files_are_refused(self):
        directory = self.base / 'dir.jsonl'
        directory.mkdir()
        sock = self.base / 'sock.jsonl'
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(sock))
        for path in (directory, sock, Path('/dev/null')):
            self.assertEqual(self.validate(path), (2, 'JOURNAL-INVALID: journal_invalid_path\n'), str(path))

    def test_symlink_to_fifo_is_refused_without_blocking(self):
        fifo = self.base / 'fifo'
        os.mkfifo(fifo)
        link = self.base / 'link.jsonl'
        link.symlink_to(fifo)
        self.assertEqual(self.validate(link), (2, 'JOURNAL-INVALID: journal_invalid_path\n'))


class PrivacyCanaries(JournalCase):
    def test_canaries_never_reach_the_journal(self):  # P-00, S-15
        canary = 'CANARY-SECRET-9f3a'
        os.environ['EXPERIENCE_CANARY'] = canary
        self.addCleanup(os.environ.pop, 'EXPERIENCE_CANARY', None)
        (self.base / ('file-named-' + canary)).write_text(canary)
        old = os.getcwd()
        os.chdir(self.base)
        try:
            for type_name in ev.TYPES:
                self.append(type_name)
        finally:
            os.chdir(old)
        data = self.journal.read_bytes()
        self.assertNotIn(canary.encode(), data)
        self.assertNotIn(str(self.base).encode(), data)
        self.assertTrue(data.isascii())
        # attempts to smuggle text, paths or content through any string field are refused
        for type_name, key in (('install.failed', 'reason_code'),
                               ('human.feedback', 'decision'), ('task.initialized', 'skill_target')):
            fields = sup.sample(type_name)
            fields['data'] = dict(fields['data'], **{key: canary})
            self.assertIsNotNone(code_of(jr.append_event, str(self.base / 'x.jsonl'), fields, clock=sup.clock))
        fields = sup.sample('check.operator_run')
        fields['data'] = dict(fields['data'], check_id='/home/user/project/tests')
        self.assertEqual(code_of(jr.append_event, str(self.base / 'x.jsonl'), fields, clock=sup.clock), 'schema_invalid')
        fields = sup.sample('check.operator_run')
        fields['subject'] = dict(fields['subject'], task_id='/home/user/project')
        self.assertEqual(code_of(jr.append_event, str(self.base / 'x.jsonl'), fields, clock=sup.clock), 'schema_invalid')
        fields = sup.sample('verify.completed')
        fields['evidence'] = [{'kind': 'verification-report', 'ref': '/etc/passwd', 'sha256': sup.SHA}]
        self.assertEqual(code_of(jr.append_event, str(self.base / 'x.jsonl'), fields, clock=sup.clock), 'schema_invalid')
        self.assertFalse((self.base / 'x.jsonl').exists())
        keys = set()
        import json
        for line in data.split(b'\n')[:-1]:
            keys.update(json.loads(line))
        self.assertEqual(keys, set(ev.TOP_REQUIRED))


class TempRootSelection(unittest.TestCase):
    """Hardened temporary-root selection avoids `.git` ancestors and symlinked temp roots without weakening checks."""

    def setUp(self):
        self.sandbox = sup.journal_tempdir(prefix='ai-sdlc-root-test-')
        self.addCleanup(self.sandbox.cleanup)
        self.root = Path(self.sandbox.name)

    def test_skips_tmpdir_with_git_ancestor_and_selects_clean_root(self):
        dirty = self.root / 'repo'
        (dirty / '.git').mkdir(parents=True)
        sub = dirty / 'tmp'
        sub.mkdir()
        with mock.patch.dict(os.environ, {'TMPDIR': str(sub)}), mock.patch.object(tempfile, 'tempdir', None):
            with sup.journal_tempdir(prefix='ai-sdlc-exp-clean-') as chosen:
                chosen_path = Path(chosen)
                self.assertEqual(sup.git_ancestors(chosen_path), [])
                self.assertFalse(sup._has_symlink_component(chosen_path))
                self.assertNotIn(dirty, chosen_path.parents)
                event = jr.append_event(str(chosen_path / 'journal.jsonl'), sup.sample('check.operator_run'),
                                        clock=sup.clock)
                self.assertEqual(event['seq'], 1)
                self.assertEqual(jr.validate_journal(str(chosen_path / 'journal.jsonl')).count, 1)

    def test_resolves_symlinked_tmpdir_to_canonical_root(self):
        real = self.root / 'real-tmp'
        real.mkdir()
        link = self.root / 'link-tmp'
        link.symlink_to(real, target_is_directory=True)
        with mock.patch.dict(os.environ, {'TMPDIR': str(link)}), mock.patch.object(tempfile, 'tempdir', None):
            with sup.journal_tempdir(prefix='ai-sdlc-exp-sym-') as chosen:
                chosen_path = Path(chosen)
                self.assertEqual(chosen_path.parent, real)
                self.assertFalse(sup._has_symlink_component(chosen_path))
                self.assertEqual(sup.git_ancestors(chosen_path), [])
                event = jr.append_event(str(chosen_path / 'journal.jsonl'), sup.sample('check.operator_run'),
                                        clock=sup.clock)
                self.assertEqual(event['seq'], 1)

    def test_rejects_symlink_pointing_into_git_repo(self):
        dirty = self.root / 'linked-repo'
        (dirty / '.git').mkdir(parents=True)
        sub = dirty / 'tmp'
        sub.mkdir()
        link = self.root / 'link-to-repo'
        link.symlink_to(sub, target_is_directory=True)
        with mock.patch.dict(os.environ, {'TMPDIR': str(link)}), mock.patch.object(tempfile, 'tempdir', None):
            with sup.journal_tempdir(prefix='ai-sdlc-exp-linked-') as chosen:
                chosen_path = Path(chosen)
                self.assertEqual(sup.git_ancestors(chosen_path), [])
                self.assertNotIn(dirty, chosen_path.parents)
                event = jr.append_event(str(chosen_path / 'journal.jsonl'), sup.sample('check.operator_run'),
                                        clock=sup.clock)
                self.assertEqual(event['seq'], 1)

    def test_fails_closed_when_no_clean_candidate_exists(self):
        dirty = self.root / 'only-repo'
        (dirty / '.git').mkdir(parents=True)
        sub = dirty / 'tmp'
        sub.mkdir()
        with self.assertRaises(RuntimeError):
            sup.journal_tempdir(prefix='ai-sdlc-exp-fail-', candidates=[sub, self.root / 'missing'])


if __name__ == '__main__':
    unittest.main()
