"""Disposable real Git repositories; remote effects use an in-memory double."""
import ast
import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kuwaken import delivery as d
from kuwaken import native_git as ng
from kuwaken.delivery_executor import Executor


class Journal:
    def __init__(self):
        self.values = {}

    def read(self, key):
        return self.values.get(key)

    def write(self, key, value):
        self.values[key] = value


class Remote:
    def __init__(self):
        self.sha = None
        self.pr = None
        self.calls = []
        self.fail = False

    def ref(self, destination, ref):
        return self.sha

    def push(self, destination, ref, sha, expected):
        self.calls.append('push')
        if self.fail:
            raise RuntimeError('credential must never escape')
        assert self.sha == expected
        self.sha = sha

    def find_pr(self, identity):
        return self.pr

    def create_pr(self, identity):
        self.calls.append('pull_request')
        self.pr = identity


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / 'repo'
        self.repo.mkdir()
        self.env = patch.dict(os.environ, {'PATH': os.defpath, 'HOME': self.tmp.name}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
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
        self.journal = Journal()
        self.remote = Remote()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode()

    def approve(self, intent):
        self.approvals.append(intent)
        return intent['operation'] not in self.denied

    def executor(self):
        return Executor(self.repo, self.plan, self.approve, self.journal, self.remote)

    def rejected(self, call, code):
        with self.assertRaisesRegex(d.Rejected, '^' + code + '$'):
            call()

    def foreign_commit(self, message):
        """Move the branch to a commit with exactly these message bytes (`git commit` would re-encode invalid UTF-8)."""
        self.git('add', 'a.txt')
        body = (b'tree ' + self.git('write-tree').strip().encode() + b'\nparent ' + self.base.encode()
                + b'\nauthor O <o@example.invalid> 1700000000 +0000\ncommitter O <o@example.invalid> 1700000000 +0000\n\n'
                + message)
        sha = subprocess.run(['git', '-C', str(self.repo), 'hash-object', '-t', 'commit', '-w', '--stdin', '--literally'],
                             input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout.decode().strip()
        self.git('update-ref', 'refs/heads/feature/test', sha)
        return sha

    def test_recovery_proof_with_non_utf8_commit_message_is_rejected_not_an_exception(self):
        sha = self.foreign_commit(b'Change a \xe9\n')
        shown = subprocess.run(['git', '-C', str(self.repo), 'show', '-s', '--format=%B', sha],
                               stdout=subprocess.PIPE, check=True).stdout
        with self.assertRaises(UnicodeDecodeError):  # fixture guard: Git really emits invalid UTF-8 here
            shown.decode('utf-8')
        self.rejected(self.executor().commit, 'GIT_OUTPUT_INVALID')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)  # nothing was changed

    def test_recovery_proof_with_valid_utf8_foreign_message_is_an_identity_mismatch(self):
        self.foreign_commit('Change a café\n'.encode('utf-8'))
        self.rejected(self.executor().commit, 'COMMIT_IDENTITY_MISMATCH')
        self.assertEqual(self.approvals, [])

    def test_malformed_ref_file_in_head_from_disk_is_rejected(self):
        ref = self.repo / '.git' / 'refs' / 'heads' / 'feature' / 'test'
        index_before = (self.repo / '.git' / 'index').read_bytes()
        ref.write_bytes(b'bad\xe9\n')
        self.rejected(self.executor().commit, 'INVALID_SHA')
        self.assertEqual(self.approvals, [])
        self.assertEqual(ref.read_bytes(), b'bad\xe9\n')
        self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index_before)

    def test_valid_utf8_non_ascii_branch_in_head_rejects_commit_without_mutation(self):
        (self.repo / '.git' / 'HEAD').write_bytes('ref: refs/heads/café\n'.encode('utf-8'))
        self.rejected(self.executor().commit, 'BRANCH_CHANGED')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.git('rev-parse', 'refs/heads/feature/test').strip(), self.base)

    def test_malformed_non_utf8_head_rejects_commit_without_mutation(self):
        (self.repo / '.git' / 'HEAD').write_bytes(b'ref: refs/heads/caf\xe9\n')
        self.rejected(self.executor().commit, 'INVALID_REF')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.git('rev-parse', 'refs/heads/feature/test').strip(), self.base)

    def test_detached_head_rejects_commit_without_mutation(self):
        self.git('checkout', '--detach', self.base)
        self.rejected(self.executor().commit, 'BRANCH_CHANGED')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def test_commit_and_fresh_instance_recovery(self):
        sha = self.executor().commit()
        self.assertEqual(self.git('rev-parse', 'HEAD^').strip(), self.base)
        self.assertEqual(self.executor().commit(), sha)
        self.assertEqual([a['operation'] for a in self.approvals], ['stage', 'commit'])
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_commit_recovery_after_pack_refs_is_idempotent(self):
        sha = self.executor().commit()
        self.git('pack-refs', '--all')
        self.assertFalse((self.repo / '.git' / 'refs' / 'heads' / 'feature' / 'test').exists())
        approvals = len(self.approvals)
        self.assertEqual(self.executor().commit(), sha)
        self.assertEqual(len(self.approvals), approvals)
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')

    def test_commit_recovery_with_mixed_loose_and_packed_refs_uses_loose_ref(self):
        sha = self.executor().commit()
        self.git('pack-refs', '--all')
        # Simulate a newer loose ref alongside an older packed-refs entry.
        ref = self.repo / '.git' / 'refs' / 'heads' / 'feature' / 'test'
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(sha + '\n')
        self.assertEqual(self.executor().commit(), sha)
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')

    def test_each_mutation_requires_approval(self):
        for operation in ('stage', 'commit', 'push', 'pull_request'):
            self.denied = {operation}
            call = getattr(self.executor(), 'pull_request')
            self.rejected(call, 'APPROVAL_REQUIRED')
        self.assertEqual(self.remote.calls, ['push'])
        self.assertIsNone(self.remote.pr)

    def test_approval_binds_plan_sha_files_and_repository(self):
        self.executor().commit()
        for intent in self.approvals:
            self.assertEqual(intent['head_sha'], self.base)
            self.assertEqual(intent['authorized_files'], ['a.txt'])
            self.assertEqual(intent['plan_digest'], self.plan['digest'])
            self.assertEqual(intent['repository'], self.request['repository'])

    def test_snapshot_drift(self):
        (self.repo / 'a.txt').write_text('drift')
        self.rejected(self.executor().commit, 'SNAPSHOT_CHANGED')
        self.assertEqual(self.approvals, [])

    def test_unrelated_staging_refused(self):
        (self.repo / 'extra').write_text('extra')
        self.plan, _ = d.plan(self.repo, self.request)
        self.git('add', 'extra')
        self.rejected(self.executor().commit, 'INDEX_NOT_EMPTY')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def test_staged_bytes_rechecked_after_approval(self):
        def approve(intent):
            if intent['operation'] == 'commit':
                (self.repo / 'a.txt').write_text('evil')
                self.git('add', 'a.txt')
                (self.repo / 'a.txt').write_text('after')
            return True
        executor = Executor(self.repo, self.plan, approve, self.journal)
        self.rejected(executor.commit, 'STAGED_STATE_CHANGED')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def test_no_remote_retry_on_ambiguous_outcome(self):
        self.remote.fail = True
        self.rejected(self.executor().push, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.remote.fail = False
        self.rejected(self.executor().push, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.assertEqual(self.remote.calls, ['push'])

    def test_ambiguous_push_reconciles_by_exact_sha(self):
        self.remote.fail = True
        self.rejected(self.executor().push, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.remote.sha = self.git('rev-parse', 'HEAD').strip()
        self.assertEqual(self.executor().push(), self.remote.sha)
        self.assertEqual(self.remote.calls, ['push'])

    def test_remote_changed_never_pushed(self):
        self.remote.sha = 'a' * 40
        self.rejected(self.executor().push, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.assertEqual(self.remote.calls, [])

    def test_pr_identity_and_idempotence(self):
        identity = self.executor().pull_request()
        self.assertEqual(identity['head_sha'], self.git('rev-parse', 'HEAD').strip())
        self.assertEqual(self.executor().pull_request(), identity)
        self.assertEqual(self.remote.calls, ['push', 'pull_request'])
        self.remote.pr['repository'] = 'https://example.invalid/other'
        self.rejected(self.executor().pull_request, 'PR_IDENTITY_MISMATCH')

    def test_changed_head_is_not_reused(self):
        self.executor().commit()
        self.git('commit', '--allow-empty', '-m', 'other')
        self.rejected(self.executor().commit, 'COMMIT_IDENTITY_MISMATCH')

    def test_active_hooks_and_environment_blocked(self):
        hook = self.repo / '.git/hooks/pre-commit'
        hook.write_text('exit 1')
        self.rejected(self.executor().commit, 'UNSAFE_GIT_HOOKS')
        hook.unlink()
        with patch.dict(os.environ, {'GIT_CONFIG_COUNT': '1'}):
            self.rejected(self.executor().commit, 'UNSAFE_GIT_ENVIRONMENT')

    def test_signing_and_ci_fail_closed(self):
        self.request['commit']['signing'] = 'required'
        self.plan, _ = d.plan(self.repo, self.request)
        self.rejected(self.executor().commit, 'SIGNING_UNSUPPORTED')
        self.request['commit']['signing'] = 'forbidden'
        self.request['required_ci'] = ['tests']
        self.plan, _ = d.plan(self.repo, self.request)
        self.rejected(self.executor().push, 'CI_UNSUPPORTED')

    def test_deletion_and_literal_filename(self):
        (self.repo / 'a.txt').unlink()
        (self.repo / '[new]').write_text('literal')
        self.request['authorized_files'] = ['[new]', 'a.txt']
        self.plan, _ = d.plan(self.repo, self.request)
        self.executor().commit()
        self.assertEqual(self.git('ls-files').splitlines(), ['[new]'])

    def test_attributes_blocked(self):
        (self.repo / '.gitattributes').write_text('* filter=evil')
        self.plan, _ = d.plan(self.repo, self.request)
        self.rejected(self.executor().commit, 'ATTRIBUTES_UNSUPPORTED')

    def test_plan_digest_and_authorized_state(self):
        self.plan['authorized_state']['a.txt'] = None
        self.rejected(self.executor, 'DIGEST_MISMATCH')
        self.plan['digest'] = d.digest({k: v for k, v in self.plan.items() if k != 'digest'})
        self.rejected(self.executor, 'INVALID_AUTHORIZED_STATE')

    def test_stage_approval_cannot_add_unrelated_index_entries(self):
        (self.repo / '.gitignore').write_text('extra\n')
        self.git('add', '.gitignore')
        self.git('commit', '-m', 'ignore extra')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.request['base_sha'] = self.base
        self.request['head_sha'] = self.base
        (self.repo / 'a.txt').write_text('after')
        (self.repo / 'extra').write_text('extra')
        self.plan, _ = d.plan(self.repo, self.request)
        seen = []
        def approve(intent):
            seen.append(intent['operation'])
            self.git('add', '-f', 'extra')
            return True
        executor = Executor(self.repo, self.plan, approve, self.journal)
        self.rejected(executor.commit, 'INDEX_NOT_EMPTY')
        self.assertEqual(seen, ['stage'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)

    def test_base_mismatch(self):
        self.request['base_sha'] = 'a' * 40
        self.plan, _ = d.plan(self.repo, self.request)
        self.rejected(self.executor().commit, 'BASE_MISMATCH')

    def test_remote_observation_error_is_sanitized(self):
        self.executor().commit()
        with patch.object(self.remote, 'ref', side_effect=RuntimeError('secret')):
            self.rejected(self.executor().push, 'REMOTE_STATE_UNKNOWN')
        self.assertEqual(self.remote.calls, [])

    def test_ambiguous_pr_is_never_recreated(self):
        with patch.object(self.remote, 'create_pr', side_effect=RuntimeError('secret')):
            self.rejected(self.executor().pull_request, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.rejected(self.executor().pull_request, 'REMOTE_OUTCOME_AMBIGUOUS')
        self.assertEqual(self.remote.calls, ['push'])

    def test_required_remote_branch_identity(self):
        self.request['remote']['expected_ref'] = 'refs/heads/other'
        self.plan, _ = d.plan(self.repo, self.request)
        self.rejected(self.executor().push, 'REMOTE_REF_MISMATCH')
        self.assertEqual(self.remote.calls, [])

    def test_no_force_merge_or_credential_command(self):
        commands = []
        executor = self.executor()
        original = executor._git
        def record(*args):
            commands.append(args)
            return original(*args)
        with patch.object(executor, '_git', side_effect=record):
            executor.pull_request()
        self.assertFalse(any(x in ('--force', '--force-with-lease', 'merge', 'credential', 'push')
                             for command in commands for x in command))

    def test_python39_syntax(self):
        ast.parse(Path(__import__('kuwaken.delivery_executor', fromlist=['']).__file__).read_text(), feature_version=(3, 9))


class CleanlinessParityTests(unittest.TestCase):
    """AUD-02 execution-time cleanliness admission before stage and commit (direct & native paths)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / 'repo'
        self.repo.mkdir()
        self.meta = root / 'meta'
        self.meta.mkdir(mode=0o700)
        self.env = patch.dict(os.environ, {'PATH': os.defpath, 'HOME': str(root)}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git('init', '-b', 'feature/clean')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('remote', 'add', 'origin', 'https://example.invalid/o/r.git')
        (self.repo / 'a.txt').write_text('before\n', encoding='utf-8')
        (self.repo / 'b.txt').write_text('tracked\n', encoding='utf-8')
        self.git('add', 'a.txt', 'b.txt')
        self.git('commit', '-m', 'baseline')
        self.base = self.git('rev-parse', 'HEAD').strip()
        (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')
        self.request = dict(
            repository='https://example.invalid/o/r',
            expected_branch='feature/clean',
            base_sha=self.base,
            head_sha=self.base,
            authorized_files=['a.txt'],
            operations=['commit'],
            commit=dict(message='Bounded change', signing='forbidden'),
            remote=dict(name='origin', destination='https://example.invalid/o/r.git',
                        expected_ref='refs/heads/feature/clean', expected_sha=None),
            pull_request=dict(title='Bounded change', body='', base='master', draft=True),
            required_ci=[],
            authorization_ref='MISSION=aud02',
            executor='test',
            retry=dict(max_attempts=1, backoff_seconds=0),
        )
        self.journal_idx = 0

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode()

    def _make_plan(self, authorized_files=None):
        req = copy.deepcopy(self.request)
        if authorized_files is not None:
            req['authorized_files'] = list(authorized_files)
        plan, _ = d.plan(self.repo, req)
        return req, plan

    def _make_executor(self, mode, plan, approve=None):
        approvals = []
        native_auths = []
        if approve is None:
            def _approve(intent):
                approvals.append(intent['operation'])
                return True
        else:
            def _approve(intent):
                approvals.append(intent['operation'])
                return approve(intent)
        simple_journal = Journal()
        if mode == 'direct':
            ex = Executor(self.repo, plan, _approve, simple_journal)
            return ex, approvals, native_auths, simple_journal, None
        self.journal_idx += 1
        jpath = self.meta / ('native-%d.jsonl' % self.journal_idx)
        njournal = ng.Journal(jpath, plan['request']['repository'], self.repo)
        self.addCleanup(njournal.close)
        def _authorize(intent):
            native_auths.append(intent['operation'])
            return 'auth-%d' % len(native_auths)
        adapter = ng.GitAdapter(
            self.repo, plan['request']['repository'], plan['request']['expected_branch'],
            ('Owner', 'owner@example.invalid'), njournal,
            authorizer=_authorize, allow=('stage', 'commit'),
        )
        ex = Executor(self.repo, plan, _approve, simple_journal, git_adapter=adapter)
        return ex, approvals, native_auths, simple_journal, njournal

    def _rejected(self, call, code):
        with self.assertRaisesRegex(d.Rejected, '^' + code + '$'):
            call()

    def test_a1_a4_preexisting_unauthorized_dirtiness_refused_before_stage(self):
        scenarios = (
            ('S1_untracked', lambda r: (r / 'extra.txt').write_text('untracked\n', encoding='utf-8')),
            ('S2_nested_untracked', lambda r: (
                (r / 'sub' / 'deep').mkdir(parents=True, exist_ok=True),
                (r / 'sub' / 'deep' / 'extra.txt').write_text('nested\n', encoding='utf-8'),
            )),
            ('S3_modified_tracked', lambda r: (r / 'b.txt').write_text('modified\n', encoding='utf-8')),
            ('S4_deleted_tracked', lambda r: (r / 'b.txt').unlink()),
        )
        for mode in ('direct', 'native'):
            for name, mutate in scenarios:
                with self.subTest(mode=mode, scenario=name):
                    self.setUp()
                    mutate(self.repo)
                    _, plan = self._make_plan()
                    ex, approvals, native_auths, sjournal, njournal = self._make_executor(mode, plan)
                    index_before = (self.repo / '.git' / 'index').read_bytes()
                    self._rejected(ex.commit, 'WORKTREE_CHANGED')
                    self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                    self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
                    self.assertEqual(approvals, [])
                    self.assertEqual(native_auths, [])
                    self.assertEqual(sjournal.values, {})
                    if njournal is not None:
                        self.assertEqual(njournal.statuses(), {})
                        self.assertEqual(njournal.pending(), [])
                    self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index_before)

    def test_a5_spaces_unusual_paths_and_nul_rename_copy_records(self):
        # Spaces and unusual characters in untracked paths outside authorized_files
        for mode in ('direct', 'native'):
            for fname in ('b with space.txt', 'unusual "quote" [1].txt'):
                with self.subTest(mode=mode, filename=fname):
                    self.setUp()
                    (self.repo / fname).write_text('dirt\n', encoding='utf-8')
                    _, plan = self._make_plan()
                    ex, approvals, native_auths, _, njournal = self._make_executor(mode, plan)
                    self._rejected(ex.commit, 'WORKTREE_CHANGED')
                    self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                    self.assertEqual(approvals, [])
                    self.assertEqual(native_auths, [])
                    if njournal is not None:
                        self.assertEqual(njournal.statuses(), {})

        # Verify porcelain=v1 -z --untracked-files=all invocation and --no-optional-locks in _git
        self.setUp()
        _, plan = self._make_plan()
        ex, _, _, _, _ = self._make_executor('direct', plan)
        seen_cmds = []
        orig_run = subprocess.run
        def spy_run(cmd, *args, **kwargs):
            seen_cmds.append(list(cmd))
            return orig_run(cmd, *args, **kwargs)
        with patch.object(subprocess, 'run', side_effect=spy_run):
            ex._require_clean_outside_authorized()
        status_cmds = [c for c in seen_cmds if 'status' in c]
        self.assertEqual(len(status_cmds), 1)
        self.assertIn('--no-optional-locks', status_cmds[0])
        self.assertIn('--porcelain=v1', status_cmds[0])
        self.assertIn('-z', status_cmds[0])
        self.assertIn('--untracked-files=all', status_cmds[0])

        # NUL-delimited rename/copy records must check BOTH destination and source paths
        for raw, auth_files, expected_paths, should_pass in (
            (b'R  a.txt\0other.txt\0', ['a.txt'], None, False),
            (b'C  a.txt\0other.txt\0', ['a.txt'], None, False),
            (b'R  other.txt\0a.txt\0', ['a.txt'], None, False),
            (b'R  a.txt\0 M a.txt\0', ['a.txt'], None, False),
            (b'R  a.txt\0b.txt\0', ['a.txt', 'b.txt'], {'a.txt', 'b.txt'}, True),
            (b'C  a.txt\0b.txt\0', ['a.txt', 'b.txt'], {'a.txt', 'b.txt'}, True),
        ):
            with self.subTest(raw=raw, auth_files=auth_files):
                self.setUp()
                _, plan = self._make_plan(authorized_files=auth_files)
                ex, _, _, _, _ = self._make_executor('direct', plan)
                with patch.object(ex, '_git', return_value=raw):
                    if should_pass:
                        try:
                            parsed = ex._dirty_worktree_paths()
                            self.assertEqual(parsed, expected_paths)
                            ex._require_clean_outside_authorized()
                        except d.Rejected as exc:
                            self.fail(
                                f'Unexpected domain rejection {exc} for valid rename/copy record '
                                f'{raw!r} with authorized_files={auth_files!r}'
                            )
                    else:
                        self._rejected(ex._require_clean_outside_authorized, 'WORKTREE_CHANGED')

    def test_git_status_failure_and_malformed_porcelain_fail_closed(self):
        for mode in ('direct', 'native'):
            for code in ('GIT_FAILED', 'GIT_OUTCOME_UNKNOWN'):
                with self.subTest(mode=mode, error=code):
                    self.setUp()
                    _, plan = self._make_plan()
                    ex, approvals, native_auths, _, njournal = self._make_executor(mode, plan)
                    orig_git = ex._git
                    def fail_status(*args):
                        if args and args[0] == 'status':
                            raise d.Rejected(code)
                        return orig_git(*args)
                    with patch.object(ex, '_git', side_effect=fail_status):
                        self._rejected(ex.commit, code)
                    self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                    self.assertEqual(approvals, [])
                    self.assertEqual(native_auths, [])
                    if njournal is not None:
                        self.assertEqual(njournal.statuses(), {})

        malformed = (
            (b' M a.txt', 'WORKTREE_CHANGED'),          # missing trailing NUL
            (b' M a.txtX', 'WORKTREE_CHANGED'),         # missing trailing NUL where raw[:-1] matches authorized a.txt
            (b'M\0', 'WORKTREE_CHANGED'),               # too short
            (b' Ma.txt\0', 'WORKTREE_CHANGED'),         # missing separator space
            (b'   a.txt\0', 'WORKTREE_CHANGED'),        # blank XY status
            (b'XX a.txt\0', 'WORKTREE_CHANGED'),        # unknown status flags
            (b'!! a.txt\0', 'WORKTREE_CHANGED'),        # unexpected ignored marker (valid Git, refused by contract)
            (b'?M a.txt\0', 'WORKTREE_CHANGED'),        # invalid mixed ? status
            (b'M? a.txt\0', 'WORKTREE_CHANGED'),        # invalid mixed ? status
            (b'MU a.txt\0', 'WORKTREE_CHANGED'),        # impossible XY pair (F2 counterexample)
            (b'UM a.txt\0', 'WORKTREE_CHANGED'),        # impossible XY pair
            (b'TU a.txt\0', 'WORKTREE_CHANGED'),        # impossible XY pair
            (b'DM a.txt\0', 'WORKTREE_CHANGED'),        # impossible deleted-in-index + modified-in-worktree
            (b'DT a.txt\0', 'WORKTREE_CHANGED'),        # impossible deleted-in-index + typechange
            (b'MA a.txt\0', 'WORKTREE_CHANGED'),        # impossible Y=A with X=M
            (b' R a.txt\0', 'WORKTREE_CHANGED'),        # unsupported worktree rename (refused fail-closed)
            (b' C a.txt\0', 'WORKTREE_CHANGED'),        # unsupported worktree copy (refused fail-closed)
            (b'DD a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict (valid Git, refused by contract)
            (b'AU a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b'UD a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b'UA a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b'DU a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b'AA a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b'UU a.txt\0', 'WORKTREE_CHANGED'),        # unmerged conflict
            (b' M \0', 'WORKTREE_CHANGED'),             # empty path
            (b' M a.txt\0\0', 'WORKTREE_CHANGED'),      # trailing empty record
            (b'R  a.txt\0', 'WORKTREE_CHANGED'),        # truncated rename (no source path)
            (b'C  a.txt\0\0', 'WORKTREE_CHANGED'),      # copy with empty source path
            (b'?? bad\xff.txt\0', 'GIT_OUTPUT_INVALID'), # invalid UTF-8 bytes
        )
        for payload, expected_code in malformed:
            with self.subTest(payload=payload):
                self.setUp()
                _, plan = self._make_plan()
                ex, approvals, _, _, _ = self._make_executor('direct', plan)
                orig_git = ex._git
                def bad_status(*args):
                    if args and args[0] == 'status':
                        return payload
                    return orig_git(*args)
                with patch.object(ex, '_git', side_effect=bad_status):
                    self._rejected(ex.commit, expected_code)
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                self.assertEqual(approvals, [])

        # Directly confirm unterminated porcelain payload whose raw[:-1] matches an authorized path
        # is rejected by the NUL-termination guard itself (not accidentally via path mismatch).
        self.setUp()
        _, plan = self._make_plan()
        ex, _, _, _, _ = self._make_executor('direct', plan)
        with patch.object(ex, '_git', return_value=b' M a.txtX'):
            self._rejected(ex._dirty_worktree_paths, 'WORKTREE_CHANGED')
        # Directly confirm impossible pair MU is rejected by the parser (F2)
        with patch.object(ex, '_git', return_value=b'MU a.txt\0'):
            self._rejected(ex._dirty_worktree_paths, 'WORKTREE_CHANGED')

    def test_f1_f2_porcelain_v1_valid_xy_pairs_and_real_git_typechange(self):
        # Positive porcelain v1 XY grammar coverage (including all valid T typechange pairs and intent-to-add)
        valid_single = (
            b'??', b' M', b' T', b' D', b' A', b'D ',
            b'M ', b'MM', b'MT', b'MD',
            b'T ', b'TM', b'TT', b'TD',
            b'A ', b'AM', b'AT', b'AD',
        )
        for xy in valid_single:
            with self.subTest(xy=xy):
                self.setUp()
                _, plan = self._make_plan()
                ex, _, _, _, _ = self._make_executor('direct', plan)
                with patch.object(ex, '_git', return_value=xy + b' a.txt\0'):
                    try:
                        self.assertEqual(ex._dirty_worktree_paths(), {'a.txt'})
                        ex._require_clean_outside_authorized()
                    except d.Rejected as exc:
                        self.fail(f'Unexpected domain rejection {exc} for valid porcelain v1 XY={xy!r}')

        for xy in (b'R ', b'RM', b'RT', b'RD', b'C ', b'CM', b'CT', b'CD'):
            with self.subTest(xy=xy):
                self.setUp()
                _, plan = self._make_plan(authorized_files=['a.txt', 'b.txt'])
                ex, _, _, _, _ = self._make_executor('direct', plan)
                with patch.object(ex, '_git', return_value=xy + b' a.txt\0b.txt\0'):
                    try:
                        self.assertEqual(ex._dirty_worktree_paths(), {'a.txt', 'b.txt'})
                        ex._require_clean_outside_authorized()
                    except d.Rejected as exc:
                        self.fail(f'Unexpected domain rejection {exc} for valid rename/copy XY={xy!r}')

        # Real-Git F1 regression (a): authorized tracked symlink -> regular file conversion succeeds
        # on the direct Executor path (GitAdapter intentionally restricts staged diffs to A/M in native_git.py:461).
        with self.subTest(case='authorized_symlink_to_regular', mode='direct'):
            self.setUp()
            self.git('checkout', '--', 'a.txt')
            (self.repo / 'a.txt').unlink()
            (self.repo / 'a.txt').symlink_to('b.txt')
            self.git('add', 'a.txt')
            self.git('commit', '-m', 'track symlink a.txt')
            self.base = self.git('rev-parse', 'HEAD').strip()
            self.request['base_sha'] = self.base
            self.request['head_sha'] = self.base
            # Replace tracked symlink with an authorized regular file
            (self.repo / 'a.txt').unlink()
            (self.repo / 'a.txt').write_text('regular replacement\n', encoding='utf-8')
            # Fixture guard: real Git emits exact porcelain v1 ' T a.txt\0'
            raw_status = subprocess.check_output(
                ['git', '-C', str(self.repo), 'status', '--porcelain=v1', '-z', '--untracked-files=all'],
                stderr=subprocess.DEVNULL,
            )
            self.assertEqual(raw_status, b' T a.txt\0')
            _, plan = self._make_plan(authorized_files=['a.txt'])
            ex, approvals, _, _, _ = self._make_executor('direct', plan)
            try:
                sha = ex.commit()
            except d.Rejected as exc:
                self.fail(f'Unexpected domain rejection {exc} for authorized symlink-to-regular conversion (direct)')
            self.assertNotEqual(sha, self.base)
            self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
            self.assertEqual(approvals, ['stage', 'commit'])
            self.assertEqual(self.git('status', '--porcelain'), '')
            tree_entry = self.git('ls-tree', sha, '--', 'a.txt')
            self.assertTrue(tree_entry.startswith('100644 blob '), tree_entry)

        # Real-Git F1 regression (b): unauthorized tracked symlink -> regular file conversion is refused pre-stage
        for mode in ('direct', 'native'):
            with self.subTest(case='unauthorized_symlink_to_regular', mode=mode):
                self.setUp()
                self.git('checkout', '--', 'a.txt')
                (self.repo / 'b.txt').unlink()
                (self.repo / 'b.txt').symlink_to('a.txt')
                self.git('add', 'b.txt')
                self.git('commit', '-m', 'track symlink b.txt')
                self.base = self.git('rev-parse', 'HEAD').strip()
                self.request['base_sha'] = self.base
                self.request['head_sha'] = self.base
                (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')
                (self.repo / 'b.txt').unlink()
                (self.repo / 'b.txt').write_text('unauthorized typechange\n', encoding='utf-8')
                _, plan = self._make_plan(authorized_files=['a.txt'])
                ex, approvals, native_auths, _, njournal = self._make_executor(mode, plan)
                self._rejected(ex.commit, 'WORKTREE_CHANGED')
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                self.assertEqual(approvals, [])
                self.assertEqual(native_auths, [])
                if njournal is not None:
                    self.assertEqual(njournal.statuses(), {})

    def test_a6_drift_between_stage_and_commit_and_resumed_stage_refused_without_rollback(self):
        # (a) Drift injected during approve('commit') via .git/info/exclude so _state() passes
        # while git status observes an unauthorized untracked file right before commit.
        for mode in ('direct', 'native'):
            with self.subTest(case='mid_commit_approval_drift', mode=mode):
                self.setUp()
                exclude = self.repo / '.git' / 'info' / 'exclude'
                exclude.write_text('extra.ignored\n', encoding='utf-8')
                (self.repo / 'extra.ignored').write_text('hidden until unignored\n', encoding='utf-8')
                _, plan = self._make_plan()

                def approve_and_unignore(intent):
                    if intent['operation'] == 'commit':
                        exclude.write_text('', encoding='utf-8')
                    return True

                ex, approvals, _, _, njournal = self._make_executor(mode, plan, approve=approve_and_unignore)
                self._rejected(ex.commit, 'WORKTREE_CHANGED')
                self.assertEqual(approvals, ['stage', 'commit'])
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                # Staged state is preserved without automatic rollback/reset/cleanup
                self.assertEqual(self.git('diff', '--cached', '--name-only').splitlines(), ['a.txt'])
                if njournal is not None:
                    self.assertEqual(njournal.statuses(), {f"{plan['digest']}-stage-a1": 'applied'})
                    self.assertEqual(njournal.pending(), [])

        # (b) Resumed stage (stage already applied/pending) when worktree is dirty outside scope
        for mode in ('direct', 'native'):
            with self.subTest(case='resumed_stage_dirty_worktree', mode=mode):
                self.setUp()
                exclude = self.repo / '.git' / 'info' / 'exclude'
                exclude.write_text('extra.ignored\n', encoding='utf-8')
                (self.repo / 'extra.ignored').write_text('later unignored\n', encoding='utf-8')
                _, plan = self._make_plan()

                # Stage first, deny commit so stage is applied/pending
                def stage_only(intent):
                    return intent['operation'] == 'stage'

                ex1, _, _, sjournal1, njournal1 = self._make_executor(mode, plan, approve=stage_only)
                self._rejected(ex1.commit, 'APPROVAL_REQUIRED')
                self.assertEqual(self.git('diff', '--cached', '--name-only').splitlines(), ['a.txt'])

                # Now make extra.ignored visible to git status without changing snapshot
                exclude.write_text('', encoding='utf-8')

                # Fresh executor resuming from staged state must refuse before commit approval
                resume_approvals = []
                def resume_approve(intent):
                    resume_approvals.append(intent['operation'])
                    return True

                if mode == 'direct':
                    direct_before = copy.deepcopy(sjournal1.values)
                    self.assertEqual(direct_before, {plan['digest'] + ':stage': 'pending'})
                    ex2 = Executor(self.repo, plan, resume_approve, sjournal1)
                else:
                    njournal1.close()
                    njournal2 = ng.Journal(njournal1.path, plan['request']['repository'], self.repo)
                    self.addCleanup(njournal2.close)
                    native_entries_before = copy.deepcopy(njournal2.entries)
                    native_statuses_before = njournal2.statuses()
                    self.assertEqual(native_statuses_before, {f"{plan['digest']}-stage-a1": 'applied'})
                    self.assertEqual(njournal2.pending(), [])
                    adapter2 = ng.GitAdapter(
                        self.repo, plan['request']['repository'], plan['request']['expected_branch'],
                        ('Owner', 'owner@example.invalid'), njournal2,
                        authorizer=lambda intent: 'resume-auth', allow=('stage', 'commit'),
                    )
                    ex2 = Executor(self.repo, plan, resume_approve, Journal(), git_adapter=adapter2)

                self._rejected(ex2.commit, 'WORKTREE_CHANGED')
                self.assertEqual(resume_approvals, [])
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                self.assertEqual(self.git('diff', '--cached', '--name-only').splitlines(), ['a.txt'])
                # F5: verify journal state is unchanged across resumed-stage refusal
                if mode == 'direct':
                    self.assertEqual(sjournal1.values, direct_before)
                else:
                    self.assertEqual(njournal2.entries, native_entries_before)
                    self.assertEqual(njournal2.statuses(), native_statuses_before)
                    self.assertEqual(njournal2.pending(), [])

    def test_a7_ignored_file_and_authorized_untracked_file_succeed(self):
        # S5: .gitignore'd file outside authorized_files -> commits cleanly
        for mode in ('direct', 'native'):
            with self.subTest(case='S5_ignored', mode=mode):
                self.setUp()
                (self.repo / '.gitignore').write_text('cache.ignored\n', encoding='utf-8')
                self.git('add', '.gitignore')
                self.git('commit', '-m', 'add gitignore')
                self.base = self.git('rev-parse', 'HEAD').strip()
                self.request['base_sha'] = self.base
                self.request['head_sha'] = self.base
                (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')
                (self.repo / 'cache.ignored').write_text('ignored data\n', encoding='utf-8')
                _, plan = self._make_plan()
                ex, approvals, _, _, _ = self._make_executor(mode, plan)
                sha = ex.commit()
                self.assertNotEqual(sha, self.base)
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), sha)
                self.assertEqual(approvals, ['stage', 'commit'])
                self.assertEqual(self.git('status', '--porcelain'), '')

        # S7: authorized untracked new file inside authorized_files -> commits cleanly
        for mode in ('direct', 'native'):
            with self.subTest(case='S7_authorized_untracked', mode=mode):
                self.setUp()
                (self.repo / 'new.txt').write_text('brand new\n', encoding='utf-8')
                _, plan = self._make_plan(authorized_files=['a.txt', 'new.txt'])
                ex, approvals, _, _, _ = self._make_executor(mode, plan)
                sha = ex.commit()
                self.assertNotEqual(sha, self.base)
                self.assertEqual(
                    self.git('diff-tree', '--no-commit-id', '--name-only', '--no-renames', '-r', sha).splitlines(),
                    ['a.txt', 'new.txt'],
                )
                self.assertEqual(approvals, ['stage', 'commit'])

    def test_a8_index_not_empty_precedence_and_authorized_ignored_subset_check(self):
        # S6: pre-staged unrelated file must keep INDEX_NOT_EMPTY precedence over WORKTREE_CHANGED
        for mode in ('direct', 'native'):
            with self.subTest(mode=mode):
                self.setUp()
                (self.repo / 'b.txt').write_text('staged unrelated\n', encoding='utf-8')
                self.git('add', 'b.txt')
                _, plan = self._make_plan()
                ex, approvals, native_auths, _, njournal = self._make_executor(mode, plan)
                self._rejected(ex.commit, 'INDEX_NOT_EMPTY')
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
                self.assertEqual(approvals, [])
                self.assertEqual(native_auths, [])
                if njournal is not None:
                    self.assertEqual(njournal.statuses(), {})

        # Subset check (dirty <= authorized, NOT ==): valid strict subsets of authorized_files
        # must be accepted without WORKTREE_CHANGED (both empty set for authorized ignored file
        # and non-empty strict subset where another authorized file is unmodified).
        self.setUp()
        self.git('checkout', '--', 'a.txt')
        (self.repo / '.gitignore').write_text('ignored.txt\n', encoding='utf-8')
        self.git('add', '.gitignore')
        self.git('commit', '-m', 'ignore rule')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.request['base_sha'] = self.base
        self.request['head_sha'] = self.base
        (self.repo / 'ignored.txt').write_text('x\n', encoding='utf-8')
        _, plan = self._make_plan(authorized_files=['ignored.txt'])
        ex, _, _, _, _ = self._make_executor('direct', plan)
        dirty_empty = ex._dirty_worktree_paths()
        self.assertEqual(dirty_empty, set())
        self.assertLess(dirty_empty, {'ignored.txt'})
        try:
            ex._require_clean_outside_authorized()
        except d.Rejected as exc:
            self.fail(
                f'Unexpected domain rejection {exc} for valid empty strict subset '
                f"{dirty_empty!r} < {{'ignored.txt'}}"
            )

        self.setUp()
        _, plan_pair = self._make_plan(authorized_files=['a.txt', 'b.txt'])
        ex_pair, _, _, _, _ = self._make_executor('direct', plan_pair)
        dirty_sub = ex_pair._dirty_worktree_paths()
        self.assertEqual(dirty_sub, {'a.txt'})
        self.assertLess(dirty_sub, {'a.txt', 'b.txt'})
        try:
            ex_pair._require_clean_outside_authorized()
        except d.Rejected as exc:
            self.fail(
                f'Unexpected domain rejection {exc} for valid strict subset '
                f"{dirty_sub!r} < {{'a.txt', 'b.txt'}}"
            )

    def test_post_commit_drift_still_caught_by_prove_commit(self):
        _, plan = self._make_plan()
        ex, _, _, _, _ = self._make_executor('direct', plan)
        orig_verify_tree = ex._verify_tree

        def inject_post_commit_drift(tree):
            res = orig_verify_tree(tree)
            if tree is not None:
                (self.repo / 'post_commit_drift.txt').write_text('drift\n', encoding='utf-8')
            return res

        with patch.object(ex, '_verify_tree', side_effect=inject_post_commit_drift):
            self._rejected(ex.commit, 'WORKTREE_CHANGED')
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base)


if __name__ == '__main__':
    unittest.main()
