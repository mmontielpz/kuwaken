"""Delivery executor + native Git adapter integration. Disposable local repositories only."""
import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from kuwaken import delivery as d
from kuwaken.delivery_executor import NotDispatched, before_launch
from kuwaken import native_git as ng
from kuwaken import delivery_native as native
from kuwaken.delivery_executor import Executor

IDENTITY = ('Native Test', 'native@example.invalid')
OPS = ('create_branch', 'stage', 'commit')


class SimpleJournal:
    def __init__(self):
        self.values = {}

    def read(self, key):
        return self.values.get(key)

    def write(self, key, value):
        self.values[key] = value


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.repo = root / 'repo'
        self.repo.mkdir()
        (root / 'journal').mkdir(mode=0o700)
        self.jpath = root / 'journal' / 'native.jsonl'
        env = patch.dict(os.environ, {'PATH': os.defpath, 'HOME': self.tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.git('init', '-b', 'feature/test')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('remote', 'add', 'origin', 'https://example.invalid/o/r.git')
        (self.repo / 'a.txt').write_text('before')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'baseline')
        self.base = self.git('rev-parse', 'HEAD').strip()
        (self.repo / 'a.txt').write_text('after')
        self.request = dict(repository='https://example.invalid/o/r', expected_branch='feature/test',
                            base_sha=self.base, head_sha=self.base, authorized_files=['a.txt'],
                            operations=['commit', 'push', 'pull_request'],
                            commit=dict(message='Change a', signing='forbidden'),
                            remote=dict(name='origin', destination='https://example.invalid/o/r.git',
                                        expected_ref='refs/heads/feature/test', expected_sha=None),
                            pull_request=dict(title='Change a', body='', base='master', draft=True),
                            required_ci=[], authorization_ref='MISSION=test', executor='test',
                            retry=dict(max_attempts=3, backoff_seconds=0))
        self.plan, _ = d.plan(self.repo, self.request)
        self.approvals = []
        self.denied = set()
        self.native = []
        self.native_answer = True
        self.journals = []

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode()

    def approve(self, intent):
        self.approvals.append(intent)
        return intent['operation'] not in self.denied

    def authorize(self, intent):
        self.native.append(intent)
        return 'native-auth-%d' % len(self.native) if self.native_answer is True else self.native_answer

    def journal(self):
        # One open writer at a time (the journal is exclusively locked); reopen after close.
        if self.journals and self.journals[-1].fd is not None:
            return self.journals[-1]
        journal = ng.Journal(self.jpath, self.request['repository'], self.repo)
        self.journals.append(journal)
        self.addCleanup(journal.close)
        return journal

    def adapter(self, journal=None, allow=OPS, authorizer='default', branch='feature/test'):
        authorizer = self.authorize if authorizer == 'default' else authorizer
        return ng.GitAdapter(self.repo, self.request['repository'], branch, IDENTITY, journal or self.journal(),
                             authorizer=authorizer, allow=allow)

    def executor(self, adapter=None, plan=None, attempt=1, approve=None):
        return Executor(self.repo, plan or self.plan, approve or self.approve, SimpleJournal(), None,
                        git_adapter=adapter or self.adapter(), attempt=attempt)

    def rejected(self, call, code):
        with self.assertRaisesRegex(d.Rejected, '^' + code + '$'):
            call()

    def reopen(self):
        self.journals[-1].close()
        return self.adapter(journal=self.journal())

    def lose_end(self, journal, operation):
        real = journal.append

        def append(event, **kw):
            if event == 'end' and kw['operation_id'].endswith(operation + '-a1'):
                raise RuntimeError('simulated crash')
            return real(event, **kw)
        return patch.object(journal, 'append', append)

    def crash_before(self, adapter, command):
        real = adapter._run

        def run(*argv, **kw):
            if argv[0] == command:
                raise RuntimeError('simulated crash')
            return real(*argv, **kw)
        return patch.object(adapter, '_run', run)

    def foreign_commit(self, message):
        """Move the branch to a commit with exactly these message bytes (`git commit` would re-encode invalid UTF-8)."""
        body = (b'tree ' + self.git('write-tree').strip().encode() + b'\nparent ' + self.base.encode()
                + b'\nauthor O <o@example.invalid> 1700000000 +0000\ncommitter O <o@example.invalid> 1700000000 +0000\n\n'
                + message)
        sha = subprocess.run(['git', '-C', str(self.repo), 'hash-object', '-t', 'commit', '-w', '--stdin', '--literally'],
                             input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout.decode().strip()
        self.git('update-ref', 'refs/heads/feature/test', sha)
        return sha

    def test_pending_commit_with_undecodable_foreign_commit_blocks_the_executor(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()  # the stage applied; the commit never ran
        commit_id = self.plan['digest'] + '-commit-a1'
        sha = self.foreign_commit(b'Change a \xe9\n')
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))  # nothing asked, nothing replayed
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])
        self.assertEqual(self.journals[-1].verify()['entries'], len(self.journals[-1].entries))

    def test_unresolved_journal_with_malformed_head_preserves_journal_and_makes_no_mutations(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        commit_id = self.plan['digest'] + '-commit-a1'
        (self.repo / '.git' / 'HEAD').write_bytes(b'ref: refs/heads/caf\xe9\n')
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        recorded = self.journals[-1].path.read_bytes()
        self.rejected(self.executor(fresh).commit, 'GIT_OUTPUT_INVALID')  # unobservable: nothing is recorded
        self.assertEqual(self.journals[-1].path.read_bytes(), recorded)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-parse', 'refs/heads/feature/test').strip(), self.base)
        self.assertEqual(self.git('diff', '--cached', '--name-only').strip(), 'a.txt')
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])
        self.assertEqual(self.journals[-1].verify()['entries'], len(self.journals[-1].entries))

    def test_unresolved_journal_with_valid_utf8_non_ascii_head_preserves_journal_and_makes_no_mutations(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        commit_id = self.plan['digest'] + '-commit-a1'
        ref = 'refs/heads/café'.encode('utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'update-ref', ref, self.base], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'symbolic-ref', 'HEAD', ref], check=True)
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        self.rejected(self.executor(fresh).commit, 'JOURNAL_INVALID')
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-parse', 'refs/heads/feature/test').strip(), self.base)
        self.assertEqual(self.git('diff', '--cached', '--name-only').strip(), 'a.txt')
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])
        self.assertEqual(self.journals[-1].verify()['entries'], len(self.journals[-1].entries))

    def test_unresolved_journal_with_malformed_ref_file_rejects_without_mutation(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        commit_id = self.plan['digest'] + '-commit-a1'
        ref = self.repo / '.git' / 'refs' / 'heads' / 'feature' / 'test'
        index_before = (self.repo / '.git' / 'index').read_bytes()
        ref.write_bytes(b'bad\xe9\n')
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        recorded = self.journals[-1].path.read_bytes()
        self.rejected(self.executor(fresh).commit, 'GIT_FAILED')  # unobservable: nothing is recorded
        self.assertEqual(self.journals[-1].path.read_bytes(), recorded)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(ref.read_bytes(), b'bad\xe9\n')
        self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index_before)
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])
        self.assertEqual(self.journals[-1].verify()['entries'], len(self.journals[-1].entries))

    # ---- Approved operations ----
    def test_approved_stage_and_commit_run_through_the_adapter(self):
        sha = self.executor().commit()
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        self.assertEqual(self.git('rev-parse', 'HEAD^').strip(), self.base)
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').split(), ['a.txt'])
        self.assertEqual(self.git('log', '-1', '--format=%s').strip(), 'Change a')
        self.assertEqual(self.git('log', '-1', '--format=%an <%ae>').strip(), 'Native Test <native@example.invalid>')
        self.assertEqual(self.git('status', '--porcelain'), '')
        # Both layers authorize each mutation independently, bound to the plan and the exact operation.
        self.assertEqual([a['operation'] for a in self.approvals], ['stage', 'commit'])
        self.assertTrue(all(a['plan_digest'] == self.plan['digest'] for a in self.approvals))
        self.assertEqual([i['operation'] for i in self.native], ['stage', 'commit'])
        self.assertEqual(self.native[1]['params']['message'], 'Change a')
        digest = self.plan['digest']
        journal = self.journals[0]
        self.assertEqual([e['operation_id'] for e in journal.entries if e['event'] == 'begin'],
                         [digest + '-stage-a1', digest + '-commit-a1'])
        self.assertEqual([e['authorization_id'] for e in journal.entries if e['event'] == 'begin'],
                         ['native-auth-1', 'native-auth-2'])
        self.assertEqual([e['event'] for e in journal.entries], ['header', 'begin', 'end', 'begin', 'end'])
        self.assertEqual(journal.verify()['entries'], 5)

    def sync_fails_on_end(self, journal, operation):
        """The `end` entry of this operation is written, then its sync fails: the outcome is unconfirmed."""
        real = journal.append

        def append(event, **kw):
            if event == 'end' and kw['operation_id'].endswith(operation + '-a1'):
                with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
                    return real(event, **kw)
            return real(event, **kw)
        return patch.object(journal, 'append', append)

    def test_same_object_retries_after_an_unconfirmed_end_fail_closed_without_a_write_or_git_call(self):
        journal = self.journal()
        adapter, executor = self.adapter(journal=journal), None
        executor = self.executor(adapter=adapter)
        with self.sync_fails_on_end(journal, 'commit'):
            with self.assertRaises(OSError):
                executor.commit()
        self.assertTrue(journal.failed)
        sha, size, approvals = self.git('rev-parse', 'HEAD').strip(), self.jpath.stat().st_size, len(self.approvals)
        with patch.object(adapter, '_run', side_effect=AssertionError('no Git process may be launched')), \
                patch.object(executor, '_git', side_effect=AssertionError('no Git process may be launched')):
            for name, call in (('executor.commit', executor.commit), ('executor._reconcile', executor._reconcile),
                               ('executor.prove_commit', lambda: executor.prove_commit(sha)),
                               ('executor._commit_native', lambda: executor._commit_native(sha)),
                               ('executor._push_candidate', lambda: executor._push_candidate(sha)),
                               ('executor._pull_request_candidate', lambda: executor._pull_request_candidate(sha)),
                               ('adapter.recover', adapter.recover)):
                with self.subTest(name):
                    self.rejected(call, 'JOURNAL_APPEND_FAILED')
        self.assertEqual((self.jpath.stat().st_size, self.git('rev-parse', 'HEAD').strip(), len(self.approvals)),
                         (size, sha, approvals))

    def test_a_partial_end_write_is_refused_before_the_journal_is_read_again(self):
        journal = self.journal()
        adapter = self.adapter(journal=journal)
        executor = self.executor(adapter=adapter)
        real_append, real_write = journal.append, os.write

        def partial(fd, data):
            real_write(fd, data[:len(data) // 2])
            raise OSError(28, 'injected')

        def append(event, **kw):
            if event == 'end' and kw['operation_id'].endswith('commit-a1'):
                with patch.object(os, 'write', partial):
                    return real_append(event, **kw)
            return real_append(event, **kw)

        with patch.object(journal, 'append', append):
            with self.assertRaises(OSError):
                executor.commit()
        # a torn tail would make a re-read report JOURNAL_TORN_TAIL: the refusal must come first, on every entry
        self.rejected(executor._reconcile, 'JOURNAL_APPEND_FAILED')
        self.rejected(executor.commit, 'JOURNAL_APPEND_FAILED')
        self.rejected(adapter.recover, 'JOURNAL_APPEND_FAILED')

    def failed_journal(self):
        journal = self.journal()
        with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
            with self.assertRaises(OSError):
                journal.append('denied', operation_id='x1', operation='stage', intent_sha256='a' * 64,
                               reason='REASON', authorization_id='a1')
        self.assertTrue(journal.failed)
        return journal

    def test_remote_step_on_a_failed_journal_observes_writes_and_mutates_nothing(self):
        journal = self.failed_journal()
        remote, trap = object(), AssertionError('nothing may run')
        executor = Executor(self.repo, self.plan, self.approve, SimpleJournal(), remote,
                            git_adapter=self.adapter(journal=journal))
        calls = []
        step = lambda: executor._remote_step('push', {'head_sha': 'a' * 40}, lambda: calls.append('observe'),
                                             lambda actual: calls.append('mutate'), lambda actual: False)
        self.rejected(step, 'JOURNAL_APPEND_FAILED')
        self.assertEqual(calls, [])

    def test_an_adapter_free_executor_refuses_a_failed_native_journal_it_holds(self):
        journal = self.failed_journal()
        executor = Executor(self.repo, self.plan, self.approve, journal, None)
        with patch.object(executor, '_git', side_effect=AssertionError('no Git process may be launched')):
            self.rejected(lambda: executor.prove_commit('a' * 40), 'JOURNAL_APPEND_FAILED')
            self.rejected(executor.commit, 'JOURNAL_APPEND_FAILED')
        healthy = ng.Journal(self.jpath.with_name('healthy.jsonl'), self.request['repository'], self.repo)
        self.addCleanup(healthy.close)
        self.rejected(lambda: Executor(self.repo, self.plan, self.approve, healthy, None).prove_commit(self.base),
                      'COMMIT_IDENTITY_MISMATCH')  # healthy: the guard lets it through to the real check

    def test_a_conforming_host_journal_with_an_unrelated_failed_member_is_not_refused(self):
        class Host(SimpleJournal):
            def failed(self):  # an unrelated method of the host's own: not the native append-failure state
                return False

        executor = Executor(self.repo, self.plan, self.approve, Host(), None)
        self.rejected(lambda: executor.prove_commit(self.base), 'COMMIT_IDENTITY_MISMATCH')  # past the guard

    def test_load_is_refused_on_a_failed_journal_before_it_can_repair(self):
        journal = self.failed_journal()
        with patch.object(os, 'ftruncate', side_effect=AssertionError('no truncate')), \
                patch.object(os, 'fsync', side_effect=AssertionError('no sync')):
            self.rejected(lambda: journal._load(True), 'JOURNAL_APPEND_FAILED')

    # ---- I4.2b contract: fresh load after a failed append; recorded completion is not an observed effect ----
    def drop_last_line(self):
        self.journals[-1].close()
        lines = self.jpath.read_bytes().splitlines(keepends=True)
        self.jpath.write_bytes(b''.join(lines[:-1]))
        return lines[-1]

    def test_fresh_load_after_a_failed_commit_sync_never_commits_twice_whether_the_end_survives_or_not(self):
        for lost in (False, True):
            with self.subTest(trailing_end='lost' if lost else 'survives'):
                self.setUp()
                journal = self.journal()
                executor = self.executor(adapter=self.adapter(journal=journal))
                with self.sync_fails_on_end(journal, 'commit'):
                    with self.assertRaises(OSError):
                        executor.commit()
                self.assertTrue(journal.failed)  # the injected sync failure really happened
                sha, approvals = self.git('rev-parse', 'HEAD').strip(), len(self.approvals)
                tail = json.loads(self.jpath.read_bytes().splitlines()[-1])  # written, unconfirmed
                self.assertEqual(tail['event'], 'end')
                self.assertTrue(tail['operation_id'].endswith('commit-a1'), tail)
                if lost:
                    self.assertEqual(json.loads(self.drop_last_line()), tail)
                    self.assertNotEqual(json.loads(self.jpath.read_bytes().splitlines()[-1]), tail)
                else:
                    journal.close()
                fresh = self.executor(adapter=self.adapter(journal=self.journal()))
                self.assertEqual(fresh.commit(), sha)  # observed in Git, whatever the journal kept
                self.assertEqual((self.git('rev-list', '--count', 'HEAD').strip(), len(self.approvals)), ('2', approvals))
                self.assertEqual([i['operation'] for i in self.native], ['stage', 'commit'])

    def test_a_recorded_end_without_the_observed_commit_is_never_success(self):
        executor = self.executor()
        executor.commit()
        self.journals[-1].close()
        self.git('reset', '--soft', self.base)  # HEAD goes back, the staged change stays: replay is reached, not an earlier refusal
        self.assertIn('"end"', self.jpath.read_text())  # the journal still records the commit as applied
        approvals, natives = len(self.approvals), len(self.native)
        fresh = self.executor(adapter=self.adapter(journal=self.journal()))
        with self.assertRaises(d.Rejected) as context:
            fresh.commit()
        self.assertEqual(str(context.exception), 'COMMIT_NOT_OBSERVED')
        # observed existing behavior: the host is asked once more for the commit intent before replay is reached;
        # no native authorization is issued, nothing is committed, and success is refused by observation
        self.assertEqual([i['operation'] for i in self.approvals[approvals:]], ['commit'])
        self.assertEqual((self.git('rev-parse', 'HEAD').strip(), len(self.native)), (self.base, natives))

    def test_a_healthy_journal_keeps_its_same_object_behavior(self):
        journal = self.journal()
        adapter = self.adapter(journal=journal)
        executor = self.executor(adapter=adapter)
        sha = executor.commit()
        self.assertFalse(journal.failed)
        self.assertEqual((executor.commit(), adapter.recover()), (sha, {}))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')

    def test_committed_delivery_recovers_idempotently_after_pack_refs(self):
        adapter = self.adapter()
        real = adapter._run
        blind = [False]

        def blind_commit(*argv, **kw):
            if blind[0]:
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')
            result = real(*argv, **kw)
            if argv[0] == 'commit':
                blind[0] = True
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')
            return result

        with patch.object(adapter, '_run', blind_commit):
            self.rejected(self.executor(adapter).commit, 'GIT_OUTCOME_UNKNOWN')
        sha = self.git('rev-parse', 'HEAD').strip()
        self.assertNotEqual(sha, self.base)
        self.git('pack-refs', '--all')
        self.assertFalse((self.repo / '.git' / 'refs' / 'heads' / 'feature' / 'test').exists())
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        self.assertEqual(self.executor(fresh).commit(), sha)
        self.assertEqual(self.executor(self.reopen()).commit(), sha)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.journals[-1].unresolved(), [])

    def test_ambiguous_pending_commit_after_pack_refs_stays_unresolved_without_replay(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        commit_id = self.plan['digest'] + '-commit-a1'
        sha = self.foreign_commit(b'foreign\n')
        self.git('pack-refs', '--all')
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])

    def test_detached_head_after_pack_refs_rejects_without_mutation(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        commit_id = self.plan['digest'] + '-commit-a1'
        self.git('pack-refs', '--all')
        subprocess.run(['git', '-C', str(self.repo), 'checkout', '--detach', self.base],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        recorded = self.journals[-1].path.read_bytes()
        self.rejected(self.executor(fresh).commit, 'BRANCH_CHANGED')  # unobservable: nothing is recorded
        self.assertEqual(self.journals[-1].path.read_bytes(), recorded)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '1')
        self.assertEqual(self.journals[-1].unresolved(), [commit_id])

    def test_approved_branch_creation_then_delivery_on_the_new_branch(self):
        adapter = self.adapter()
        created = adapter.create_branch('host-branch-1', 'feature/native', self.base)
        self.assertEqual(created['status'], 'APPLIED')
        request = copy.deepcopy(self.request)
        request.update(expected_branch='feature/native')
        request['remote']['expected_ref'] = 'refs/heads/feature/native'
        plan, _ = d.plan(self.repo, request)
        sha = self.executor(adapter, plan).commit()
        self.assertEqual(self.git('branch', '--show-current').strip(), 'feature/native')
        self.assertEqual(self.git('rev-parse', 'feature/native').strip(), sha)
        self.assertEqual(self.git('rev-parse', 'feature/test').strip(), self.base)
        self.assertEqual([e['event'] for e in self.journals[0].entries], ['header'] + ['begin', 'end'] * 3)

    # ---- Authorization ----
    def test_executor_approval_denial_never_reaches_the_adapter(self):
        for operation in ('stage', 'commit'):
            self.denied = {operation}
            self.rejected(self.executor(self.adapter(journal=self.reuse())).commit, 'APPROVAL_REQUIRED')
        # The commit-denied run staged under approval; the stage-denied run did not.
        self.assertEqual([i['operation'] for i in self.native], ['stage'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def reuse(self):
        if self.journals:
            self.journals[-1].close()
        return self.journal()

    def test_adapter_authorization_is_independent_and_not_implied(self):
        self.native_answer = None
        self.rejected(self.executor().commit, 'AUTHORIZATION_DENIED')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        self.assertEqual([a['operation'] for a in self.approvals], ['stage'])  # executor approval did not authorize the adapter
        self.assertEqual([e['reason'] for e in self.journals[0].entries if e['event'] == 'denied'], ['AUTHORIZATION_DENIED'])
        silent = ng.GitAdapter(self.repo, self.request['repository'], 'feature/test', IDENTITY, self.reuse(), allow=OPS)
        self.rejected(self.executor(silent).commit, 'AUTHORIZATION_UNAVAILABLE')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')

    def test_adapter_allowlist_denial_after_stage_allows_explicit_resume(self):
        self.rejected(self.executor(self.adapter(allow=('stage',))).commit, 'OPERATION_NOT_ALLOWED')
        self.assertEqual(self.git('diff', '--cached', '--name-only').split(), ['a.txt'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        fresh = self.adapter(journal=self.reuse())
        sha = self.executor(fresh).commit()
        self.assertEqual(self.git('rev-parse', 'HEAD^').strip(), self.base)
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        # Stage was already applied: resumed without a second stage approval or authorization.
        self.assertEqual([i['operation'] for i in self.native], ['stage', 'commit'])
        # The executor re-approved the commit it had already approved; stage was not re-approved.
        self.assertEqual([a['operation'] for a in self.approvals], ['stage', 'commit', 'commit'])

    # ---- Idempotence and recovery ----
    def test_duplicate_execution_replays_without_new_effects(self):
        sha = self.executor().commit()
        approvals, intents = len(self.approvals), len(self.native)
        fresh = self.reopen()
        self.assertEqual(self.executor(fresh).commit(), sha)
        self.assertEqual(self.executor(fresh).commit(), sha)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(len([e for e in self.journals[-1].entries if e['event'] == 'begin']), 2)

    def test_interrupted_commit_is_reconciled_not_repeated(self):
        adapter = self.adapter()
        with self.lose_end(adapter.journal, 'commit'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        crashed = self.git('rev-parse', 'HEAD').strip()
        self.assertNotEqual(crashed, self.base)
        approvals, intents = len(self.approvals), len(self.native)
        fresh = self.reopen()
        self.assertEqual(self.executor(fresh).commit(), crashed)
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.journals[-1].entries[-1]['status'], 'RECONCILED_APPLIED')
        self.assertEqual(self.journals[-1].unresolved(), [])

    def test_interrupted_stage_recovers_then_needs_explicit_new_attempt(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'add'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        fresh = self.reopen()
        self.rejected(self.executor(fresh).commit, 'OPERATION_NOT_APPLIED')
        self.assertEqual(self.journals[-1].entries[-1]['status'], 'RECONCILED_NOT_APPLIED')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        # No automatic retry; an owner-chosen new attempt uses new operation ids and fresh approvals.
        sha = self.executor(fresh, attempt=2).commit()
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        ids = [e['operation_id'] for e in self.journals[-1].entries if e['event'] == 'begin']
        self.assertEqual(ids[-2:], [self.plan['digest'] + '-stage-a2', self.plan['digest'] + '-commit-a2'])

    def test_ambiguous_recovery_blocks_everything(self):
        adapter = self.adapter()
        with self.crash_before(adapter, 'add'):
            with self.assertRaises(RuntimeError):
                self.executor(adapter).commit()
        (self.repo / 'surprise.txt').write_text('x')
        self.git('add', 'surprise.txt')
        fresh = self.reopen()
        approvals, intents = len(self.approvals), len(self.native)
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
        self.rejected(self.executor(fresh, attempt=2).commit, 'RECOVERY_AMBIGUOUS')
        self.assertEqual((len(self.approvals), len(self.native)), (approvals, intents))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.git('diff', '--cached', '--name-only').split(), ['surprise.txt'])

    def test_unobservable_stage_outcome_is_reconciled_then_delivery_resumes(self):
        adapter = self.adapter()
        real = adapter._run
        state = {'lost': False}

        def run(*argv, **kw):
            if state['lost']:
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')  # Git can no longer be observed
            if argv[0] == 'add':
                real(*argv, **kw)  # the add applies ...
                state['lost'] = True
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')  # ... but its outcome is lost
            return real(*argv, **kw)
        with patch.object(adapter, '_run', run):
            self.rejected(self.executor(adapter).commit, 'GIT_OUTCOME_UNKNOWN')
        journal = self.journals[0]
        stage_id = self.plan['digest'] + '-stage-a1'
        self.assertEqual((journal.operation(stage_id)[0], journal.unresolved()), ('pending', [stage_id]))
        self.assertEqual(self.git('diff', '--cached', '--name-only').split(), ['a.txt'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        # A later executor reconciles by observation, resumes at commit and never repeats the stage.
        sha = self.executor(adapter).commit()
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        self.assertEqual(self.git('rev-parse', 'HEAD^').strip(), self.base)
        self.assertEqual([a['operation'] for a in self.approvals], ['stage', 'commit'])
        self.assertEqual([i['operation'] for i in self.native], ['stage', 'commit'])
        self.assertEqual(journal.unresolved(), [])

    def test_failed_git_operation_is_not_retried(self):
        # An untracked, ignored file makes `git add` fail after approval.
        self.git('checkout', '--', 'a.txt')
        (self.repo / '.gitignore').write_text('ignored.txt\n')
        self.git('add', '.gitignore')
        self.git('commit', '-m', 'ignore rules')
        (self.repo / 'ignored.txt').write_text('x')
        head = self.git('rev-parse', 'HEAD').strip()
        request = copy.deepcopy(self.request)
        request.update(base_sha=head, head_sha=head, authorized_files=['ignored.txt'])
        plan, _ = d.plan(self.repo, request)
        calls = []
        adapter = self.adapter()
        real = adapter._run

        def spy(*argv, **kw):
            calls.append(argv[0])
            return real(*argv, **kw)
        with patch.object(adapter, '_run', spy):
            self.rejected(self.executor(adapter, plan).commit, 'GIT_FAILED')
            adds, approvals = calls.count('add'), len(self.approvals)
            self.rejected(self.executor(adapter, plan).commit, 'OPERATION_ID_REUSED')
        self.assertEqual((adds, calls.count('add')), (1, 1))
        self.assertEqual(len(self.approvals), approvals)  # refused before any new approval
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), head)
        end = [e for e in self.journals[0].entries if e['event'] == 'end'][-1]
        self.assertEqual((end['result'], end['detail']), ('failed', 'GIT_FAILED'))

    # ---- Corruption and drift ----
    def test_journal_corruption_is_detected_before_any_mutation(self):
        executor = self.executor()
        with open(self.jpath, 'ab') as stream:
            stream.write(b'{"forged":true}\n')
        self.rejected(executor.commit, 'JOURNAL_INVALID')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        self.assertEqual((self.approvals, self.native), ([], []))

    def test_tampered_journal_cannot_be_reopened(self):
        self.executor().commit()
        self.journals[0].close()
        data = self.jpath.read_bytes()
        self.jpath.write_bytes(data.replace(b'"applied"', b'"failed"', 1))
        with self.assertRaises(d.Rejected):
            ng.Journal(self.jpath, self.request['repository'], self.repo)

    def test_repository_drift_is_rejected_before_and_between_approvals(self):
        (self.repo / 'a.txt').write_text('drift')
        self.rejected(self.executor().commit, 'SNAPSHOT_CHANGED')
        self.assertEqual((self.approvals, self.native), ([], []))
        (self.repo / 'a.txt').write_text('after')

        def drift(intent):
            self.approvals.append(intent)
            (self.repo / 'a.txt').write_text('changed during approval')
            return True
        self.rejected(self.executor(self.reuse_adapter(), approve=drift).commit, 'SNAPSHOT_CHANGED')
        self.assertEqual(self.native, [])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        (self.repo / 'a.txt').write_text('after')

        def native_drift(intent):
            self.native.append(intent)
            (self.repo / 'a.txt').write_text('changed during native approval')
            return 'native-auth-x'
        adapter = self.adapter(journal=self.reuse(), authorizer=native_drift)
        self.rejected(self.executor(adapter).commit, 'FILE_INTEGRITY_FAILED')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def reuse_adapter(self):
        return self.adapter(journal=self.reuse())

    def test_staged_drift_between_stage_and_commit_is_rejected(self):
        def approve(intent):
            self.approvals.append(intent)
            if intent['operation'] == 'commit':
                (self.repo / 'x.txt').write_text('x')
                self.git('add', 'x.txt')
            return True
        self.rejected(self.executor(approve=approve).commit, 'SNAPSHOT_CHANGED')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    # ---- Wiring and boundaries ----
    def test_adapter_must_match_repository_branch_and_type(self):
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        mismatches = (
            ng.GitAdapter(self.repo, 'https://example.invalid/x/y', 'feature/test', IDENTITY,
                          ng.Journal(self.jpath.with_name('a.jsonl'), 'https://example.invalid/x/y', self.repo), allow=OPS),
            ng.GitAdapter(self.repo, self.request['repository'], 'other-branch', IDENTITY,
                          ng.Journal(self.jpath.with_name('b.jsonl'), self.request['repository'], self.repo), allow=OPS),
            ng.GitAdapter(other, self.request['repository'], 'feature/test', IDENTITY,
                          ng.Journal(self.jpath.with_name('c.jsonl'), self.request['repository'], other), allow=OPS),
        )
        for adapter in mismatches:
            adapter.journal.close()
            self.rejected(lambda a=adapter: self.executor(a), 'ADAPTER_MISMATCH')

        class Fake:
            repo, repository, branch = self.repo, self.request['repository'], 'feature/test'
        self.rejected(lambda: self.executor(Fake()), 'INVALID_ADAPTER')
        for attempt in (0, 10, '1', 1.0, True):
            self.rejected(lambda a=attempt: self.executor(self.reuse_adapter(), attempt=a), 'INVALID_ADAPTER')
        # A planned deletion cannot be executed by the adapter and must not degrade silently.
        (self.repo / 'a.txt').unlink()
        deleting, _ = d.plan(self.repo, self.request)
        self.assertIsNone(deleting['authorized_state']['a.txt'])
        self.rejected(lambda: self.executor(self.reuse_adapter(), deleting), 'ADAPTER_UNSUPPORTED_DELETION')

    def test_executor_runs_no_mutating_git_itself_when_an_adapter_is_injected(self):
        seen = []
        real = Executor._git

        def spy(self, *args):
            seen.append(args[0])
            return real(self, *args)
        with patch.object(Executor, '_git', spy):
            self.executor().commit()
        self.assertTrue(seen)
        self.assertFalse({'add', 'commit', 'switch', 'checkout', 'reset', 'push', 'fetch', 'update-ref'} & set(seen))

    def test_no_remote_effects_without_a_remote_double(self):
        self.rejected(self.executor().push, 'REMOTE_UNAVAILABLE')
        self.rejected(self.executor().pull_request, 'REMOTE_UNAVAILABLE')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual((self.approvals, self.native), ([], []))

    def test_default_path_without_adapter_is_unchanged(self):
        executor = Executor(self.repo, self.plan, self.approve, SimpleJournal())
        self.assertIsNone(executor.git_adapter)
        sha = executor.commit()
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
        self.assertEqual([a['operation'] for a in self.approvals], ['stage', 'commit'])


REAL_RUN = native.NativeRemote.run


class HostedDouble(native.NativeRemote):
    """Scripted hosted observations. Git transport is exercised separately with a bare remote."""

    def __init__(self, repo, request):
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            super().__init__(repo, request)
        self.mutations = []
        self.remote_head = None
        self.pr = None
        self.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        self.interrupt = None
        self.ref_drift = False
        self.rules_pages = None
        self.classic_protection = None

    @staticmethod
    def _check_id(name):
        return 100000 + sum((i + 1) * ord(ch) for i, ch in enumerate(name))

    @classmethod
    def _check_link(cls, name):
        return f'https://github.com/o/r/actions/runs/1/job/{cls._check_id(name)}'

    def _rollup_rows(self):
        rows = []
        if isinstance(self.ci_rows, list):
            for row in self.ci_rows:
                bucket = row.get('bucket')
                status = 'COMPLETED' if bucket in ('pass', 'fail', 'cancel', 'skipping') else 'IN_PROGRESS'
                conclusion = {'pass': 'SUCCESS', 'fail': 'FAILURE', 'cancel': 'CANCELLED',
                              'skipping': 'SKIPPED'}.get(bucket)
                link = row['link'] if 'link' in row else self._check_link(row['name'])
                rows.append({'__typename': 'CheckRun', 'name': row['name'], 'status': status,
                             'conclusion': conclusion, 'detailsUrl': link})
        return rows

    def gh_response(self, *args):
        if args[0] == 'repo':
            return dict(nameWithOwner='o/r', url='https://github.com/o/r', defaultBranchRef={'name': 'master'},
                        isArchived=False, viewerPermission='WRITE')
        if args[:2] == ('pr', 'list'):
            return [copy.deepcopy(self.pr)] if self.pr is not None else []
        if args[:2] == ('pr', 'view') and args[-1] == 'headRefOid,statusCheckRollup':
            return {'headRefOid': self.pr['headRefOid'] if self.pr else self.remote_head,
                    'statusCheckRollup': self._rollup_rows()}
        if args[0] == 'api':
            path = args[1].split('/', 3)[3]
            if path.startswith('rules/branches/'):
                if self.rules_pages is not None:
                    return self.rules_pages(path)
                return [{'type': 'required_status_checks',
                         'parameters': {'required_status_checks': [{'context': 'ci-gate', 'integration_id': 15368}]}}]
            if path.startswith('commits/') and '/check-runs' in path:
                head = path.split('/')[1]
                rows = []
                if isinstance(self.ci_rows, list):
                    for row in self.ci_rows:
                        bucket = row.get('bucket')
                        status = 'completed' if bucket in ('pass', 'fail', 'cancel', 'skipping') else 'in_progress'
                        conclusion = {'pass': 'success', 'fail': 'failure', 'cancel': 'cancelled',
                                      'skipping': 'skipped'}.get(bucket)
                        link = row['link'] if 'link' in row else self._check_link(row['name'])
                        rows.append({'id': self._check_id(row['name']), 'name': row['name'], 'status': status,
                                     'conclusion': conclusion, 'head_sha': head, 'html_url': link, 'details_url': link,
                                     'app': {'slug': 'github-actions', 'id': 15368}})
                return {'total_count': len(rows), 'check_runs': rows}
        raise AssertionError(args)

    def run(self, tool, args, **kwargs):
        if tool == self.git and args[:2] == ['config', '--get']:
            return subprocess.CompletedProcess(args, 1, b'', b'')
        if args[:2] == ['api', '-i'] and '/protection/required_status_checks' in args[2]:
            if callable(self.classic_protection):
                return self.classic_protection(args[2])
            if self.classic_protection is not None:
                body = json.dumps(self.classic_protection).encode()
                return subprocess.CompletedProcess(args, 0, b'HTTP/2.0 200\r\nContent-Type: application/json\r\n\r\n' + body, b'')
            body = json.dumps({'message': 'Branch not protected', 'status': '404'}).encode()
            return subprocess.CompletedProcess(
                args, 1, b'HTTP/2.0 404\r\nContent-Type: application/json\r\n\r\n' + body,
                b'gh: Branch not protected (HTTP 404)\n')
        if args[:2] == ['pr', 'checks']:
            if self.ref_drift:
                self.remote_head = 'f' * 40
            if isinstance(self.ci_rows, bytes):
                return subprocess.CompletedProcess(args, 1, b'', self.ci_rows)
            rows = [dict(row, link=row['link'] if 'link' in row else self._check_link(row['name']))
                    for row in self.ci_rows]
            return subprocess.CompletedProcess(args, 0, json.dumps(rows).encode(), b'')
        if args[:2] == ['pr', 'create']:
            self.mutations.append('create')
            pr = self.request['pull_request']
            for option in ('--draft', '--head=feature/test', '--base=master',
                           '--title=' + pr['title'], '--body=' + pr['body']):
                assert option in args
            self.pr = dict(number=42, url='https://github.com/o/r/pull/42', state='OPEN', isDraft=True,
                           isCrossRepository=False, headRefName=self.head, headRefOid=self.remote_head,
                           headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'},
                           baseRefName=pr['base'], title=pr['title'], body=pr['body'])
            if self.interrupt == 'create':
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(args, 0, b'', b'')
        raise AssertionError(args)

    def gh_json(self, *args):
        return self.gh_response(*args)

    def git_transport(self, *args, **kwargs):
        if args[0] == 'ls-remote':
            value = self.remote_head if args[-1] == self.ref_name else self.request['base_sha']
            return f'{value}\t{args[-1]}\n'.encode() if value is not None else b''
        if args[0] == 'merge-base':
            subprocess.run(['git', *args], cwd=self.repo, check=True)
            return b''
        raise AssertionError(args)

    def _guarded_push(self, destination, ref, sha, expected):
        assert self.remote_head == expected
        self.mutations.append('push')
        self.remote_head = sha
        if self.pr is not None:
            self.pr['headRefOid'] = sha
        if self.interrupt == 'push':
            raise KeyboardInterrupt


class NativeCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.repo = root / 'disposable'
        self.repo.mkdir()
        self.private = root / 'private'
        self.private.mkdir(mode=0o700)
        env = patch.dict(os.environ, {'PATH': os.defpath, 'HOME': self.tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.plan_path = self.private / 'plan.json'
        self.journal = self.private / 'journal.jsonl'
        self.git('init', '-b', 'feature/test')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('remote', 'add', 'origin', 'https://github.com/o/r.git')
        (self.repo / 'a.txt').write_text('before')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'baseline')
        self.base = self.git('rev-parse', 'HEAD').strip()
        (self.repo / 'a.txt').write_text('after')
        self.request = dict(repository='https://github.com/o/r', expected_branch='feature/test',
                            base_sha=self.base, head_sha=self.base, authorized_files=['a.txt'],
                            operations=['commit', 'push', 'pull_request'],
                            commit=dict(message='Change a', signing='forbidden'),
                            remote=dict(name='origin', destination='https://github.com/o/r.git',
                                        expected_ref='refs/heads/feature/test', expected_sha=None),
                            pull_request=dict(title='Change a', body='', base='master', draft=True),
                            required_ci=['ci-gate'], authorization_ref='MISSION=test', executor='test',
                            retry=dict(max_attempts=3, backoff_seconds=0))
        value, _ = d.plan(self.repo, self.request)
        self.plan_path.write_bytes(d.canonical(value))
        self.host = HostedDouble(self.repo, self.request)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode()

    def cli(self, *more, approvals='', tty=True, journal=None):
        stdin, stdout, stderr = io.StringIO(approvals), io.StringIO(), io.StringIO()
        with patch('kuwaken.delivery_native.NativeRemote', return_value=self.host), \
                patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            status = d.main(['execute', '--native', '--repo', str(self.repo), '--input', str(self.plan_path),
                             '--journal', str(journal or self.journal), '--author-name', IDENTITY[0],
                             '--author-email', IDENTITY[1], *more])
        return status, json.loads(stdout.getvalue()), stderr.getvalue()

    def test_cli_prepare_deliver_and_reconcile_pending_then_success(self):
        code, result, prompts = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['status']), (1, 'CI_PENDING'))
        self.assertEqual(prompts.count('Type YES'), 4)
        self.assertEqual(self.host.mutations, ['push', 'create'])
        sha = result['commit_sha']
        self.assertEqual((result['remote_sha'], self.git('rev-parse', 'HEAD').strip()), (sha, sha))
        self.assertEqual(result['pull_request'], 'https://github.com/o/r/pull/42')
        self.assertEqual(result['acceptance'], 'PENDING')
        self.assertEqual(d.load(Path(result['remote_journal']))['receipt'], result)
        self.host.ci_rows[0]['bucket'] = 'pass'
        code, result, prompts = self.cli('--candidate', sha, tty=False)
        self.assertEqual((code, result['status'], result['ci'], prompts), (0, 'DELIVERED', 'CI_PASS', ''))
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.host.pr.update(number=43, url='https://github.com/o/r/pull/43')
        code, result, prompts = self.cli('--candidate', sha, tty=False)
        self.assertEqual((code, result['reasons'], prompts), (2, ['PR_IDENTITY_MISMATCH'], ''))
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_lost_push_and_pr_replies_recover_without_replay(self):
        self.host.interrupt = 'push'
        self.assertEqual(self.cli(approvals='YES\n' * 3)[0], 3)
        self.assertEqual(self.host.mutations, ['push'])
        self.host.interrupt = 'create'
        code, _, prompts = self.cli(approvals='YES\n')
        self.assertEqual((code, prompts.count('Type YES')), (3, 1))
        self.assertEqual(self.host.mutations, ['push', 'create'])
        code, result, prompts = self.cli(tty=False)
        self.assertEqual((code, result['status'], prompts), (1, 'CI_PENDING', ''))
        data = d.load(Path(result['remote_journal']))
        self.assertEqual(list(data['steps'].values()), ['complete', 'complete'])
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_lost_push_without_observed_effect_blocks_replay(self):
        with patch.object(self.host, '_guarded_push', side_effect=KeyboardInterrupt) as push:
            self.assertEqual(self.cli(approvals='YES\n' * 3)[0], 3)
            code, result, prompts = self.cli(approvals='YES\n')
        self.assertEqual((code, result['reasons'], prompts), (2, ['REMOTE_OUTCOME_AMBIGUOUS'], ''))
        push.assert_called_once()
        self.assertEqual(self.host.mutations, [])

    def test_wrong_candidate_scope_destination_or_approval_cannot_mutate(self):
        code, result, _ = self.cli('--candidate', 'f' * 40, approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons']), (2, ['COMMIT_IDENTITY_MISMATCH']))
        code, result, _ = self.cli(tty=False)
        self.assertEqual((code, result['reasons']), (2, ['NON_INTERACTIVE_APPROVAL_REQUIRED']))
        self.host.remote_head = 'f' * 40
        code, result, _ = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons']), (2, ['REMOTE_CHANGED']))
        self.host.remote_head = None
        with patch.object(self.host, 'gh_json', return_value={'nameWithOwner': 'wrong/repo'}):
            code, result, _ = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons']), (2, ['GH_REPOSITORY_MISMATCH']))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.host.mutations, [])

    def probe(self, evidence=None, tty=True, missing=(), host=None):
        from kuwaken import preflight

        host = host or self.host
        stdin = io.StringIO()
        with patch('kuwaken.delivery_native.NativeRemote', return_value=host), \
                patch('kuwaken.preflight._validated_executable',
                      side_effect=lambda name: None if name in missing else Path('/bin') / name), \
                patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty):
            lines = preflight._delivery_lines('o/r', str(evidence or self.private))
        facts = dict(line.split('=', 1) for line in lines if not line.startswith('note='))
        return facts, '\n'.join(lines)

    def test_delivery_preflight_derives_profiles_without_mutation(self):
        def profile(**kwargs):
            return self.probe(**kwargs)[0]['classification.delivery.profile']

        def remote(**changes):
            host = HostedDouble(self.repo, self.request)
            value = dict(host.gh_response('repo'), **changes)
            host.gh_json = lambda *args: value
            return host

        self.assertEqual(profile(), 'NATIVE_DELIVER')
        self.assertEqual(profile(tty=False), 'NATIVE_HANDOFF')
        self.assertEqual(profile(missing=('gh',)), 'NATIVE_HANDOFF')
        self.assertEqual(profile(missing=('git',)), 'NATIVE_HANDOFF')
        self.assertEqual(profile(host=remote(viewerPermission='READ')), 'NATIVE_HANDOFF')
        self.assertEqual(profile(host=remote(isArchived=True)), 'NATIVE_HANDOFF')
        self.assertEqual(profile(host=remote(viewerPermission=None)), 'UNKNOWN')
        self.assertEqual(profile(host=remote(nameWithOwner='wrong/repo')), 'UNKNOWN')
        hooked = HostedDouble(self.repo, self.request)

        def configured():
            raise native.d.Rejected('NATIVE_CONFIGURED_HOOK')

        hooked.check_hooks = configured
        self.assertEqual(profile(host=hooked), 'NATIVE_HANDOFF')
        shared = Path(self.tmp.name) / 'shared'
        shared.mkdir(mode=0o755)
        shared.chmod(0o755)
        inside = self.repo / '.git' / 'evidence'
        inside.mkdir(mode=0o700)
        for directory in (shared, inside, Path(self.tmp.name) / 'absent'):
            facts, _ = self.probe(evidence=directory)
            self.assertEqual(facts['fact.delivery.evidence_directory'], 'NOT_SUPPORTED', directory)
            self.assertEqual(facts['classification.delivery.profile'], 'NATIVE_HANDOFF')
        self.assertEqual(list(self.private.iterdir()), [self.plan_path])
        self.assertEqual(self.host.mutations, [])

    def test_delivery_preflight_denied_readback_is_unknown_and_prints_no_output(self):
        host = HostedDouble(self.repo, self.request)
        secret = 'ghp_' + 'x' * 36
        host.gh_json = lambda *args: native.NativeRemote.gh_json(host, *args)
        original = host.run

        def run(tool, args, **kwargs):
            if tool == host.gh:
                with patch('kuwaken.delivery_native.subprocess.run',
                           return_value=subprocess.CompletedProcess(args, 1, secret.encode(), secret.encode())):
                    return REAL_RUN(host, tool, args, **kwargs)
            return original(tool, args, **kwargs)

        host.run = run
        facts, text = self.probe(host=host)
        self.assertEqual(facts['fact.delivery.repository_readback'], 'UNKNOWN')
        self.assertEqual(facts['classification.delivery.profile'], 'UNKNOWN')
        self.assertNotIn(secret, text)
        self.assertEqual(host.mutations, [])

    def test_default_preflight_never_builds_a_remote_and_delivery_arguments_pair(self):
        from kuwaken import preflight

        with patch('kuwaken.delivery_native.NativeRemote', side_effect=AssertionError('network path')):
            self.assertNotIn('delivery.profile', '\n'.join(preflight.run()))
        self.assertEqual(preflight.parse_arguments([]), ({}, []))
        self.assertEqual(preflight.parse_arguments(['--delivery', 'o/r', '--evidence', 'd']), ({}, [], ('o/r', 'd')))
        for bad in (['--delivery', 'o/r'], ['--evidence', 'd'], ['--delivery', 'o', '--evidence', 'd'],
                    ['--delivery', 'o/r', '--delivery', 'o/r', '--evidence', 'd']):
            self.assertIsNone(preflight.parse_arguments(bad), bad)

    def test_delivery_preflight_reports_capture_apart_from_execution(self):
        facts, _ = self.probe(tty=False)
        self.assertEqual(facts['classification.mission.capture'], 'NOT_SUPPORTED')
        self.assertEqual(facts['classification.mission.execution'], 'NATIVE_DELIVER')
        self.assertEqual(facts['classification.delivery.profile'], 'NATIVE_HANDOFF')

    def test_delivery_preflight_keeps_transport_read_apart_from_push_capability(self):
        facts, _ = self.probe()
        self.assertEqual(facts['fact.delivery.transport_readback'], 'OBSERVED')
        self.assertEqual(facts['fact.delivery.push_capability'], 'UNKNOWN')
        with patch.object(self.host, 'git_transport', side_effect=native.d.Rejected('NATIVE_COMMAND_FAILED')):
            facts, _ = self.probe()
        self.assertEqual(facts['fact.delivery.repository_readback'], 'OBSERVED')
        self.assertEqual(facts['fact.delivery.transport_readback'], 'UNKNOWN')
        self.assertEqual(facts['classification.delivery.profile'], 'UNKNOWN')
        self.assertEqual(self.host.mutations, [])

    def test_denied_transport_or_permission_mutates_nothing(self):
        def refused(reason, **patched):
            name, replacement = next(iter(patched.items()))
            with patch.object(self.host, name, side_effect=replacement):
                code, result, prompts = self.cli(approvals='YES\n' * 4)
            self.assertEqual((code, result['reasons'], prompts), (2, [reason], ''))
            self.assertEqual(self.host.mutations, [])
            self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
            self.assertFalse(self.journal.with_name(self.journal.name + '.remote.json').exists())

        denied = native.d.Rejected('NATIVE_COMMAND_FAILED')
        refused('NATIVE_COMMAND_FAILED', gh_json=denied)
        refused('NATIVE_COMMAND_FAILED', git_transport=denied)
        readonly = dict(self.host.gh_response('repo'), viewerPermission='READ')
        refused('GH_WRITE_CAPABILITY_UNVERIFIED', gh_json=lambda *args: readonly)

    def test_ci_failure_unknown_and_head_drift_are_distinct(self):
        code, result, _ = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['status']), (1, 'CI_PENDING'))
        self.host.ci_rows = b"no required checks reported on the 'feature/test' branch\n"
        self.assertEqual(self.cli(tty=False)[0], 1)
        self.host.ci_rows = b'authorization unavailable\n'
        self.assertEqual(self.cli(tty=False)[1]['status'], 'CI_UNKNOWN')
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'fail'}]
        self.assertEqual(self.cli(tty=False)[1]['status'], 'CI_FAILED')
        self.host.ci_rows[0]['bucket'] = 'pass'
        self.host.ref_drift = True
        self.assertEqual(self.cli(tty=False)[1]['reasons'], ['REMOTE_HEAD_CHANGED'])
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_conflicting_or_duplicate_pr_blocks_even_before_push(self):
        self.host.pr = {'state': 'CLOSED', 'number': 42}
        code, result, prompts = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons'], prompts), (2, ['PR_IDENTITY_MISMATCH'], ''))
        with patch.object(self.host, 'gh_json', side_effect=lambda *a: [{}, {}] if a[0] == 'pr'
                          else self.host.gh_response(*a)):
            code, result, prompts = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons'], prompts), (2, ['PR_AMBIGUOUS'], ''))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.host.mutations, [])

    def test_external_candidate_needs_no_local_commit_and_cannot_change_identity(self):
        self.git('commit', '-am', self.request['commit']['message'])
        sha = self.git('rev-parse', 'HEAD').strip()
        code, result, prompts = self.cli('--candidate', sha, approvals='YES\n' * 2)
        self.assertEqual((code, result['remote_sha'], prompts.count('Type YES')), (1, sha, 2))
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.git('commit', '--amend', '--no-edit', '--date', '2001-01-01T00:00:00+00:00')
        other = self.git('rev-parse', 'HEAD').strip()
        self.assertNotEqual(other, sha)
        code, result, prompts = self.cli('--candidate', other, approvals='YES\n' * 2)
        self.assertEqual((code, result['reasons'], prompts), (2, ['REMOTE_JOURNAL_BINDING_MISMATCH'], ''))
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_existing_ref_push_reuses_exact_draft(self):
        self.git('commit', '--allow-empty', '-m', 'previous candidate')
        old = self.git('rev-parse', 'HEAD').strip()
        request = copy.deepcopy(self.request)
        request.update(base_sha=old, head_sha=old)
        request['remote']['expected_sha'] = old
        self.plan_path.write_bytes(d.canonical(d.plan(self.repo, request)[0]))
        self.host = HostedDouble(self.repo, request)
        self.host.remote_head = old
        self.host.run('/bin/gh', ['pr', 'create', '--draft', '--head=feature/test', '--base=master',
                                  '--title=Change a', '--body='])
        self.host.mutations.clear()
        code, result, prompts = self.cli(approvals='YES\n' * 3)
        self.assertEqual((code, result['status'], prompts.count('Type YES')), (1, 'CI_PENDING', 3))
        self.assertEqual(self.host.mutations, ['push'])

    def test_unsafe_journal_and_configured_hooks_block(self):
        local_journal = self.repo / 'private'
        local_journal.mkdir(mode=0o700)
        code, result, _ = self.cli(journal=local_journal / 'no', approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons']), (2, ['JOURNAL_INSIDE_REPOSITORY']))
        with patch.object(self.host, 'run', return_value=subprocess.CompletedProcess([], 0, b'/hooks', b'')):
            code, result, _ = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, result['reasons']), (2, ['NATIVE_CONFIGURED_HOOK']))
        self.assertEqual(self.host.mutations, [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_push_guard_against_real_receive_pack_and_cleanup(self):
        bare = Path(self.tmp.name) / 'bare.git'
        self.git('init', '--bare', str(bare))
        self.git('commit', '-am', 'Change a')
        moved = self.git('rev-parse', 'HEAD').strip()
        self.git('commit', '--allow-empty', '-m', 'Descendant')
        candidate = self.git('rev-parse', 'HEAD').strip()
        ref = self.request['remote']['expected_ref']
        self.git('push', str(bare), moved + ':' + ref)
        # Exercise the production subprocess, guard and Git argument templates with a local receiver.
        with patch('kuwaken.delivery_native.shutil.which', side_effect=[shutil.which('git'), '/unused/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
        with self.assertRaisesRegex(d.Rejected, 'NATIVE_COMMAND_FAILED'):
            remote._guarded_push(str(bare), ref, candidate, self.base)
        self.assertEqual(self.git('ls-remote', str(bare), ref).split()[0], moved)
        remote._guarded_push(str(bare), ref, candidate, moved)
        self.assertEqual(self.git('ls-remote', str(bare), ref).split()[0], candidate)
        # Deletion goes through the same guard: a stale expected tip is refused and nothing is forced.
        with self.assertRaisesRegex(d.Rejected, 'NATIVE_COMMAND_FAILED'):
            remote._guarded_push(str(bare), ref, '0' * 40, moved)
        self.assertEqual(self.git('ls-remote', str(bare), ref).split()[0], candidate)
        remote._guarded_push(str(bare), ref, '0' * 40, candidate)
        self.assertEqual(self.git('ls-remote', str(bare), ref), '')
        self.assertEqual(list(self.private.glob('kuwaken-push-*')), [])


class RealAdapterLaunchTests(unittest.TestCase):
    """The real adapter asks its authority immediately before creating any mutating process."""
    git = NativeCLITests.git

    def setUp(self):
        NativeCLITests.setUp(self)
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(self.repo, self.request, self.private)
        self.calls, self.asked, self.frames = [], [], []
        self.remote.requires_authority, self.remote.authority = True, self.authority
        self.remote.check_base = lambda sha: None
        self.remote.ref = lambda *a: self.sha
        self.remote.find_pr = lambda identity: None
        self.remote.check_hooks = lambda: None
        self.sha = 'a' * 40
        self.expired = False

    def authority(self):
        self.asked.append(len(self.calls))  # how many processes already existed when authority was asked
        frame = sys._getframe(2)  # authority <- _authorize <- the caller that asks
        self.frames.append((frame.f_code.co_name, dict(frame.f_locals)))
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
            elif action == 'create_pr':
                self.remote.create_pr(self.remote.identity(self.sha))
            elif action == 'push':
                self.remote._guarded_push(self.remote.destination, self.remote.ref_name, self.sha, None)
            else:
                self.remote.delete_ref(self.sha)

    MUTATING = {'ready': ('pr', 'ready'), 'merge': ('pr', 'merge'), 'create_pr': ('pr', 'create'),
                'push': ('push',), 'delete_ref': ('push',)}

    def mutating(self, action):
        return [c for c in self.calls if all(w in c for w in self.MUTATING[action])]

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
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
                        self.assertEqual(self.mutating(action), [])  # no mutating process was ever created
                    else:  # healthy control: the same launch goes through, asked after everything before it
                        self.launch(action)
                        self.assertEqual(len(self.mutating(action)), 1)
                        self.assertEqual(self.asked[-1], self.calls.index(self.mutating(action)[0]))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_authority_is_asked_after_argument_and_environment_preparation(self):
        for action, name, value in (('push', 'GIT_TERMINAL_PROMPT', '0'), ('merge', 'GH_PROMPT_DISABLED', '1')):
            self.calls.clear()
            self.frames.clear()
            with self.subTest(action=action):
                self.launch(action)
                caller, local = self.frames[-1]
                self.assertEqual(caller, 'run')  # asked from the launch boundary, not from a caller that precedes it
                prepared = [str(a) for a in local['argv']]  # already built when asked ...
                self.assertEqual(prepared, self.mutating(action)[0])  # ... and exactly what is then launched
                self.assertEqual(local['env'][name], value)  # the final environment, including the transport's own

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_missing_or_invalid_authority_fails_closed_without_a_process(self):
        for action in self.MUTATING:
            for authority in (None, 'not callable'):
                self.calls.clear()
                self.remote.authority = authority
                with self.subTest(action=action, authority=authority):
                    with self.assertRaisesRegex(d.Rejected, '^LAUNCH_AUTHORITY_MISSING$'):
                        self.launch(action)
                    self.assertEqual(self.mutating(action), [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_an_adapter_without_a_grant_still_launches_and_read_only_calls_never_ask(self):
        self.remote.requires_authority, self.remote.authority = False, None
        self.launch('ready')
        self.assertEqual(len(self.mutating('ready')), 1)
        self.remote.requires_authority, self.remote.authority = True, self.authority
        self.expired = True
        with patch('kuwaken.delivery_native.subprocess.run', self.fake_run):
            self.remote.run('/bin/gh', ['pr', 'view', '7'])  # an observation is not a mutating launch
        self.assertEqual(self.asked, [])


class DispatchMarkingTests(unittest.TestCase):
    """Only a failure that precedes process creation may be marked as not dispatched."""

    def setUp(self):
        request = dict(repository='https://github.com/o/r', expected_branch='feature/test', operations=['push'],
                       required_ci=[], remote={'destination': 'https://github.com/o/r', 'expected_sha': None,
                                               'expected_ref': 'refs/heads/feature/test'},
                       pull_request={'base': 'master', 'draft': True})
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(Path('.'), request)

    def raised(self, call):
        with self.assertRaises(d.Rejected) as caught:
            call()
        return str(caught.exception), isinstance(caught.exception, NotDispatched)

    def test_authority_refusal_is_before_launch_and_command_failures_are_not(self):
        def expired():
            raise d.Rejected('GRANT_EXPIRED')

        launched = []
        with patch('kuwaken.delivery_native.subprocess.run', side_effect=lambda *a, **k: launched.append(a)):
            self.remote.authority = expired
            self.assertEqual(self.raised(lambda: self.remote.run('/bin/git', ['push'], mutates=True)),
                             ('GRANT_EXPIRED', True))
        self.assertEqual(launched, [])
        self.remote.authority = None
        for failure, code in ((OSError(), 'NATIVE_COMMAND_OUTCOME_UNKNOWN'),
                              (subprocess.TimeoutExpired('git', 60), 'NATIVE_COMMAND_OUTCOME_UNKNOWN'),
                              (None, 'NATIVE_COMMAND_FAILED')):
            done = subprocess.CompletedProcess([], 1, b'', b'')
            with patch('kuwaken.delivery_native.subprocess.run', side_effect=failure, return_value=done):
                self.assertEqual(self.raised(lambda: self.remote.run('/bin/git', ['push'], mutates=True)),
                                 (code, False))

    def test_a_preparation_error_is_converted_for_delivery_only_never_for_branch_deletion(self):
        for sha, expected, kind in (('a' * 40, None, NotDispatched), ('0' * 40, 'a' * 40, PermissionError)):
            with patch('kuwaken.delivery_native.tempfile.TemporaryDirectory', side_effect=PermissionError), \
                    self.assertRaises(kind):
                self.remote._guarded_push(self.remote.destination, self.remote.ref_name, sha, expected)

    def test_the_push_guard_preflight_is_before_launch_and_the_push_itself_is_not(self):
        sha = 'a' * 40

        def fail(*args, **kwargs):
            raise d.Rejected('NATIVE_COMMAND_FAILED')

        arguments = (self.remote.destination, self.remote.ref_name, sha, None)
        with patch.object(self.remote, 'run', fail), patch.object(self.remote, 'git_transport') as transport:
            self.assertEqual(self.raised(lambda: self.remote._guarded_push(*arguments)),
                             ('NATIVE_COMMAND_FAILED', True))
        transport.assert_not_called()
        with patch.object(self.remote, 'run'), patch.object(self.remote, 'git_transport', fail):
            self.assertEqual(self.raised(lambda: self.remote._guarded_push(*arguments)),
                             ('NATIVE_COMMAND_FAILED', False))


class HostJournalContractTests(unittest.TestCase):
    def test_a_host_journal_with_its_own_clear_keeps_the_pending_intent_and_the_old_reason(self):
        class Host:
            steps, cleared = {}, 0
            read = lambda self, key: self.steps.get(key)

            def write(self, key, value):
                self.steps[key] = value

            def clear(self):  # unrelated to a pending step
                self.cleared += 1

        executor = Executor.__new__(Executor)
        executor.journal, executor.git_adapter, executor.remote = Host(), None, object()
        executor.plan, executor.request = {'digest': 'p'}, {'operations': ['push']}
        executor._intent = lambda *args: None
        executor._state = lambda: 'a'

        def refuse(actual):
            with before_launch():
                raise d.Rejected('REMOTE_CHANGED')

        with self.assertRaisesRegex(d.Rejected, '^REMOTE_OUTCOME_AMBIGUOUS$'):
            executor._remote_step('push', {'head_sha': 'a'}, lambda: None, refuse, lambda actual: False)
        self.assertEqual((executor.journal.steps, executor.journal.cleared), ({'p:push': 'pending'}, 0))


class RemoteIdentityTests(unittest.TestCase):
    """Remote evidence proves a commit only when it is internally consistent and names that commit."""
    git = NativeCLITests.git

    def setUp(self):
        NativeCLITests.setUp(self)
        with patch('kuwaken.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            self.remote = native.NativeRemote(self.repo, self.request, self.private)
        self.sha, self.tip = 'a' * 40, 'b' * 40

    @staticmethod
    def listing(count):  # distinct valid commits, none of them the candidate or the tip
        return [{'sha': '%040x' % (0x1000 + i)} for i in range(count)]

    def compare(self, status, base=None, merge_base=None, ahead=1, behind=0, total=None, commits=None, tip=None):
        tip = tip or self.tip
        total = ahead if total is None else total
        if commits is None:  # the commits of the tip side, oldest first, ending at the tip
            commits = self.listing(total - 1) + [{'sha': tip}] if total else []
        return {'status': status, 'base_commit': {'sha': base or self.sha},
                'merge_base_commit': {'sha': merge_base or self.sha}, 'ahead_by': ahead, 'behind_by': behind,
                'total_commits': total, 'commits': commits}

    def contains(self, value, tip=None, back=None):
        self.paths = []

        def api(path):
            self.paths.append(path)
            return value if len(self.paths) == 1 else back
        with patch.object(self.remote, 'ref', lambda *args: tip or self.tip), patch.object(self.remote, 'api', api):
            return self.remote.contains(self.sha, 'main')

    def reverse(self, **changes):
        value = {'status': 'behind', 'base_commit': {'sha': self.tip}, 'merge_base_commit': {'sha': self.sha},
                 'ahead_by': 0, 'behind_by': 300, 'total_commits': 0, 'commits': []}
        value.update(changes)
        return value

    def truncated(self):  # 300 commits ahead: GitHub lists 250 and the list cannot name the tip
        return self.compare('ahead', ahead=300, commits=self.listing(250))

    def test_a_complete_comparison_needs_no_second_call_and_a_truncated_one_is_confirmed_in_reverse(self):
        self.assertTrue(self.contains(self.compare('ahead')))
        self.assertEqual(self.paths, ['compare/%s...%s' % (self.sha, self.tip)])  # one call
        self.assertTrue(self.contains(self.compare('identical', ahead=0, tip=self.sha), tip=self.sha))
        self.assertEqual(len(self.paths), 1)
        self.assertFalse(self.contains(self.compare('behind', merge_base=self.tip, ahead=0, behind=2)))
        self.assertEqual(len(self.paths), 1)
        self.assertTrue(self.contains(self.truncated(), back=self.reverse()))  # healthy truncated containment
        self.assertEqual(self.paths, ['compare/%s...%s' % (self.sha, self.tip),
                                      'compare/%s...%s' % (self.tip, self.sha)])  # the exact immutable SHAs

    def test_the_cap_boundary_is_healthy_in_both_directions(self):
        full = self.compare('ahead', ahead=250, commits=self.listing(249) + [{'sha': self.tip}])
        self.assertTrue(self.contains(full))  # exactly the cap, complete, ends at the tip: no second call
        self.assertEqual(len(self.paths), 1)
        self.assertTrue(self.contains(self.compare('ahead', ahead=251, commits=self.listing(250)),
                                      back=self.reverse(behind_by=251)))  # one past the cap is truncated

    def test_forward_commit_identities_must_be_distinct_valid_and_on_the_head_side(self):
        other = 'c' * 40
        self.assertTrue(self.contains(self.compare('ahead', ahead=2, commits=[{'sha': other}, {'sha': self.tip}])))  # healthy
        for label, commits in (('tip twice', [{'sha': self.tip}, {'sha': self.tip}]),
                               ('duplicate before the tip', [{'sha': other}, {'sha': other}, {'sha': self.tip}]),
                               ('the candidate is listed', [{'sha': self.sha}, {'sha': self.tip}]),
                               ('entry without a sha', [{}, {'sha': self.tip}]),
                               ('entry sha is not an object id', [{'sha': 'xyz'}, {'sha': self.tip}]),
                               ('entry sha is not a string', [{'sha': 7}, {'sha': self.tip}])):
            with self.subTest(label):
                ahead = len(commits)
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    self.contains(self.compare('ahead', ahead=ahead, commits=commits))
        with self.subTest('duplicates in a truncated list'):
            with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                self.contains(self.compare('ahead', ahead=300, commits=[{'sha': other}] * 250), back=self.reverse())

    def test_a_list_outside_the_cap_contract_is_rejected_even_with_a_healthy_reverse_answer(self):
        other = 'c' * 40
        for label, commits in (('empty while 300 commits exist', []), ('251 entries', self.listing(251)),
                               ('300 entries ending at the tip', self.listing(299) + [{'sha': self.tip}])):
            with self.subTest(label):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    self.contains(self.compare('ahead', ahead=300, commits=commits), back=self.reverse())
                self.assertEqual(len(self.paths), 1)  # refused before any reverse call

    def test_a_truncated_comparison_without_coherent_reverse_evidence_is_rejected(self):
        other = 'c' * 40
        for label, back in (
                ('no reverse answer', None),
                ('not an object', []),
                ('reverse of a foreign tip', self.reverse(base_commit={'sha': other})),
                ('reverse merge base is another commit', self.reverse(merge_base_commit={'sha': other})),
                ('reverse merge base is the tip', self.reverse(merge_base_commit={'sha': self.tip})),
                ('reverse status is not behind', self.reverse(status='ahead')),
                ('reverse counts inconsistent', self.reverse(behind_by=299)),
                ('reverse says ahead', self.reverse(ahead_by=1)),
                ('reverse total_commits not zero', self.reverse(total_commits=1)),
                ('reverse commits missing', {k: v for k, v in self.reverse().items() if k != 'commits'}),
                ('reverse commits is an empty mapping', self.reverse(commits={})),
                ('reverse commits is an empty string', self.reverse(commits='')),
                ('reverse commits is none', self.reverse(commits=None)),
                ('reverse commits names a foreign commit', self.reverse(commits=[{'sha': other}])),
                ('reverse commits names the candidate', self.reverse(commits=[{'sha': self.sha}])),
                ('reverse count is a bool', self.reverse(ahead_by=False)),
                ('reverse count is a string', self.reverse(behind_by='300')),
                ('reverse without base_commit', {k: v for k, v in self.reverse().items() if k != 'base_commit'}),
                ('reverse without counts', {'status': 'behind', 'base_commit': {'sha': self.tip},
                                            'merge_base_commit': {'sha': self.sha}})):
            with self.subTest(label):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    self.contains(self.truncated(), back=back)

    def test_a_malformed_commits_collection_is_rejected_even_when_empty(self):
        for label, commits in (('empty mapping', {}), ('empty string', ''), ('none', None), ('a tuple', ())):
            with self.subTest(label):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    value = dict(self.compare('identical', ahead=0, tip=self.sha), commits=commits)  # set after the helper
                    self.contains(value, tip=self.sha)

    def test_a_coherent_comparison_decides_containment_in_all_four_shapes(self):
        self.assertTrue(self.contains(self.compare('ahead')))
        self.assertTrue(self.contains(self.compare('ahead', ahead=3)))
        self.assertTrue(self.contains(self.compare('identical', ahead=0, tip=self.sha), tip=self.sha))
        self.assertFalse(self.contains(self.compare('behind', merge_base=self.tip, ahead=0, behind=2)))  # healthy no
        self.assertFalse(self.contains(self.compare('diverged', merge_base='c' * 40, ahead=1, behind=2)))  # healthy no

    def test_contradictory_or_missing_identity_evidence_is_rejected_not_trusted(self):
        other = 'c' * 40
        drop = lambda value, key: {k: v for k, v in value.items() if k != key}
        for label, value, tip in (
                ('identical for a different tip', self.compare('identical', ahead=0, commits=[]), None),
                ('merge base is another commit', self.compare('ahead', merge_base=other), None),
                ('merge base is the tip', self.compare('ahead', merge_base=self.tip), None),
                ('compared from another commit', self.compare('ahead', base=other), None),
                ('ahead of itself', self.compare('ahead', tip=self.sha), self.sha),
                ('ahead with nothing ahead', self.compare('ahead', ahead=0, total=0, commits=[]), None),
                ('ahead yet behind', self.compare('ahead', ahead=1, behind=2), None),
                ('commit list names a different tip', self.compare('ahead', commits=[{'sha': other}]), None),
                ('ahead with zero total_commits', self.compare('ahead', total=0, commits=[]), None),
                ('total_commits differs from ahead_by', self.compare('ahead', ahead=2, total=3), None),
                ('complete list shorter than total', self.compare('ahead', ahead=2, commits=[{'sha': self.tip}]), None),
                ('list longer than total', self.compare('ahead', commits=[{'sha': other}, {'sha': self.tip}]), None),
                ('commits not a list', dict(self.compare('ahead'), commits={'sha': self.tip}), None),
                ('list over the 250 cap', self.compare('ahead', ahead=300, commits=self.listing(251)), None),
                ('whole 300-entry list ending at the tip',
                 self.compare('ahead', ahead=300, commits=self.listing(299) + [{'sha': self.tip}]), None),
                ('empty list while 300 commits exist', self.compare('ahead', ahead=300, commits=[]), None),
                ('empty list while one commit exists', self.compare('ahead', commits=[]), None),
                ('negative count', self.compare('ahead', ahead=-1), None),
                ('count not an integer', dict(self.compare('ahead'), ahead_by='1'), None),
                ('count is a bool', dict(self.compare('ahead'), ahead_by=True), None),
                ('behind with ahead commits', self.compare('behind', merge_base=self.tip, ahead=1, behind=1), None),
                ('behind with the wrong merge base', self.compare('behind', merge_base=other, ahead=0, behind=2), None),
                ('behind for the same commit', self.compare('behind', merge_base=self.sha, ahead=0, behind=1,
                                                            commits=[]), self.sha),
                ('diverged for the same commit', self.compare('diverged', merge_base=other, behind=1,
                                                              tip=self.sha), self.sha),
                ('diverged with merge base sha', self.compare('diverged', merge_base=self.sha, behind=1), None),
                ('diverged with merge base tip', self.compare('diverged', merge_base=self.tip, behind=1), None),
                ('no base_commit', drop(self.compare('ahead'), 'base_commit'), None),
                ('no merge_base_commit', drop(self.compare('ahead'), 'merge_base_commit'), None),
                ('no total_commits', drop(self.compare('ahead'), 'total_commits'), None),
                ('no commits', drop(self.compare('ahead'), 'commits'), None),
                ('no counts', {'status': 'ahead'}, None),
                ('unknown status', self.compare('unheard-of'), None),
                ('status not a string', dict(self.compare('ahead'), status=['ahead']), None),
                ('not an object', [], None)):
            with self.subTest(label):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    self.contains(value, tip)

    def answer(self, head):
        row = {'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
               'app': {'slug': 'github-actions', 'id': 15368}}
        if head is not None:
            row['head_sha'] = head
        return {'total_count': 1, 'check_runs': [row]}

    def rows(self, *pairs):
        return {'total_count': len(pairs), 'check_runs': [
            {'name': name, 'status': status, 'conclusion': conclusion, 'head_sha': self.sha,
             'app': {'slug': 'github-actions', 'id': 15368}}
            for name, status, conclusion in pairs]}

    def read(self, value, *names, unique=False):
        with patch.object(self.remote, 'api', lambda path: value):
            return self.remote.commit_checks(self.sha, list(names), unique=unique)

    def test_one_reader_maps_each_run_state_to_pass_fail_or_pending(self):
        for label, pairs, expect in (
                ('success', [('a', 'completed', 'success')], 'pass'),
                ('failure', [('a', 'completed', 'failure')], 'fail'),
                ('cancelled', [('a', 'completed', 'cancelled')], 'fail'),
                ('skipped counts as failing', [('a', 'completed', 'skipped')], 'fail'),
                ('neutral counts as failing', [('a', 'completed', 'neutral')], 'fail'),
                ('in progress', [('a', 'in_progress', None)], 'pending'),
                ('queued', [('a', 'queued', None)], 'pending'),
                ('missing, such as a legacy status the reader cannot see', [('b', 'completed', 'success')], 'pending'),
                ('namesakes all succeeded', [('a', 'completed', 'success')] * 2, 'pass'),
                ('namesakes one failed', [('a', 'completed', 'success'), ('a', 'completed', 'failure')], 'fail'),
                ('namesakes one still running', [('a', 'completed', 'success'), ('a', 'in_progress', None)], 'pending')):
            with self.subTest(label):
                self.assertEqual(self.read(self.rows(*pairs), 'a'), {'a': expect})

    def test_the_unique_option_refuses_a_required_name_reported_twice_and_nothing_else(self):
        twice = self.rows(('a', 'completed', 'success'), ('a', 'completed', 'success'), ('b', 'completed', 'success'))
        with self.assertRaisesRegex(d.Rejected, '^TRUNK_CHECK_AMBIGUOUS$'):
            self.read(twice, 'a', unique=True)
        with self.assertRaisesRegex(d.Rejected, '^TRUNK_CHECK_AMBIGUOUS$'):
            self.read(self.rows(('a', 'completed', 'failure'), ('a', 'completed', 'success')), 'a', unique=True)
        self.assertEqual(self.read(twice, 'b', unique=True), {'b': 'pass'})  # an unrelated namesake is not required
        self.assertEqual(self.read(twice, 'a'), {'a': 'pass'})  # tolerated when uniqueness is not required
        self.assertEqual(self.read(self.rows(('a', 'completed', 'failure')), 'a', unique=True), {'a': 'fail'})
        self.assertEqual(self.read(self.rows(('a', 'in_progress', None)), 'a', unique=True), {'a': 'pending'})

    def test_check_rows_for_another_commit_are_refused_by_both_readers(self):
        from kuwaken import mission_run
        readers = (lambda: self.remote.commit_checks(self.sha, ['ci-gate']),
                   lambda: self.remote.commit_checks(self.sha, ['ci-gate'], unique=True))
        for reader in readers:
            for head, expect in ((self.sha, {'ci-gate': 'pass'}), ('b' * 40, None), (None, None)):
                with self.subTest(head=head):
                    with patch.object(self.remote, 'api', lambda path: self.answer(head)):
                        if expect is None:
                            with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                                reader()
                        else:
                            self.assertEqual(reader(), expect)  # healthy control
            for label, value, expect in (('empty collection', {'total_count': 0, 'check_runs': []}, {'ci-gate': 'pending'}),
                                         ('mapping instead of a list', {'total_count': 0, 'check_runs': {}}, None),
                                         ('string instead of a list', {'total_count': 0, 'check_runs': ''}, None),
                                         ('no list', {'total_count': 0, 'check_runs': None}, None),
                                         ('count is a bool', {'total_count': True, 'check_runs': [
                                             {'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
                                              'head_sha': self.sha}]}, None)):
                with self.subTest(label):
                    with patch.object(self.remote, 'api', lambda path: value):
                        if expect is None:
                            with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                                reader()
                        else:
                            self.assertEqual(reader(), expect)  # healthy control: a well-formed empty answer
            rows = [{'name': 'ci-gate' if i == 0 else 'other-%d' % i, 'status': 'completed', 'conclusion': 'success',
                     'head_sha': self.sha, 'app': {'slug': 'github-actions', 'id': 15368}} for i in range(100)]
            with patch.object(self.remote, 'api', lambda path: {'total_count': 100, 'check_runs': rows}):
                self.assertEqual(reader(), {'ci-gate': 'pass'})  # exactly the page bound is healthy
            with patch.object(self.remote, 'api', lambda path: {'total_count': 101, 'check_runs': rows + [dict(rows[1], name='other-100')]}):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):  # one past per_page=100
                    reader()
            with patch.object(self.remote, 'api', lambda path: {'total_count': 2, 'check_runs': [
                    {'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha,
                     'app': {'slug': 'github-actions', 'id': 15368}}]}):
                with self.assertRaisesRegex(d.Rejected, '^CHECK_RUNS_INCOMPLETE$'):  # a well-formed partial page
                    reader()

    def test_mission_check_scope_01_ci_reconciles_non_ruleset_checks_on_exact_sha_and_producer(self):
        """MISSION-CHECK-SCOPE-01: checks bind unconditionally to exact SHA, authorized producer, and branch rules."""
        req = copy.deepcopy(self.request)
        req['required_ci'] = ['Analyze (actions)', 'Analyze (python)', 'ci-gate']
        remote = native.NativeRemote(self.repo, req)
        ci_link = 'https://github.com/o/r/actions/runs/100/job/1'
        pr_only_ruleset = subprocess.CompletedProcess(
            ['pr', 'checks'], 0, json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': ci_link}]).encode(), b'')
        no_classic = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/2.0 404\r\nContent-Type: application/json\r\n\r\n'
            + json.dumps({'message': 'Branch not protected', 'status': '404'}).encode(),
            b'gh: Branch not protected (HTTP 404)\n')

        def run_for(pr_result, classic_result=no_classic):
            def responder(tool, args, **kwargs):
                if args[:2] == ['api', '-i'] and '/protection/required_status_checks' in args[2]:
                    return classic_result
                return pr_result
            return responder

        rules_resp = [{'type': 'required_status_checks',
                       'parameters': {'required_status_checks': [{'context': 'ci-gate', 'integration_id': 15368}]}}]

        def api_for(rows, rules=rules_resp):
            def responder(path):
                if path.startswith('rules/branches/'):
                    return rules
                return {'total_count': len(rows), 'check_runs': rows}
            return responder

        good_app = {'slug': 'github-actions', 'id': 15368}
        ghas_app = {'slug': 'github-advanced-security', 'id': 57789}
        act_link = 'https://github.com/o/r/actions/runs/100/job/11'
        py_link = 'https://github.com/o/r/actions/runs/100/job/12'
        good_rows = [
            {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success',
             'head_sha': self.sha, 'html_url': act_link, 'app': good_app},
            {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'success',
             'head_sha': self.sha, 'html_url': py_link, 'app': good_app},
            {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
             'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
        ]
        pr_rollup_ok = {'headRefOid': self.sha, 'statusCheckRollup': [
            {'__typename': 'CheckRun', 'name': 'Analyze (actions)', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'detailsUrl': act_link},
            {'__typename': 'CheckRun', 'name': 'Analyze (python)', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'detailsUrl': py_link},
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'detailsUrl': ci_link},
        ]}

        def gh_for(rows, rules=rules_resp, rollup=pr_rollup_ok):
            def responder(*args):
                if args[:2] == ('pr', 'view') and args[-1] == 'headRefOid,statusCheckRollup':
                    return rollup
                if args[0] == 'api':
                    path = args[1].split('/', 3)[3]
                    if path.startswith('rules/branches/'):
                        return rules
                    return {'total_count': len(rows), 'check_runs': rows}
                raise AssertionError(args)
            return responder

        # Healthy case: ruleset --required only reports ci-gate, while commit check-runs prove all 3 on exact SHA.
        with patch.object(remote, 'run', side_effect=run_for(pr_only_ruleset)), \
                patch.object(remote, 'gh_json', side_effect=gh_for(good_rows)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_PASS')

        # Even when gh pr checks --required covers EVERY name, ci(sha=...) STILL binds to exact SHA & producer!
        req_single = copy.deepcopy(self.request)
        req_single['required_ci'] = ['ci-gate']
        remote_single = native.NativeRemote(self.repo, req_single)
        with patch.object(remote_single, 'run', side_effect=run_for(pr_only_ruleset)), \
                patch.object(remote_single, 'gh_json', side_effect=gh_for([
                    {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': 'f' * 40,
                     'html_url': ci_link, 'app': good_app}
                ])):
            self.assertEqual(remote_single.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Without sha binding, ci() fails closed CI_UNKNOWN (never CI_PASS).
        with patch.object(remote, 'run', side_effect=run_for(pr_only_ruleset)):
            self.assertEqual(remote.ci(139), 'CI_UNKNOWN')

        # Negative controls: omitted app, ruleset integration_id mismatch, unauthorized producer, wrong SHA,
        # ambiguous duplicate, cancelled, skipped, pending, missing.
        evil_app = {'slug': 'untrusted-bot', 'id': 99999}
        for label, bad_rows, expected_ci in (
            ('omitted app metadata', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
            ], 'CI_UNKNOWN'),
            ('ruleset integration_id mismatch (ghas instead of actions 15368)', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': ghas_app},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
            ], 'CI_UNKNOWN'),
            ('unauthorized producer', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': evil_app},
            ], 'CI_UNKNOWN'),
            ('wrong head_sha', [
                {'id': 1, 'name': name, 'status': 'completed', 'conclusion': 'success', 'head_sha': 'f' * 40, 'html_url': ci_link, 'app': good_app}
                for name in req['required_ci']
            ], 'CI_UNKNOWN'),
            ('ambiguous duplicate check run', good_rows + [
                {'id': 99, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': good_app},
            ], 'CI_UNKNOWN'),
            ('cancelled required check', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': act_link, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'cancelled', 'head_sha': self.sha, 'html_url': py_link, 'app': good_app},
            ], 'CI_FAILED'),
            ('skipped required check', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': act_link, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'completed', 'conclusion': 'skipped', 'head_sha': self.sha, 'html_url': py_link, 'app': good_app},
            ], 'CI_FAILED'),
            ('pending required check', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
                {'id': 11, 'name': 'Analyze (actions)', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': act_link, 'app': good_app},
                {'id': 12, 'name': 'Analyze (python)', 'status': 'in_progress', 'conclusion': None, 'head_sha': self.sha, 'html_url': py_link, 'app': good_app},
            ], 'CI_PENDING'),
            ('missing required check', [
                {'id': 1, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'html_url': ci_link, 'app': good_app},
            ], 'CI_UNKNOWN'),
        ):
            with self.subTest(label), patch.object(remote, 'run', side_effect=run_for(pr_only_ruleset)), \
                    patch.object(remote, 'gh_json', side_effect=gh_for(bad_rows)):
                self.assertEqual(remote.ci(139, sha=self.sha), expected_ci)

        # Direct commit_checks rejects BOTH unauthorized producer AND omitted app metadata explicitly.
        for bad in (
            [{'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha, 'app': evil_app}],
            [{'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success', 'head_sha': self.sha}],
        ):
            with patch.object(remote, 'api', return_value={'total_count': 1, 'check_runs': bad}):
                with self.assertRaisesRegex(d.Rejected, '^CHECK_PRODUCER_UNAUTHORIZED$'):
                    remote.commit_checks(self.sha, ['ci-gate'])

        # Ruleset --required failing MUST fail CI even when commit_checks would pass.
        pr_ruleset_failed = subprocess.CompletedProcess(
            ['pr', 'checks'], 1, json.dumps([{'name': 'ci-gate', 'bucket': 'fail', 'link': ci_link}]).encode(), b'')
        with patch.object(remote, 'run', side_effect=run_for(pr_ruleset_failed)), \
                patch.object(remote, 'api', side_effect=AssertionError('must not bypass ruleset failure')):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_FAILED')

    def test_f1_mandatory_sha_binding_no_shaless_ci_pass(self):
        """F1: ci() must NEVER return CI_PASS without an explicit valid candidate SHA, even when --required covers all names."""
        req = copy.deepcopy(self.request)
        req['required_ci'] = ['ci-gate']
        remote = native.NativeRemote(self.repo, req)
        pr_pass = subprocess.CompletedProcess(
            ['pr', 'checks'], 0,
            json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': 'https://github.com/o/r/runs/1'}]).encode(), b'')
        with patch.object(remote, 'run', return_value=pr_pass):
            self.assertEqual(remote.ci(139), 'CI_UNKNOWN')
            self.assertEqual(remote.ci(139, sha='not-a-sha'), 'CI_UNKNOWN')

    def test_f1_f2_f3_hardening_pagination_encoding_identity_and_classic_protection(self):
        """M-LIFECYCLE-01A hardening: F1 ruleset pagination/required-fields, F2 URL encoding, F3 link identity & classic protection."""
        req = copy.deepcopy(self.request)
        req['required_ci'] = ['ci-gate']
        remote = native.NativeRemote(self.repo, req)
        good_app = {'slug': 'github-actions', 'id': 15368}
        ghas_app = {'slug': 'github-advanced-security', 'id': 57789}
        ci_link = 'https://github.com/o/r/actions/runs/50/job/501'
        pr_pass = subprocess.CompletedProcess(
            ['pr', 'checks'], 0, json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': ci_link}]).encode(), b'')
        no_classic = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/2.0 404\r\nContent-Type: application/json\r\n\r\n'
            + json.dumps({'message': 'Branch not protected', 'status': '404'}).encode(),
            b'gh: Branch not protected (HTTP 404)\n')

        # F1a: Ruleset pagination fetches page 2 when page 1 has 100 rules; missing page-2 check blocks CI_PASS.
        seen_paths = []
        page1 = [{'type': 'deletion'} for _ in range(100)]
        page2 = [{'type': 'required_status_checks',
                  'parameters': {'required_status_checks': [{'context': 'page2-gate', 'integration_id': 15368}]}}]

        def paged_api(path):
            seen_paths.append(path)
            if path == 'rules/branches/master?per_page=100&page=1':
                return page1
            if path == 'rules/branches/master?per_page=100&page=2':
                return page2
            raise AssertionError(path)

        with patch.object(remote, 'api', side_effect=paged_api):
            self.assertEqual(remote.ruleset_integrations('master'), {'page2-gate': 15368})
        self.assertEqual(seen_paths, ['rules/branches/master?per_page=100&page=1',
                                      'rules/branches/master?per_page=100&page=2'])

        # F1b: Truncated ruleset (> MAX_RULESET_PAGES full pages) fails closed.
        with patch.object(remote, 'api', return_value=page1):
            with self.assertRaisesRegex(d.Rejected, '^RULESET_INCOMPLETE$'):
                remote.ruleset_integrations('master')

        # F1c: Rule of type required_status_checks missing 'required_status_checks' field fails closed GH_RESPONSE_INVALID.
        missing_field_rule = [{'type': 'required_status_checks', 'parameters': {'strict_required_status_checks_policy': True}}]
        with patch.object(remote, 'api', return_value=missing_field_rule):
            with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                remote.ruleset_integrations('master')

        # F1d: Missing, null, empty, or non-string ruleset 'type' fails closed; valid unknown rule type is preserved.
        for bad_rule in ({}, {'type': None}, {'type': ''}, {'type': 123}, {'type': ['deletion']}):
            with self.subTest(bad_rule=bad_rule), patch.object(remote, 'api', return_value=[bad_rule]):
                with self.assertRaisesRegex(d.Rejected, '^GH_RESPONSE_INVALID$'):
                    remote.ruleset_integrations('master')
        with patch.object(remote, 'api', return_value=[{'type': 'future_unknown_rule'}]):
            self.assertEqual(remote.ruleset_integrations('master'), {})

        # F2: Branch names with URL-significant characters (#, /) are strictly percent-encoded in both endpoints.
        seen_rules, seen_classic = [], []

        def enc_api(path):
            seen_rules.append(path)
            return []

        def enc_run(tool, args, **kwargs):
            seen_classic.append(args[2])
            return no_classic

        with patch.object(remote, 'api', side_effect=enc_api), patch.object(remote, 'run', side_effect=enc_run):
            self.assertEqual(remote.branch_check_policy('release/v1#rc'), {})
        self.assertEqual(seen_rules, ['rules/branches/release%2Fv1%23rc?per_page=100&page=1'])
        self.assertEqual(seen_classic, ['repos/o/r/branches/release%2Fv1%23rc/protection/required_status_checks'])

        # F3a: Exact CheckRun identity (html_url + id + __typename == CheckRun + PR coverage); NO details_url substitution.
        def ci_run_with(pr_res, classic_res=no_classic):
            def _r(tool, args, **kwargs):
                if args[:2] == ['api', '-i'] and '/protection/required_status_checks' in args[2]:
                    return classic_res
                return pr_res
            return _r

        default_rollup = {'headRefOid': self.sha, 'statusCheckRollup': [
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'detailsUrl': ci_link}]}

        def ci_gh_with(rows, rules=None, rollup=default_rollup):
            rules_val = [{'type': 'required_status_checks',
                          'parameters': {'required_status_checks': [{'context': 'ci-gate', 'integration_id': 15368}]}}] if rules is None else rules

            def _g(*args):
                if args[:2] == ('pr', 'view') and args[-1] == 'headRefOid,statusCheckRollup':
                    return rollup
                if args[0] == 'api':
                    path = args[1].split('/', 3)[3]
                    if path.startswith('rules/branches/'):
                        return rules_val
                    return {'total_count': len(rows), 'check_runs': rows}
                raise AssertionError(args)
            return _g

        # Matching details_url with MISMATCHED html_url or id MUST fail closed CI_UNKNOWN.
        mismatched_html_rows = [{'id': 999, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
                                 'head_sha': self.sha, 'html_url': 'https://github.com/o/r/actions/runs/99/job/999',
                                 'details_url': ci_link, 'app': good_app}]
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(mismatched_html_rows)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Matching html_url with MISMATCHED numeric id MUST fail closed CI_UNKNOWN.
        mismatched_id_rows = [{'id': 999, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
                               'head_sha': self.sha, 'html_url': ci_link, 'app': good_app}]
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(mismatched_id_rows)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # CheckRun vs legacy StatusContext confusion (even with copied targetUrl == ci_link) MUST fail closed CI_UNKNOWN!
        good_ci_row = [{'id': 501, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
                        'head_sha': self.sha, 'html_url': ci_link, 'app': good_app}]
        legacy_status_rollup = {'headRefOid': self.sha, 'statusCheckRollup': [
            {'__typename': 'StatusContext', 'context': 'ci-gate', 'state': 'SUCCESS', 'targetUrl': ci_link}]}
        mixed_status_rollup = {'headRefOid': self.sha, 'statusCheckRollup': [
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': ci_link},
            {'__typename': 'StatusContext', 'context': 'ci-gate', 'state': 'SUCCESS', 'targetUrl': ci_link}]}
        for bad_rollup in (legacy_status_rollup, mixed_status_rollup, {'headRefOid': 'f' * 40, 'statusCheckRollup': default_rollup['statusCheckRollup']}):
            with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass)), \
                    patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row, rollup=bad_rollup)):
                self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Empty or incomplete PR-required-check coverage MUST fail closed CI_UNKNOWN when branch policy requires checks!
        pr_empty = subprocess.CompletedProcess(['pr', 'checks'], 0, b'[]', b'')
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_empty)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # F3a negative: Passing PR check row without link fails closed CI_UNKNOWN.
        pr_no_link = subprocess.CompletedProcess(
            ['pr', 'checks'], 0, json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': ''}]).encode(), b'')
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_no_link)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # F3a negative: Legacy commit status reported as pass by gh pr checks --required but absent from check-runs -> CI_UNKNOWN.
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with([])):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # F3b: Classic branch protection distinguishes missing app_id (INVALID) vs explicitly unrestricted (-1 / null) vs pinned.
        classic_link = 'https://github.com/o/r/runs/502'
        pr_with_classic = subprocess.CompletedProcess(
            ['pr', 'checks'], 0,
            json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': ci_link},
                        {'name': 'classic-gate', 'bucket': 'pass', 'link': classic_link}]).encode(), b'')
        rollup_with_classic = {'headRefOid': self.sha, 'statusCheckRollup': [
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': ci_link},
            {'__typename': 'CheckRun', 'name': 'classic-gate', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': classic_link}]}
        classic_200 = subprocess.CompletedProcess(
            ['api', '-i'], 0,
            b'HTTP/2.0 200\r\nContent-Type: application/json\r\n\r\n'
            + json.dumps({'checks': [{'context': 'classic-gate', 'app_id': 15368}],
                          'contexts': ['classic-gate']}).encode(), b'')
        # Classic-gate omitted from gh pr checks --required -> CI_UNKNOWN (incomplete PR coverage!)
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass, classic_200)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')
        # Missing classic-gate on check-runs -> CI_UNKNOWN (identity mismatch against PR pass)
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_with_classic, classic_200)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row, rollup=rollup_with_classic)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')
        # Wrong producer on classic-gate (ghas 57789 vs required 15368) -> CI_UNKNOWN
        classic_bad_app = good_ci_row + [{'id': 502, 'name': 'classic-gate', 'status': 'completed', 'conclusion': 'success',
                                          'head_sha': self.sha, 'html_url': classic_link, 'app': ghas_app}]
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_with_classic, classic_200)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(classic_bad_app, rollup=rollup_with_classic)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')
        # Valid producer on classic-gate -> CI_PASS
        classic_good = good_ci_row + [{'id': 502, 'name': 'classic-gate', 'status': 'completed', 'conclusion': 'success',
                                       'head_sha': self.sha, 'html_url': classic_link, 'app': good_app}]
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_with_classic, classic_200)), \
                patch.object(remote, 'gh_json', side_effect=ci_gh_with(classic_good, rollup=rollup_with_classic)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_PASS')

        # Explicitly unrestricted app_id (-1 or null) is valid and still bound by AUTHORIZED_CHECK_PRODUCERS.
        for unrestricted in (-1, None):
            classic_any = subprocess.CompletedProcess(
                ['api', '-i'], 0,
                b'HTTP/2.0 200\r\nContent-Type: application/json\r\n\r\n'
                + json.dumps({'checks': [{'context': 'classic-gate', 'app_id': unrestricted}]}).encode(), b'')
            with self.subTest(unrestricted=unrestricted), \
                    patch.object(remote, 'run', side_effect=ci_run_with(pr_with_classic, classic_any)), \
                    patch.object(remote, 'gh_json', side_effect=ci_gh_with(classic_bad_app, rollup=rollup_with_classic)):
                self.assertEqual(remote.ci(139, sha=self.sha), 'CI_PASS')  # ghas 57789 is in AUTHORIZED_CHECK_PRODUCERS

        # Missing 'app_id' key, missing 'checks', or context absent from 'checks' MUST fail closed GH_RESPONSE_INVALID -> CI_UNKNOWN!
        for label, bad_classic_body in (
            ('missing app_id key', {'checks': [{'context': 'classic-gate'}]}),
            ('missing checks array', {'contexts': ['classic-gate']}),
            ('contexts not covered by checks', {'checks': [], 'contexts': ['classic-gate']}),
            ('invalid app_id zero', {'checks': [{'context': 'classic-gate', 'app_id': 0}]}),
        ):
            bad_classic = subprocess.CompletedProcess(
                ['api', '-i'], 0,
                b'HTTP/2.0 200\r\nContent-Type: application/json\r\n\r\n'
                + json.dumps(bad_classic_body).encode(), b'')
            with self.subTest(label), patch.object(remote, 'run', side_effect=ci_run_with(pr_with_classic, bad_classic)), \
                    patch.object(remote, 'gh_json', side_effect=ci_gh_with(classic_good, rollup=rollup_with_classic)):
                self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Unverifiable classic protection (403 admin rights, 404 Branch not found, explicit status: null,
        # non-string message list/dict, 500, bad JSON) -> MUST fail closed deterministically (no uncaught TypeError!).
        def _http(code, body_bytes, stderr):
            return subprocess.CompletedProcess(
                ['api', '-i'], 1, f'HTTP/2.0 {code}\r\nContent-Type: application/json\r\n\r\n'.encode() + body_bytes,
                stderr)

        for label, err_res in (
            ('403 forbidden', _http(
                403, json.dumps({'message': 'Must have admin rights to Repository', 'status': '403'}).encode(),
                b'gh: Must have admin rights to Repository (HTTP 403)\n')),
            ('404 branch not found', _http(
                404, json.dumps({'message': 'Branch not found', 'status': '404'}).encode(),
                b'gh: Branch not found (HTTP 404)\n')),
            ('404 explicit null status', _http(
                404, json.dumps({'message': 'Branch not protected', 'status': None}).encode(),
                b'gh: Branch not protected (HTTP 404)\n')),
            ('404 bool status', _http(
                404, json.dumps({'message': 'Branch not protected', 'status': True}).encode(),
                b'gh: Branch not protected (HTTP 404)\n')),
            ('404 list message (unhashable)', _http(
                404, json.dumps({'message': ['Branch not protected'], 'status': '404'}).encode(),
                b'gh: Branch not protected (HTTP 404)\n')),
            ('404 dict message (unhashable)', _http(
                404, json.dumps({'message': {'text': 'Branch not protected'}, 'status': '404'}).encode(),
                b'gh: Branch not protected (HTTP 404)\n')),
            ('500 server error', _http(500, b'{"message":"Server Error"}', b'HTTP 500\n')),
            ('non-json error', _http(404, b'not json', b'HTTP 404\n')),
        ):
            with self.subTest(label), patch.object(remote, 'run', side_effect=ci_run_with(pr_pass, err_res)), \
                    patch.object(remote, 'gh_json', side_effect=ci_gh_with(good_ci_row)):
                with self.assertRaisesRegex(d.Rejected, '^BRANCH_PROTECTION_UNVERIFIED$'):
                    remote.classic_check_policy('master')
                self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Absent 'status' key (older GitHub Enterprise 404 payload) with valid string absence message -> legitimate empty policy.
        absent_no_status = _http(
            404, json.dumps({'message': 'Branch not protected'}).encode(),
            b'gh: Branch not protected (HTTP 404)\n')
        with patch.object(remote, 'run', side_effect=ci_run_with(pr_pass, absent_no_status)):
            self.assertEqual(remote.classic_check_policy('master'), {})

    def test_r5_two_tier_checkrun_and_exact_http_status_parsing(self):
        """R5 (Inv3 & Inv5): Reject REST-only bypass on empty PR rollup, verify Tier-2 owner checks via rollup+REST, and parse exact HTTP status via gh api -i."""
        req = copy.deepcopy(self.request)
        req['required_ci'] = ['ci-gate']
        remote = native.NativeRemote(self.repo, req)
        good_app = {'slug': 'github-actions', 'id': 15368}
        ci_link = 'https://github.com/o/r/runs/501'
        extra_link = 'https://github.com/o/r/runs/503'
        ci_row = {'id': 501, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'success',
                  'head_sha': self.sha, 'html_url': ci_link, 'app': good_app}
        extra_row = {'id': 503, 'name': 'owner-extra', 'status': 'completed', 'conclusion': 'success',
                     'head_sha': self.sha, 'html_url': extra_link, 'app': good_app}

        def http_resp(code, body_obj, extra_headers='', stderr=b'', rc=None):
            rc = (0 if code == 200 else 1) if rc is None else rc
            payload = body_obj if isinstance(body_obj, bytes) else json.dumps(body_obj).encode()
            raw = f'{extra_headers}HTTP/2.0 {code}\r\nContent-Type: application/json\r\n\r\n'.encode() + payload
            return subprocess.CompletedProcess(['api', '-i'], rc, raw, stderr)

        absent_404 = http_resp(404, {'message': 'Branch not protected', 'status': '404'},
                               stderr=b'gh: Branch not protected (HTTP 404)\n')

        def make_run(pr_res, classic_res=absent_404):
            def fake_run(tool, args, **kwargs):
                if args[:2] == ['pr', 'checks']:
                    return pr_res
                if args[:1] == ['api'] and any('/protection/required_status_checks' in a for a in args):
                    return classic_res
                raise AssertionError(args)
            return fake_run

        def make_gh(check_runs, rollup_items, rules=()):
            def fake_gh(*args):
                if args[0] == 'api' and 'rules/branches/' in args[1]:
                    return list(rules)
                if args[:2] == ('pr', 'view') and args[-1] == 'headRefOid,statusCheckRollup':
                    return {'headRefOid': self.sha, 'statusCheckRollup': list(rollup_items)}
                if args[0] == 'api' and '/check-runs' in args[1]:
                    return {'total_count': len(check_runs), 'check_runs': list(check_runs)}
                raise AssertionError(args)
            return fake_gh

        # Inv3 RED/Negative 1 (R4 Finding 1): Empty observed policy + empty PR checks + empty rollup + passing REST run
        # MUST NOT return CI_PASS (defeats REST-only bypass, both via live policy read and pre-observed policy={})!
        pr_empty = subprocess.CompletedProcess(['pr', 'checks'], 0, b'[]', b'')
        with patch.object(remote, 'run', side_effect=make_run(pr_empty)), \
                patch.object(remote, 'gh_json', side_effect=make_gh([ci_row], [])):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')
            self.assertEqual(remote.ci(139, sha=self.sha, policy={}), 'CI_UNKNOWN')

        # Inv3 Positive (Two-tier): Grant names both branch-policy check 'ci-gate' and non-ruleset check 'owner-extra'.
        # gh pr checks --required returns ONLY 'ci-gate'; statusCheckRollup + commits/<sha>/check-runs prove BOTH!
        req_two = copy.deepcopy(self.request)
        req_two['required_ci'] = ['ci-gate', 'owner-extra']
        remote_two = native.NativeRemote(self.repo, req_two)
        pr_tier1 = subprocess.CompletedProcess(
            ['pr', 'checks'], 0, json.dumps([{'name': 'ci-gate', 'bucket': 'pass', 'link': ci_link}]).encode(), b'')
        rules_tier1 = [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
            {'context': 'ci-gate', 'integration_id': 15368}]}}]
        rollup_both = [
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': ci_link},
            {'__typename': 'CheckRun', 'name': 'owner-extra', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': extra_link},
        ]
        with patch.object(remote_two, 'run', side_effect=make_run(pr_tier1)), \
                patch.object(remote_two, 'gh_json', side_effect=make_gh([ci_row, extra_row], rollup_both, rules_tier1)):
            self.assertEqual(remote_two.ci(139, sha=self.sha), 'CI_PASS')

        # Inv3 Negative 2: Tier-2 owner-named check with mismatched detailsUrl vs REST html_url/id -> CI_UNKNOWN!
        wrong_extra_link = 'https://github.com/o/r/runs/999'
        rollup_bad_link = [
            rollup_both[0],
            {'__typename': 'CheckRun', 'name': 'owner-extra', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': wrong_extra_link},
        ]
        with patch.object(remote_two, 'run', side_effect=make_run(pr_tier1)), \
                patch.object(remote_two, 'gh_json', side_effect=make_gh([ci_row, extra_row], rollup_bad_link, rules_tier1)):
            self.assertEqual(remote_two.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Inv3 Negative 3: Tier-2 owner-named check is StatusContext instead of CheckRun -> CI_UNKNOWN!
        rollup_status_ctx = [
            rollup_both[0],
            {'__typename': 'StatusContext', 'context': 'owner-extra', 'state': 'SUCCESS', 'targetUrl': extra_link},
        ]
        with patch.object(remote_two, 'run', side_effect=make_run(pr_tier1)), \
                patch.object(remote_two, 'gh_json', side_effect=make_gh([ci_row, extra_row], rollup_status_ctx, rules_tier1)):
            self.assertEqual(remote_two.ci(139, sha=self.sha), 'CI_UNKNOWN')

        # Inv3 Tier-2 pending & failure semantics: IN_PROGRESS -> CI_PENDING; COMPLETED/FAILURE -> CI_FAILED.
        rollup_pending = [
            rollup_both[0],
            {'__typename': 'CheckRun', 'name': 'owner-extra', 'status': 'IN_PROGRESS', 'conclusion': None, 'detailsUrl': extra_link},
        ]
        rollup_failed = [
            rollup_both[0],
            {'__typename': 'CheckRun', 'name': 'owner-extra', 'status': 'COMPLETED', 'conclusion': 'FAILURE', 'detailsUrl': extra_link},
        ]
        with patch.object(remote_two, 'run', side_effect=make_run(pr_tier1)), \
                patch.object(remote_two, 'gh_json', side_effect=make_gh([ci_row, extra_row], rollup_pending, rules_tier1)):
            self.assertEqual(remote_two.ci(139, sha=self.sha), 'CI_PENDING')
        with patch.object(remote_two, 'run', side_effect=make_run(pr_tier1)), \
                patch.object(remote_two, 'gh_json', side_effect=make_gh([ci_row, extra_row], rollup_failed, rules_tier1)):
            self.assertEqual(remote_two.ci(139, sha=self.sha), 'CI_FAILED')

        # Inv5 RED/Negative (R4 Finding 2): HTTP 403 carrying 'HTTP 404' in stderr, malformed HTTP 4040, or
        # HTTP 403 whose body tries to smuggle an HTTP 404 header block MUST all fail closed BRANCH_PROTECTION_UNVERIFIED!
        smuggled_403 = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n\r\n'
            b'HTTP/1.1 404 Not Found\r\n\r\n{"message":"Branch not protected"}',
            b'gh: HTTP 404\n')
        malformed_4040 = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/1.1 4040 Weird\r\n\r\n{"message":"Branch not protected"}',
            b'gh: Branch not protected (HTTP 4040)\n')
        for label, bad_http in (
            ('403 with HTTP 404 in stderr and omitted status',
             http_resp(403, {'message': 'Branch not protected'}, stderr=b'gh: proxy error mentioning HTTP 404\n')),
            ('malformed 4-digit HTTP 4040 status line', malformed_4040),
            ('403 smuggling HTTP 404 header in body', smuggled_403),
            ('missing HTTP header framing', subprocess.CompletedProcess(
                ['api', '-i'], 1, b'{"message":"Branch not protected"}', b'gh: Branch not protected (HTTP 404)\n')),
        ):
            with self.subTest(label), patch.object(remote, 'run', side_effect=make_run(pr_empty, bad_http)):
                with self.assertRaisesRegex(d.Rejected, '^BRANCH_PROTECTION_UNVERIFIED$'):
                    remote.classic_check_policy('master')

        # Inv5 Positive: 100 Continue followed by genuine HTTP 404 with omitted status, '404', or 404 -> legitimate empty policy.
        for payload in ({'message': 'Branch not protected'},
                        {'message': 'Branch not protected', 'status': '404'},
                        {'message': 'Required status checks not enabled', 'status': 404}):
            ok_404 = http_resp(404, payload, extra_headers='HTTP/1.1 100 Continue\r\n\r\n')
            with self.subTest(payload=payload), patch.object(remote, 'run', side_effect=make_run(pr_empty, ok_404)):
                self.assertEqual(remote.classic_check_policy('master'), {})

        # R5-F1 (empty branch policy + gh exits 1 with 'no required checks reported'):
        # MUST NOT stall on CI_PENDING when owner-named check passes on exact-head PR rollup & REST,
        # and MUST STILL fail closed CI_UNKNOWN when PR rollup is empty (no REST-only bypass!).
        pr_no_req = subprocess.CompletedProcess(
            ['pr', 'checks'], 1, b'', b"no required checks reported on the 'feature/test' branch\n")
        rollup_ci_only = [
            {'__typename': 'CheckRun', 'name': 'ci-gate', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'detailsUrl': ci_link},
        ]
        with patch.object(remote, 'run', side_effect=make_run(pr_no_req)), \
                patch.object(remote, 'gh_json', side_effect=make_gh([ci_row], rollup_ci_only)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_PASS')
            self.assertEqual(remote.ci(139, sha=self.sha, policy={}), 'CI_PASS')
        with patch.object(remote, 'run', side_effect=make_run(pr_no_req)), \
                patch.object(remote, 'gh_json', side_effect=make_gh([ci_row], [])):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_UNKNOWN')
            self.assertEqual(remote.ci(139, sha=self.sha, policy={}), 'CI_UNKNOWN')
        # When branch policy IS non-empty, 'no required checks reported' MUST remain CI_PENDING!
        with patch.object(remote, 'run', side_effect=make_run(pr_no_req)), \
                patch.object(remote, 'gh_json', side_effect=make_gh([ci_row], rollup_ci_only, rules_tier1)):
            self.assertEqual(remote.ci(139, sha=self.sha), 'CI_PENDING')

        # R5-F2 (strict HTTP framing): synthetic 302 with 404 body block and vertical-tab status line MUST fail closed!
        redirect_smuggled_404 = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/1.1 302 Found\r\nLocation: https://example.test/\r\n\r\n'
            b'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n\r\n{"message":"Branch not protected"}',
            b'')
        vtab_status_404 = subprocess.CompletedProcess(
            ['api', '-i'], 1,
            b'HTTP/1.1 404 Not Found\x0bX-Fake: 1\r\nContent-Type: application/json\r\n\r\n'
            b'{"message":"Branch not protected","status":"404"}',
            b'')
        for label, bad_framing in (
            ('302 smuggling HTTP 404 in body', redirect_smuggled_404),
            ('vertical tab in status line', vtab_status_404),
        ):
            with self.subTest(label), patch.object(remote, 'run', side_effect=make_run(pr_empty, bad_framing)):
                with self.assertRaisesRegex(d.Rejected, '^BRANCH_PROTECTION_UNVERIFIED$'):
                    remote.classic_check_policy('master')


if __name__ == '__main__':
    unittest.main()
