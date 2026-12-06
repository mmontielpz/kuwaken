"""Delivery executor + native Git adapter integration. Disposable local repositories only."""
import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest
from unittest.mock import patch

from ai_sdlc import delivery as d
from ai_sdlc import native_git as ng
from ai_sdlc import delivery_native as native
from ai_sdlc.delivery_executor import Executor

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
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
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
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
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
        self.rejected(self.executor(fresh).commit, 'RECOVERY_AMBIGUOUS')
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
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            super().__init__(repo, request)
        self.mutations = []
        self.remote_head = None
        self.pr = None
        self.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        self.interrupt = None
        self.ref_drift = False

    def gh_response(self, *args):
        if args[0] == 'repo':
            return dict(nameWithOwner='o/r', url='https://github.com/o/r', defaultBranchRef={'name': 'master'},
                        isArchived=False, viewerPermission='WRITE')
        if args[:2] == ('pr', 'list'):
            return [copy.deepcopy(self.pr)] if self.pr is not None else []
        raise AssertionError(args)

    def run(self, tool, args, **kwargs):
        if tool == self.git and args[:2] == ['config', '--get']:
            return subprocess.CompletedProcess(args, 1, b'', b'')
        if args[:2] == ['pr', 'checks']:
            if self.ref_drift:
                self.remote_head = 'f' * 40
            if isinstance(self.ci_rows, bytes):
                return subprocess.CompletedProcess(args, 1, b'', self.ci_rows)
            return subprocess.CompletedProcess(args, 0, json.dumps(self.ci_rows).encode(), b'')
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

    transport_url = None  # what the repository's Git configuration turns the destination into

    def git_transport(self, *args, **kwargs):
        if args[0] == 'ls-remote' and '--get-url' in args:
            return ((self.transport_url or args[-1]) + '\n').encode()
        if args[0] == 'ls-remote':
            value = self.remote_head if args[-1] == self.ref_name else self.request['base_sha']
            return f'{value}\t{args[-1]}\n'.encode() if value is not None else b''
        if args[0] == 'merge-base':
            subprocess.run(['git', *args], cwd=self.repo, check=True)
            return b''
        raise AssertionError(args)

    def _guarded_push(self, destination, ref, sha, expected, permit=None):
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
        with patch('ai_sdlc.delivery_native.NativeRemote', return_value=self.host), \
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
        from ai_sdlc import preflight

        host = host or self.host
        stdin = io.StringIO()
        with patch('ai_sdlc.delivery_native.NativeRemote', return_value=host), \
                patch('ai_sdlc.preflight._validated_executable',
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
                with patch('ai_sdlc.delivery_native.subprocess.run',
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
        from ai_sdlc import preflight

        with patch('ai_sdlc.delivery_native.NativeRemote', side_effect=AssertionError('network path')):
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

    def listing(self, status=b'200 OK', rows=(), headers=b'', body=None, code=0):
        """Run the real hosted branch read against one scripted `gh api -i` answer."""
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
        data = (b'HTTP/2.0 ' + status + b'\nContent-Type: application/json\r\n' + headers + b'\r\n'
                + (json.dumps(list(rows)).encode() if body is None else body))
        with patch.object(native.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], code, data, b'')) as launched:
            result = remote.hosted_ref('refs/heads/feature/test')
        self.assertEqual(launched.call_args[0][0],
                         ['/bin/gh', 'api', '-i', 'repos/o/r/git/matching-refs/heads/feature/test?per_page=100'])
        return result

    @staticmethod
    def row(ref='refs/heads/feature/test', sha='a' * 40):
        return {'ref': ref, 'object': {'type': 'commit', 'sha': sha}}

    def test_every_listed_row_is_validated_before_non_membership_is_read(self):
        """Each single defect of each row, in each position, makes the whole answer unknown."""
        exact, sibling = 'refs/heads/feature/test', 'refs/heads/feature/test-2'
        sha = 'a' * 40

        def setref(value):
            return lambda r: dict(r, ref=value(r['ref']) if callable(value) else value)

        def setobj(**kw):
            return lambda r: dict(r, object=dict(r['object'], **kw))

        def dropobj(key):
            return lambda r: dict(r, object={k: v for k, v in r['object'].items() if k != key})

        defects = {
            'no_ref': lambda r: {'object': r['object']}, 'ref_int': setref(123), 'ref_none': setref(None),
            'ref_empty': setref(''), 'ref_foreign': setref('refs/heads/other'), 'ref_tag_namespace': setref('refs/tags/x'),
            'ref_dotdot': setref(lambda v: v + '..x'), 'ref_space': setref(lambda v: v + ' x'),
            'ref_control': setref(lambda v: v + '\x01'), 'ref_nonascii': setref(lambda v: v + '\u00e9'),
            'ref_lock': setref(lambda v: v + '.lock'), 'ref_trailing_dot': setref(lambda v: v + '.'),
            'ref_at_brace': setref(lambda v: v + '@{x'), 'ref_empty_component': setref(lambda v: v + '//x'),
            'no_object': lambda r: {'ref': r['ref']}, 'object_none': lambda r: dict(r, object=None),
            'object_list': lambda r: dict(r, object=[]), 'object_empty': lambda r: dict(r, object={}),
            'no_type': dropobj('type'), 'type_tag': setobj(type='tag'), 'type_tree': setobj(type='tree'),
            'type_int': setobj(type=1), 'type_none': setobj(type=None), 'type_case': setobj(type='Commit'),
            'no_sha': dropobj('sha'), 'sha_int': setobj(sha=1), 'sha_none': setobj(sha=None),
            'sha_short': setobj(sha=sha[:39]), 'sha_long': setobj(sha=sha + 'a'), 'sha_upper': setobj(sha=sha.upper()),
            'sha_space': setobj(sha=sha + ' '), 'sha_nonhex': setobj(sha='g' * 40), 'sha_empty': setobj(sha=''),
            'sha_null_40': setobj(sha='0' * 40), 'sha_null_64': setobj(sha='0' * 64),
            'row_not_object': lambda r: 'x', 'row_none': lambda r: None, 'row_list': lambda r: [r]}
        layouts = {'exact': lambda f: [f(self.row(exact))],
                   'exact_between': lambda f: [self.row(sibling, 'b' * 40), f(self.row(exact)), self.row(sibling + '3', 'c' * 40)],
                   'sibling_before': lambda f: [f(self.row(sibling, 'b' * 40)), self.row(exact)],
                   'sibling_after': lambda f: [self.row(exact), f(self.row(sibling, 'b' * 40))],
                   'only_sibling': lambda f: [f(self.row(sibling, 'b' * 40))]}
        for (layout, build), (defect, mutate) in itertools.product(layouts.items(), defects.items()):
            with self.subTest(layout=layout, defect=defect), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.listing(rows=build(mutate))
        for name, rows in dict(
                duplicate_exact=[self.row(exact)] * 2, duplicate_sibling=[self.row(sibling, 'b' * 40)] * 2,
                mixed_length_exact_64=[self.row(exact, 'a' * 64), self.row(sibling, 'b' * 40)],
                mixed_length_sibling_64=[self.row(exact), self.row(sibling, 'b' * 64)]).items():
            with self.subTest(layout=name), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.listing(rows=rows)

    def test_benign_variation_does_not_create_false_unknowns(self):
        exact = self.row()
        extra = dict(self.row('refs/heads/feature/test-2', 'b' * 40), node_id='x', url='u')
        extra['object'] = dict(extra['object'], url='v')
        self.assertEqual(self.listing(rows=[dict(exact, node_id='x'), extra]), 'a' * 40)
        self.assertIsNone(self.listing(rows=[extra]))
        self.assertEqual(self.listing(status=b'200'), None)
        self.assertEqual(self.listing(rows=[self.row(sha='a' * 64)]), 'a' * 64)  # shape as before; no new format support

    def test_the_answer_must_be_one_array_of_rows_with_unique_keys(self):
        row = json.dumps(self.row('refs/heads/feature/test-2', 'b' * 40))
        for name, body in dict(
                empty_object=b'{}', object_with_rows=b'{"0": %s}' % row.encode(), null=b'null', text=b'"[]"', number=b'0',
                duplicate_key=('[' + row.replace('"ref"', '"ref": "refs/heads/feature/test-2", "ref"', 1) + ']').encode(),
                trailing_garbage=b'[] x', empty_body=b'').items():
            with self.subTest(body=name), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.listing(body=body)

    def test_non_json_constants_make_the_answer_unknown(self):
        row = '{"ref": "refs/heads/feature/test-2", "object": {"type": "commit", "sha": "%s"%s}%s}' % ('b' * 40, '%s', '%s')
        for constant in ('NaN', 'Infinity', '-Infinity'):
            for name, body in dict(
                    object_field=('[' + row % (', "x": ' + constant, '') + ']'),
                    row_field=('[' + row % ('', ', "x": ' + constant) + ']'),
                    beside_exact=('[' + json.dumps(self.row()) + ', ' + row % ('', ', "x": ' + constant) + ']'),
                    whole_answer=constant).items():
                with self.subTest(constant=constant, where=name), \
                        self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                    self.listing(body=body.encode())

    def corroborate(self, reported, name='o/r', confirmed=(None, 'a' * 40)):
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
        remote.name = name
        answer = (reported if isinstance(reported, Exception) else None)
        with patch.object(remote, 'confirmed_ref', side_effect=list(confirmed)), \
                patch.object(remote, 'gh_json', side_effect=answer, return_value=reported):
            return remote.corroborated_absence('refs/heads/feature/test')

    def test_the_canonical_name_is_compared_as_ascii_text(self):
        self.assertTrue(self.corroborate({'full_name': 'o/r'}))
        self.assertTrue(self.corroborate({'full_name': 'O/R'}))  # GitHub reports its own capitalisation
        for name, reported in dict(
                kelvin_sign=('o/k', {'full_name': 'o/\u212a'}), dotless_i=('o/i', {'full_name': 'o/\u0131'}),
                sharp_s=('o/ss', {'full_name': 'o/\u00df'}), other_repo=('o/r', {'full_name': 'o/s'}),
                trailing_space=('o/r', {'full_name': 'o/r '}), newline=('o/r', {'full_name': 'o/r\n'}),
                empty=('o/r', {'full_name': ''}), none=('o/r', {'full_name': None}), absent_key=('o/r', {}),
                not_a_mapping=('o/r', ['o/r']), no_answer=('o/r', native.d.Rejected('NATIVE_COMMAND_FAILED'))).items():
            with self.subTest(name=name), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.corroborate(reported[1], name=reported[0])

    def test_the_transport_must_reach_the_named_destination(self):
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
        seen = []

        def transport(*args, **kwargs):
            seen.append(args)
            if '--get-url' in args:
                return (rewritten + '\n').encode()
            return b''

        for rewritten, ok in ((remote.destination, True), ('https://github.com/other/r.git', False),
                              (remote.destination + '/', False), ('', False)):
            seen.clear()
            with self.subTest(url=rewritten), patch.object(remote, 'git_transport', transport), \
                    patch.object(remote, 'hosted_ref', return_value=None):
                if ok:
                    self.assertIsNone(remote.confirmed_ref('refs/heads/feature/test'))
                else:
                    with self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_AMBIGUOUS$'):
                        remote.confirmed_ref('refs/heads/feature/test')
                    self.assertFalse([a for a in seen if '--get-url' not in a])  # no ref is read from it

    def test_the_requested_branch_is_held_to_the_same_name_rules(self):
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
        with patch.object(native.subprocess, 'run') as launched:
            for ref in ('refs/heads/feature/a..b', 'refs/heads/feature/a b', 'refs/tags/feature/test', 'refs/heads/', ''):
                with self.subTest(ref=ref), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_MISMATCH$'):
                    remote.hosted_ref(ref)
        launched.assert_not_called()

    def test_a_page_that_may_be_truncated_or_oversized_is_unknown(self):
        siblings = [self.row('refs/heads/feature/test-%03d' % n, 'b' * 40) for n in range(100)]
        self.assertIsNone(self.listing(rows=siblings[:99]))  # one below the page size is complete
        for rows in (siblings, [self.row(), *siblings[:99]]):
            with self.subTest(rows=len(rows)), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.listing(rows=rows)
        padded = json.dumps([dict(self.row(), pad='x' * (1 << 20))]).encode()
        with self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
            self.listing(body=padded)

    def test_branch_names_accepted_are_a_subset_of_those_git_accepts(self):
        """Soundness against Git itself over generated names; ASCII policy may refuse more, never less."""
        tokens = ['x', '.', '..', '/', '//', '@', '{', '.lock', '-', ' ', '~', '\\', '\x01', '\x7f', '*', ':', '[']
        names = ['refs/heads/' + ''.join(parts) for size in (1, 2, 3)
                 for parts in itertools.product(tokens, repeat=size)]
        accepted = [name for name in names if native.NativeRemote._branch(name)]
        self.assertGreater(len(accepted), 100)  # the property is not vacuous
        unsound = [name for name in accepted
                   if subprocess.run(['git', 'check-ref-format', name]).returncode != 0]
        self.assertEqual(unsound, [])

    def test_listed_names_are_judged_as_git_judges_them(self):
        """A listing row Git would not accept as a branch name makes the whole answer unknown, never absence."""
        names = ['feature/test..x', 'feature/test.', 'feature/test/.x', 'feature/test-x.lock', 'feature/test//x',
                 'feature/test/', 'feature/test@{x', 'feature/test\\x', 'feature/test-x\x01', 'feature/test-x\x7f',
                 'feature/test-x\ty', 'feature/test~x', 'feature/test^x', 'feature/test:x', 'feature/test?x',
                 'feature/test*x', 'feature/test[x', 'feature/test x', 'feature/test-ok', 'feature/test-ok.v1',
                 'feature/test-\u00e9', 'feature/test-x@y', 'feature/test-x.l', 'feature/test/sub']
        refused = []
        for name in names:
            oracle = subprocess.run(['git', 'check-ref-format', 'refs/heads/' + name]).returncode == 0
            row = {'ref': 'refs/heads/' + name, 'object': {'type': 'commit', 'sha': 'b' * 40}}
            with self.subTest(name=name, git_accepts=oracle):
                if oracle and d.text(name):  # a name this tool's printable-ASCII policy cannot represent is unknown too
                    self.assertIsNone(self.listing(rows=[row]))
                else:
                    refused.append(name)
                    with self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                        self.listing(rows=[row])
        self.assertGreaterEqual(len(refused), 15)  # the oracle really exercised the refusals

    def test_hosted_branch_reads_distinguish_present_absent_and_unknown(self):
        def row(ref, sha='a' * 40, kind='commit'):
            return {'ref': ref, 'object': {'type': kind, 'sha': sha}}

        exact, other = row('refs/heads/feature/test'), row('refs/heads/feature/test-2', 'b' * 40)
        self.assertEqual(self.listing(rows=[other, exact]), 'a' * 40)  # PRESENT: the exact name only
        self.assertIsNone(self.listing(rows=[]))  # ABSENT: a successful, complete listing without it
        self.assertIsNone(self.listing(rows=[other]))
        paged = b'Link: <https://api.github.com/x?page=2>; rel="next"\r\n'
        unknown = dict(
            failed=dict(code=1), unauthorized=dict(status=b'401 Unauthorized', code=1),
            missing=dict(status=b'404 Not Found', code=1), conflict=dict(status=b'409 Conflict'),
            partial_content=dict(status=b'206 Partial Content'), paged=dict(headers=paged),
            paged_with_match=dict(rows=[other], headers=paged), no_headers=dict(status=b'', body=b''),
            not_json=dict(body=b'<html>'), not_a_list=dict(body=b'{"ref":"refs/heads/feature/test"}'),
            not_a_row=dict(rows=['x']), foreign_ref=dict(rows=[row('refs/heads/other')]),
            duplicate=dict(rows=[exact, exact]), tag=dict(rows=[row('refs/heads/feature/test', kind='tag')]),
            bad_sha=dict(rows=[row('refs/heads/feature/test', 'xyz')]),
            no_object=dict(rows=[{'ref': 'refs/heads/feature/test'}]),
            # one malformed row spoils the listing, whether or not it names the branch asked for
            sibling_empty_object=dict(rows=[{'ref': other['ref'], 'object': {}}]),
            sibling_without_sha=dict(rows=[{'ref': other['ref'], 'object': {'type': 'commit'}}]),
            sibling_bad_sha=dict(rows=[row(other['ref'], 'xyz')]),
            sibling_tag=dict(rows=[row(other['ref'], kind='tag')]),
            sibling_beside_a_match=dict(rows=[exact, {'ref': other['ref'], 'object': {}}]),
            sibling_twice=dict(rows=[other, other]),
            sibling_not_a_ref=dict(rows=[row('refs/heads/feature/test..x')]),
            sibling_with_a_space=dict(rows=[row('refs/heads/feature/test x')]))
        for name, answer in unknown.items():
            with self.subTest(name=name), self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                self.listing(**answer)
        with patch.object(native.subprocess, 'run', side_effect=subprocess.TimeoutExpired('gh', 60)), \
                patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            remote = native.NativeRemote(self.repo, self.request, self.private)
            with self.assertRaisesRegex(d.Rejected, '^REMOTE_REF_UNKNOWN$'):
                remote.hosted_ref('refs/heads/feature/test')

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
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=[shutil.which('git'), '/unused/gh']):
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


if __name__ == '__main__':
    unittest.main()
