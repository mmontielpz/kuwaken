"""Focused CLI tests for `ai-sdlc delivery execute` (disposable repositories only)."""

import configparser
import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kuwaken import delivery as d
from kuwaken import delivery_executor as de
from kuwaken import native_git as ng

ROOT = Path(__file__).resolve().parents[1]


class _TtyInput(io.StringIO):
    def isatty(self):
        return True


class DeliveryExecuteCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.repo = base / 'repo'
        self.meta = base / 'meta'
        self.repo.mkdir()
        self.meta.mkdir(mode=0o700)
        self._env = mock.patch.dict(os.environ, {'PATH': os.defpath, 'HOME': str(base)}, clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)

        self.git('init', '-b', 'feature/exec')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('remote', 'add', 'origin', 'https://example.invalid/o/r.git')
        (self.repo / 'a.txt').write_text('before\n', encoding='utf-8')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'baseline')
        self.base_sha = self.git('rev-parse', 'HEAD').strip()

        (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')
        self.request = {
            'repository': 'https://example.invalid/o/r',
            'expected_branch': 'feature/exec',
            'base_sha': self.base_sha,
            'head_sha': self.base_sha,
            'authorized_files': ['a.txt'],
            'operations': ['commit'],
            'commit': {'message': 'Bounded local change', 'signing': 'forbidden'},
            'remote': {
                'name': 'origin',
                'destination': 'https://example.invalid/o/r.git',
                'expected_ref': 'refs/heads/feature/exec',
                'expected_sha': None,
            },
            'pull_request': {'title': 'Bounded local change', 'body': '', 'base': 'master', 'draft': True},
            'required_ci': [],
            'authorization_ref': 'HUMAN-APPROVED',
            'executor': 'cli',
            'retry': {'max_attempts': 1, 'backoff_seconds': 0},
        }
        self.req_path = self.meta / 'request.json'
        self.req_path.write_text(json.dumps(self.request), encoding='utf-8')
        plan, _ = d.plan(self.repo, self.request)
        self.plan = plan
        self.plan_path = self.meta / 'plan.json'
        self.plan_path.write_text(json.dumps(plan), encoding='utf-8')
        self.journal_path = self.meta / 'journal.jsonl'

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode()

    def run_execute(self, stdin_obj=None, extra=(), journal=None, plan=None, author='Owner', email='owner@example.invalid'):
        jpath = str(self.journal_path if journal is None else journal)
        ppath = str(self.plan_path if plan is None else plan)
        argv = [
            'execute',
            '--repo', str(self.repo),
            '--input', ppath,
            '--journal', jpath,
            '--author-name', author,
            '--author-email', email,
            *extra,
        ]
        out, err = io.StringIO(), io.StringIO()
        in_stream = stdin_obj if stdin_obj is not None else io.StringIO('YES\n')
        with mock.patch.object(sys, 'stdin', in_stream), \
             contextlib.redirect_stdout(out), \
             contextlib.redirect_stderr(err):
            code = d.main(argv)
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_valid_approved_local_commit_and_journal(self):
        code, payload, err = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload['status'], 'COMMITTED')
        self.assertEqual(payload['mutations'], 'LOCAL_COMMIT_ONLY')
        self.assertIn('Type YES to approve local commit:', err)
        head = self.git('rev-parse', 'HEAD').strip()
        self.assertEqual(payload['commit_sha'], head)
        self.assertNotEqual(head, self.base_sha)
        msg = self.git('show', '-s', '--format=%B', head)
        self.assertIn('Bounded local change', msg)
        self.assertIn(ng.PROVENANCE_TRAILER + ':', msg)
        self.assertTrue(self.journal_path.is_file())
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_noninteractive_missing_negative_and_json_only_rejected(self):
        # Non-interactive stdin even with YES\n
        code, payload, _ = self.run_execute(io.StringIO('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['NON_INTERACTIVE_APPROVAL_REQUIRED'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertFalse(self.journal_path.exists())

        # Empty / EOF on TTY
        code, payload, _ = self.run_execute(_TtyInput(''))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['APPROVAL_DENIED'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

        # Negative or lowercase confirmation on TTY
        for reply in ('no\n', 'yes\n', 'y\n'):
            code, payload, _ = self.run_execute(_TtyInput(reply))
            self.assertEqual(code, 2)
            self.assertEqual(payload['reasons'], ['APPROVAL_DENIED'])
            self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_missing_or_invalid_sealed_plan_and_remote_ops_rejected(self):
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), plan=self.meta / 'missing.json')
        self.assertEqual(code, 3)

        bad_plan = dict(self.plan, digest='0' * 64)
        bad_path = self.meta / 'bad_plan.json'
        bad_path.write_text(json.dumps(bad_plan), encoding='utf-8')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), plan=bad_path)
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['DIGEST_MISMATCH'])

        remote_req = dict(self.request, operations=['commit', 'push'])
        remote_plan, _ = d.plan(self.repo, remote_req)
        remote_path = self.meta / 'remote_plan.json'
        remote_path.write_text(json.dumps(remote_plan), encoding='utf-8')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), plan=remote_path)
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['PREFLIGHT_NOT_READY'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_journal_custody_and_collision_rejected(self):
        # Inside repo
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), journal=self.repo / 'j.jsonl')
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['JOURNAL_INSIDE_REPOSITORY'])

        # Missing parent directory
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), journal=self.meta / 'missing' / 'j.jsonl')
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['JOURNAL_PATH_INVALID'])

        # Symlink journal
        sym = self.meta / 'sym.jsonl'
        sym.symlink_to(self.meta / 'real.jsonl')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), journal=sym)
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['JOURNAL_PATH_INVALID'])

        # Existing journal from a different repository
        other_repo = self.meta / 'other_repo'
        other_repo.mkdir()
        with ng.Journal(self.journal_path, 'https://example.invalid/other/repo', other_repo):
            pass
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['JOURNAL_REPOSITORY_MISMATCH'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_head_branch_dirty_and_protected_path_changes_rejected(self):
        # Dirty/unrelated file added after plan
        (self.repo / 'unrelated.txt').write_text('oops\n', encoding='utf-8')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['SNAPSHOT_CHANGED'])
        (self.repo / 'unrelated.txt').unlink()

        # Protected .gitattributes added
        (self.repo / '.gitattributes').write_text('* text=auto\n', encoding='utf-8')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertIn(payload['reasons'][0], ('ATTRIBUTES_UNSUPPORTED', 'SNAPSHOT_CHANGED'))
        (self.repo / '.gitattributes').unlink()

        # Branch changed
        self.git('checkout', '-q', '-b', 'feature/other')
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['BRANCH_CHANGED'])
        self.git('checkout', '-q', 'feature/exec')

        # HEAD changed
        (self.repo / 'b.txt').write_text('other\n', encoding='utf-8')
        self.git('add', 'b.txt')
        self.git('commit', '-m', 'advance')
        head_after = self.git('rev-parse', 'HEAD').strip()
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['HEAD_CHANGED'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), head_after)

    def test_invalid_author_attempt_and_ambiguous_interrupted_operation(self):
        code, payload, _ = self.run_execute(_TtyInput('YES\n'), email='not-an-email')
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['INVALID_IDENTITY'])

        code, payload, _ = self.run_execute(_TtyInput('YES\n'), extra=('--attempt', '0'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['INVALID_ATTEMPT'])

        # Simulate an interrupted/ambiguous stage operation in the external journal
        intent = {
            'operation': 'stage',
            'repository': self.request['repository'],
            'params': {'files': [['a.txt', '0' * 64, False]]},
        }
        with ng.Journal(self.journal_path, self.request['repository'], self.repo) as j:
            j.append(
                'begin',
                operation_id=f"{self.plan['digest']}-stage-a1",
                operation='stage',
                intent=intent,
                intent_sha256=d.digest(intent),
                authorization_id='auth-1',
                expected={'branch': 'feature/exec', 'head_sha': self.base_sha, 'staged': []},
                expected_post={'branch': 'feature/exec', 'head_sha': self.base_sha, 'staged': [['a.txt', '0' * 64, '100644']]},
            )
        code, payload, _ = self.run_execute(_TtyInput('YES\n'))
        self.assertEqual(code, 2)
        self.assertEqual(payload['reasons'], ['OPERATION_NOT_APPLIED'])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_existing_delivery_plan_verify_report_preserved(self):
        for cmd, inp in (('plan', self.req_path), ('verify', self.plan_path), ('report', self.plan_path)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = d.main([cmd, '--repo', str(self.repo), '--input', str(inp)])
            self.assertEqual(code, 0, out.getvalue())


_AUDIT_EVENTS = None


def _audit_recorder(event, args):
    if _AUDIT_EVENTS is None:
        return
    if event == 'open':
        path, mode, flags = args
        write_mode = isinstance(mode, str) and any(ch in mode for ch in ('w', 'a', 'x', '+'))
        write_flags = isinstance(flags, int) and bool(
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        )
        if write_mode or write_flags:
            _AUDIT_EVENTS.append((event, str(path), mode, flags))
    elif event in (
        'subprocess.Popen', 'os.posix_spawn', 'os.system',
        'os.remove', 'os.rename', 'os.replace', 'os.mkdir', 'os.rmdir', 'os.chmod', 'os.truncate',
    ):
        _AUDIT_EVENTS.append((event,))


sys.addaudithook(_audit_recorder)


class _FailFirstWrite(io.StringIO):
    def __init__(self):
        super().__init__()
        self.write_attempts = 0

    def write(self, s):
        self.write_attempts += 1
        if self.write_attempts == 1:
            raise BlockingIOError('transient stdout failure')
        return super().write(s)


class _FailNewlineWrite(io.StringIO):
    """Accepts the JSON body, then raises once on the trailing newline write."""

    def __init__(self):
        super().__init__()
        self.failed = False

    def write(self, s):
        if not self.failed and s == '\n':
            self.failed = True
            raise BlockingIOError('newline stdout failure')
        return super().write(s)


class _FailAlwaysWrite(io.StringIO):
    def __init__(self):
        super().__init__()
        self.write_attempts = 0

    def write(self, s):
        self.write_attempts += 1
        raise BlockingIOError('persistent stdout failure')


class DeliveryExecuteMutationReportingTests(unittest.TestCase):
    """F1-F16 truthful mutation-reporting tests for local `delivery execute` (AUD-01, boundary B1)."""

    setUp = DeliveryExecuteCliTests.setUp
    git = DeliveryExecuteCliTests.git

    def _run_raw(self, argv, stdin_obj=None, stdout_obj=None):
        out = stdout_obj if stdout_obj is not None else io.StringIO()
        err = io.StringIO()
        inp = stdin_obj if stdin_obj is not None else _TtyInput('YES\n')
        with mock.patch.object(sys, 'stdin', inp), \
             contextlib.redirect_stdout(out), \
             contextlib.redirect_stderr(err):
            code = d.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _exec_argv(self, *, plan=None, journal=None, email='owner@example.invalid', extra=()):
        return [
            'execute',
            '--repo', str(self.repo),
            '--input', str(self.plan_path if plan is None else plan),
            '--journal', str(self.journal_path if journal is None else journal),
            '--author-name', 'Owner',
            '--author-email', email,
            *extra,
        ]

    def _staged_files(self):
        out = self.git('diff', '--cached', '--name-only', '--no-renames')
        return [line for line in out.splitlines() if line]

    def _make_untracked_plan(self):
        (self.repo / 'untracked.txt').write_text('present before plan\n', encoding='utf-8')
        plan, ev = d.plan(self.repo, self.request)
        self.assertEqual(ev['status'], 'READY')
        plan_path = self.meta / 'plan_untracked.json'
        plan_path.write_text(json.dumps(plan), encoding='utf-8')
        return plan, plan_path

    def _journal_summary(self):
        with ng.Journal(self.journal_path, self.request['repository'], self.repo, create=False) as j:
            j.verify()
            return j.statuses(), list(j.entries), j.pending()

    def test_contract_doc_and_constants_in_sync(self):
        self.assertEqual(d.EXECUTE_MUTATIONS, ('NONE', 'UNKNOWN', 'LOCAL_COMMIT_ONLY'))
        self.assertEqual(
            d._HANDLED_ERRORS,
            (OSError, ValueError, TypeError, KeyError, UnicodeError, configparser.Error, RecursionError),
        )
        doc = (ROOT / 'docs' / 'DELIVERY_CONTRACT.md').read_text(encoding='utf-8')
        for value in d.EXECUTE_MUTATIONS:
            self.assertIn(f'`{value}`', doc)
        self.assertIn('For `plan`, `verify`, and `report`, `mutations` is always `NONE`.', doc)
        self.assertIn('## Local execute mutation reporting', doc)
        self.assertIn('### Output-stream and termination limits', doc)
        self.assertIn('Successful acceptance of data by a stream does not establish delivery to its underlying sink.', doc)
        self.assertIn('A function return does not guarantee successful subsequent flushing.', doc)
        self.assertIn('Output alone is not proof of the absence or presence of repository mutations.', doc)
        self.assertIn('handled inside `delivery_native.execute`', doc)
        self.assertIn('importing `delivery_native` itself', doc)
        self.assertNotIn('killed process prints nothing', doc)
        self.assertNotIn('no stdout JSON', doc)
        self.assertNotIn('exits without stdout JSON', doc)
        self.assertNotIn('remain on stdout', doc)
        self.assertNotIn('followed by the fallback JSON', doc)

    def test_f1_f2_f3_pre_boundary_refusals_report_none_and_are_read_only(self):
        global _AUDIT_EVENTS
        bad_plan = dict(self.plan, digest='0' * 64)
        bad_plan_path = self.meta / 'bad_plan.json'
        bad_plan_path.write_text(json.dumps(bad_plan), encoding='utf-8')

        sym_journal = self.meta / 'sym_j.jsonl'
        sym_journal.symlink_to(self.meta / 'target_j.jsonl')

        remote_req = dict(self.request, operations=['commit', 'push'])
        remote_plan, _ = d.plan(self.repo, remote_req)
        remote_plan_path = self.meta / 'remote_plan.json'
        remote_plan_path.write_text(json.dumps(remote_plan), encoding='utf-8')

        cases = [
            ('F1_usage', ['execute', '--bad-flag'], _TtyInput('YES\n'), 2, 'BLOCKED', 'USAGE'),
            ('F1_identity', self._exec_argv(email='invalid'), _TtyInput('YES\n'), 2, 'BLOCKED', 'INVALID_IDENTITY'),
            ('F1_journal_in_repo', self._exec_argv(journal=self.repo / 'j.jsonl'), _TtyInput('YES\n'), 2, 'BLOCKED', 'JOURNAL_INSIDE_REPOSITORY'),
            ('F1_journal_symlink', self._exec_argv(journal=sym_journal), _TtyInput('YES\n'), 2, 'BLOCKED', 'JOURNAL_PATH_INVALID'),
            ('F1_journal_missing_parent', self._exec_argv(journal=self.meta / 'nope' / 'j.jsonl'), _TtyInput('YES\n'), 2, 'BLOCKED', 'JOURNAL_PATH_INVALID'),
            ('F2_missing_plan_oserror', self._exec_argv(plan=self.meta / 'absent.json'), _TtyInput('YES\n'), 3, 'UNKNOWN', 'UNREADABLE_OR_INVALID_INPUT'),
            ('F2_digest_mismatch', self._exec_argv(plan=bad_plan_path), _TtyInput('YES\n'), 2, 'BLOCKED', 'DIGEST_MISMATCH'),
            ('F2_not_ready', self._exec_argv(plan=remote_plan_path), _TtyInput('YES\n'), 2, 'BLOCKED', 'PREFLIGHT_NOT_READY'),
            ('F3_non_tty', self._exec_argv(), io.StringIO('YES\n'), 2, 'BLOCKED', 'NON_INTERACTIVE_APPROVAL_REQUIRED'),
            ('F3_denied_no', self._exec_argv(), _TtyInput('no\n'), 2, 'BLOCKED', 'APPROVAL_DENIED'),
            ('F3_denied_eof', self._exec_argv(), _TtyInput(''), 2, 'BLOCKED', 'APPROVAL_DENIED'),
        ]
        for name, argv, stdin_obj, exp_rc, exp_status, exp_reason in cases:
            with self.subTest(case=name):
                events = []
                _AUDIT_EVENTS = events
                try:
                    rc, raw, _ = self._run_raw(argv, stdin_obj=stdin_obj)
                finally:
                    _AUDIT_EVENTS = None
                payload = json.loads(raw)
                self.assertEqual(rc, exp_rc, payload)
                self.assertEqual(list(payload.keys()), ['contract', 'status', 'reasons', 'mutations'])
                self.assertEqual(payload['status'], exp_status)
                self.assertEqual(payload['reasons'], [exp_reason])
                self.assertEqual(payload['mutations'], 'NONE')
                self.assertEqual(events, [], f'pre-B side effects observed for {name}: {events}')
                self.assertFalse(self.journal_path.exists())
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

        # F2 uninspectable repo before approval (chmod 000 .git, non-root)
        if os.geteuid() != 0:
            git_dir = self.repo / '.git'
            os.chmod(git_dir, 0o000)
            events = []
            _AUDIT_EVENTS = events
            try:
                rc, raw, _ = self._run_raw(self._exec_argv(), stdin_obj=_TtyInput('YES\n'))
            finally:
                _AUDIT_EVENTS = None
                os.chmod(git_dir, 0o700)
            payload = json.loads(raw)
            self.assertEqual(rc, 3)
            self.assertEqual(payload['status'], 'UNKNOWN')
            self.assertEqual(payload['reasons'], ['UNREADABLE_OR_INVALID_INPUT'])
            self.assertEqual(payload['mutations'], 'NONE')
            self.assertEqual(events, [])
            self.assertFalse(self.journal_path.exists())

        # Positive control: spy fires when boundary B1 is crossed on a normal commit
        pos_events = []
        _AUDIT_EVENTS = pos_events
        try:
            rc, raw, _ = self._run_raw(self._exec_argv(), stdin_obj=_TtyInput('YES\n'))
        finally:
            _AUDIT_EVENTS = None
        self.assertEqual(rc, 0, raw)
        self.assertTrue(len(pos_events) > 0, 'positive control: audit spy must record post-B writes/subprocesses')

    def test_f4_post_approval_import_permission_error_reports_unknown(self):
        orig_import = __import__
        for target_mod in ('delivery_executor', 'native_git'):
            with self.subTest(module=target_mod):
                def fail_import(name, globals=None, locals=None, fromlist=(), level=0):
                    if name == target_mod and level == 1:
                        raise PermissionError(f'simulated unreadable {target_mod}')
                    return orig_import(name, globals, locals, fromlist, level)

                with mock.patch('builtins.__import__', side_effect=fail_import):
                    rc, raw, err = self._run_raw(self._exec_argv())
                payload = json.loads(raw)
                self.assertEqual(rc, 3)
                self.assertEqual(list(payload.keys()), ['contract', 'status', 'reasons', 'mutations'])
                self.assertEqual(payload['status'], 'UNKNOWN')
                self.assertEqual(payload['reasons'], ['UNREADABLE_OR_INVALID_INPUT'])
                self.assertEqual(payload['mutations'], 'UNKNOWN')
                self.assertIn('Type YES to approve local commit:', err)
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
                self.assertFalse(self.journal_path.exists())

    def test_f5_journal_constructor_refusals_and_oserror_report_unknown(self):
        # Torn tail
        torn = b'{"partial": true'
        self.journal_path.write_bytes(torn)
        rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['JOURNAL_TORN_TAIL'], 'UNKNOWN'))
        self.assertEqual(self.journal_path.read_bytes(), torn)
        self.journal_path.unlink()

        # Corrupt line
        corrupt = b'not-json\n'
        self.journal_path.write_bytes(corrupt)
        rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['JOURNAL_INVALID'], 'UNKNOWN'))
        self.assertEqual(self.journal_path.read_bytes(), corrupt)
        self.journal_path.unlink()

        # Locked journal
        self.journal_path.write_bytes(b'')
        fd = os.open(str(self.journal_path), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, raw, _ = self._run_raw(self._exec_argv())
        finally:
            os.close(fd)
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['JOURNAL_LOCKED'], 'UNKNOWN'))
        self.journal_path.unlink()

        # Repository mismatch
        other_repo = self.meta / 'other_repo'
        other_repo.mkdir()
        with ng.Journal(self.journal_path, 'https://example.invalid/other/repo', other_repo):
            pass
        before_bytes = self.journal_path.read_bytes()
        rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['JOURNAL_REPOSITORY_MISMATCH'], 'UNKNOWN'))
        self.assertEqual(self.journal_path.read_bytes(), before_bytes)
        self.journal_path.unlink()

        # Handled OSError raised inside Journal constructor
        with mock.patch.object(ng.Journal, '__init__', side_effect=OSError('simulated open failure')):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (3, 'UNKNOWN', ['UNREADABLE_OR_INVALID_INPUT'], 'UNKNOWN'))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_f6_post_journal_pre_stage_refusal_reports_unknown(self):
        stage_id = f"{self.plan['digest']}-stage-a1"
        intent = {
            'operation': 'stage',
            'repository': self.request['repository'],
            'params': {'files': [['a.txt', '0' * 64, False]]},
        }
        with ng.Journal(self.journal_path, self.request['repository'], self.repo) as j:
            j.append(
                'begin',
                operation_id=stage_id,
                operation='stage',
                intent=intent,
                intent_sha256=d.digest(intent),
                authorization_id='auth-1',
                expected={'branch': 'feature/exec', 'head_sha': self.base_sha, 'staged': []},
                expected_post={'branch': 'feature/exec', 'head_sha': self.base_sha, 'staged': [['a.txt', '0' * 64, '100644']]},
            )
        before_bytes = self.journal_path.read_bytes()
        rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['OPERATION_NOT_APPLIED'], 'UNKNOWN'))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        # Original bytes survive as a prefix; reconciliation appends RECONCILED_NOT_APPLIED (pending -> not_applied).
        after_bytes = self.journal_path.read_bytes()
        self.assertTrue(after_bytes.startswith(before_bytes))
        self.assertGreater(len(after_bytes), len(before_bytes))
        statuses, entries, pending = self._journal_summary()
        self.assertEqual(statuses, {stage_id: 'not_applied'})
        self.assertEqual(pending, [])
        self.assertEqual(entries[-1]['event'], 'recovery')
        self.assertEqual(entries[-1]['operation_id'], stage_id)
        self.assertEqual(entries[-1]['status'], 'RECONCILED_NOT_APPLIED')

    def test_f7_failed_stage_without_mutation_reports_unknown(self):
        orig_run = ng.GitAdapter._run

        def fail_add(adapter_self, *argv, **kw):
            if argv and argv[0] == 'add':
                raise d.Rejected('GIT_FAILED')
            return orig_run(adapter_self, *argv, **kw)

        with mock.patch.object(ng.GitAdapter, '_run', fail_add):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['GIT_FAILED'], 'UNKNOWN'))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual(self._staged_files(), [])
        stage_id = f"{self.plan['digest']}-stage-a1"
        statuses, entries, pending = self._journal_summary()
        self.assertEqual(statuses, {stage_id: 'failed'})
        self.assertEqual(pending, [])
        self.assertEqual(entries[-1]['event'], 'end')
        self.assertEqual(entries[-1]['result'], 'failed')
        self.assertEqual(entries[-1]['detail'], 'GIT_FAILED')

    def test_f8_post_stage_refusal_and_failed_commit_after_stage_report_unknown(self):
        # (a) Stage applied, then refusal before commit
        with mock.patch.object(ng.GitAdapter, 'commit', side_effect=d.Rejected('COMMIT_DENIED_INJECTED')):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['COMMIT_DENIED_INJECTED'], 'UNKNOWN'))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual(self._staged_files(), ['a.txt'])
        stage_id_a = f"{self.plan['digest']}-stage-a1"
        statuses_a, _, pending_a = self._journal_summary()
        self.assertEqual(statuses_a, {stage_id_a: 'applied'})
        self.assertEqual(pending_a, [])

        # Fresh fixture for (b): stage applied, then git commit fails
        self.setUp()
        orig_run = ng.GitAdapter._run

        def fail_commit(adapter_self, *argv, **kw):
            if argv and argv[0] == 'commit':
                raise d.Rejected('GIT_FAILED')
            return orig_run(adapter_self, *argv, **kw)

        with mock.patch.object(ng.GitAdapter, '_run', fail_commit):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['GIT_FAILED'], 'UNKNOWN'))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual(self._staged_files(), ['a.txt'])
        stage_id_b = f"{self.plan['digest']}-stage-a1"
        commit_id_b = f"{self.plan['digest']}-commit-a1"
        statuses_b, entries_b, pending_b = self._journal_summary()
        self.assertEqual(statuses_b, {stage_id_b: 'applied', commit_id_b: 'failed'})
        self.assertEqual(pending_b, [])
        self.assertEqual(entries_b[-1]['detail'], 'GIT_FAILED')

    def test_f9_indeterminate_git_outcome_reports_unknown(self):
        orig_run = ng.GitAdapter._run
        orig_observe = ng.GitAdapter._observe
        hit = {'commit': False}

        def fail_commit(adapter_self, *argv, **kw):
            if argv and argv[0] == 'commit':
                hit['commit'] = True
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')
            return orig_run(adapter_self, *argv, **kw)

        def fail_obs(adapter_self, branch=True):
            if hit['commit']:
                raise d.Rejected('GIT_OUTCOME_UNKNOWN')
            return orig_observe(adapter_self, branch=branch)

        with mock.patch.object(ng.GitAdapter, '_run', fail_commit), \
             mock.patch.object(ng.GitAdapter, '_observe', fail_obs):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['GIT_OUTCOME_UNKNOWN'], 'UNKNOWN'))
        with ng.Journal(self.journal_path, self.request['repository'], self.repo, create=False) as j:
            self.assertEqual(j.pending(), [f"{self.plan['digest']}-commit-a1"])

    def test_f10_applied_commit_followed_by_postcondition_refusal_reports_unknown(self):
        # (a) Applied commit followed by post-commit WORKTREE_CHANGED inside prove_commit:259
        orig_verify_tree = de.Executor._verify_tree

        def verify_tree_then_drift(exec_self, tree):
            res = orig_verify_tree(exec_self, tree)
            if tree is not None:
                (self.repo / 'untracked.txt').write_text('post-commit drift\n', encoding='utf-8')
            return res

        with mock.patch.object(de.Executor, '_verify_tree', verify_tree_then_drift):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        head = self.git('rev-parse', 'HEAD').strip()
        self.assertNotEqual(head, self.base_sha)
        self.assertEqual(
            self.git('diff-tree', '--no-commit-id', '--name-only', '--no-renames', '-r', head).splitlines(),
            ['a.txt'],
        )
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['WORKTREE_CHANGED'], 'UNKNOWN'))
        self.assertEqual(list(payload.keys()), ['contract', 'status', 'reasons', 'mutations'])
        statuses, _, pending = self._journal_summary()
        self.assertEqual(statuses, {f"{self.plan['digest']}-stage-a1": 'applied',
                                    f"{self.plan['digest']}-commit-a1": 'applied'})
        self.assertEqual(pending, [])

    def test_f10b_applied_commit_plus_midrun_drift_and_uninspectable_git_report_unknown(self):
        # (b) Clean worktree at plan, drift after commit (independent of AUD-02)
        orig_commit = ng.GitAdapter.commit

        def commit_then_drift(adapter_self, op_id, message, files):
            r = orig_commit(adapter_self, op_id, message, files)
            (self.repo / 'midrun.txt').write_text('drift\n', encoding='utf-8')
            return r

        with mock.patch.object(ng.GitAdapter, 'commit', commit_then_drift):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (2, 'BLOCKED', ['SNAPSHOT_CHANGED'], 'UNKNOWN'))
        statuses_b, _, pending_b = self._journal_summary()
        self.assertEqual(statuses_b, {f"{self.plan['digest']}-stage-a1": 'applied',
                                      f"{self.plan['digest']}-commit-a1": 'applied'})
        self.assertEqual(pending_b, [])

        # (c) Uninspectable .git after commit (non-root)
        if os.geteuid() != 0:
            self.setUp()
            git_dir = self.repo / '.git'

            def commit_then_lock(adapter_self, op_id, message, files):
                r = orig_commit(adapter_self, op_id, message, files)
                os.chmod(git_dir, 0o000)
                return r

            try:
                with mock.patch.object(ng.GitAdapter, 'commit', commit_then_lock):
                    rc, raw, _ = self._run_raw(self._exec_argv())
            finally:
                os.chmod(git_dir, 0o700)
            payload = json.loads(raw)
            self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
            self.assertIn(
                (rc, payload["status"]),
                ((2, "BLOCKED"), (3, "UNKNOWN")),
            )
            self.assertEqual(payload['mutations'], 'UNKNOWN')
            statuses_c, _, pending_c = self._journal_summary()
            self.assertEqual(statuses_c, {f"{self.plan['digest']}-stage-a1": 'applied',
                                          f"{self.plan['digest']}-commit-a1": 'applied'})
            self.assertEqual(pending_c, [])

    def test_f11_journal_append_failure_after_commit_reports_unknown(self):
        orig_append = ng.Journal.append

        def fail_commit_end(journal_self, event, **fields):
            if event == 'end' and fields.get('operation_id', '').endswith('-commit-a1'):
                raise OSError('disk full on commit end')
            return orig_append(journal_self, event, **fields)

        with mock.patch.object(ng.Journal, 'append', fail_commit_end):
            rc, raw, _ = self._run_raw(self._exec_argv())
        payload = json.loads(raw)
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (3, 'UNKNOWN', ['UNREADABLE_OR_INVALID_INPUT'], 'UNKNOWN'))
        stage_id = f"{self.plan['digest']}-stage-a1"
        commit_id = f"{self.plan['digest']}-commit-a1"
        statuses, _, pending = self._journal_summary()
        self.assertEqual(statuses, {stage_id: 'applied', commit_id: 'pending'})
        self.assertEqual(pending, [commit_id])

    def test_f12_success_stdout_write_failure_after_commit_reports_unknown(self):
        # (a) First-write transient failure -> fallback UNKNOWN JSON emitted, exit 3
        buf = _FailFirstWrite()
        rc, raw, _ = self._run_raw(self._exec_argv(), stdout_obj=buf)
        payload = json.loads(raw)
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                         (3, 'UNKNOWN', ['UNREADABLE_OR_INVALID_INPUT'], 'UNKNOWN'))
        statuses, _, pending = self._journal_summary()
        self.assertEqual(statuses, {f"{self.plan['digest']}-stage-a1": 'applied',
                                    f"{self.plan['digest']}-commit-a1": 'applied'})
        self.assertEqual(pending, [])

        # (b) Partial write: newline fails after COMMITTED body accepted -> multiple JSON objects on stdout
        self.setUp()
        buf_nl = _FailNewlineWrite()
        rc_nl, raw_nl, _ = self._run_raw(self._exec_argv(), stdout_obj=buf_nl)
        self.assertEqual(rc_nl, 3)
        self.assertIn('"status": "COMMITTED"', raw_nl)
        self.assertIn('"mutations": "UNKNOWN"', raw_nl)
        statuses_nl, _, _ = self._journal_summary()
        self.assertEqual(statuses_nl, {f"{self.plan['digest']}-stage-a1": 'applied',
                                       f"{self.plan['digest']}-commit-a1": 'applied'})

        # (c) Persistent write failure: fallback write also raises -> exception propagates, no exit code
        self.setUp()
        buf_all = _FailAlwaysWrite()
        with self.assertRaises(BlockingIOError):
            self._run_raw(self._exec_argv(), stdout_obj=buf_all)
        self.assertGreaterEqual(buf_all.write_attempts, 2)
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        statuses_all, _, _ = self._journal_summary()
        self.assertEqual(statuses_all, {f"{self.plan['digest']}-stage-a1": 'applied',
                                        f"{self.plan['digest']}-commit-a1": 'applied'})

    def test_f13_refusal_stdout_write_failure_propagates_without_reclassification(self):
        # (a) Pre-B Rejected
        buf = _FailFirstWrite()
        with self.assertRaises(BlockingIOError):
            self._run_raw(['execute', '--bad-flag'], stdout_obj=buf)
        self.assertEqual(buf.write_attempts, 1)
        self.assertEqual(buf.getvalue(), '')

        # (b) Pre-B _HANDLED_ERRORS
        buf = _FailFirstWrite()
        with self.assertRaises(BlockingIOError):
            self._run_raw(self._exec_argv(plan=self.meta / 'absent.json'), stdout_obj=buf)
        self.assertEqual(buf.write_attempts, 1)
        self.assertEqual(buf.getvalue(), '')

        # (c) Post-B Rejected after commit (P0-A-D RC1 regression test!)
        orig_verify_tree = de.Executor._verify_tree

        def verify_tree_then_drift(exec_self, tree):
            res = orig_verify_tree(exec_self, tree)
            if tree is not None:
                (self.repo / 'untracked.txt').write_text('post-commit drift\n', encoding='utf-8')
            return res

        buf = _FailFirstWrite()
        with mock.patch.object(de.Executor, '_verify_tree', verify_tree_then_drift):
            with self.assertRaises(BlockingIOError):
                self._run_raw(self._exec_argv(), stdout_obj=buf)
        self.assertEqual(buf.write_attempts, 1)
        self.assertEqual(buf.getvalue(), '')
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

        # (d) Post-B _HANDLED_ERRORS (Journal.__init__ OSError)
        self.setUp()
        buf = _FailFirstWrite()
        with mock.patch.object(ng.Journal, '__init__', side_effect=OSError('journal io')):
            with self.assertRaises(BlockingIOError):
                self._run_raw(self._exec_argv(), stdout_obj=buf)
        self.assertEqual(buf.write_attempts, 1)
        self.assertEqual(buf.getvalue(), '')

        # (e) Partial refusal write: newline fails after refusal JSON body accepted -> propagates, body stays on stdout
        buf_nl = _FailNewlineWrite()
        with self.assertRaises(BlockingIOError):
            self._run_raw(['execute', '--bad-flag'], stdout_obj=buf_nl)
        partial = json.loads(buf_nl.getvalue())
        self.assertEqual((partial['status'], partial['reasons'], partial['mutations']), ('BLOCKED', ['USAGE'], 'NONE'))

    def test_f14_unhandled_exceptions_propagate_without_stdout_json(self):
        # Pre-B unhandled exceptions
        for exc_cls in (KeyboardInterrupt, ImportError, RuntimeError):
            with self.subTest(phase='pre_B', exc=exc_cls.__name__):
                out = io.StringIO()
                with mock.patch.object(d, 'verify', side_effect=exc_cls('pre-B boom')):
                    with self.assertRaises(exc_cls):
                        self._run_raw(self._exec_argv(), stdout_obj=out)
                self.assertEqual(out.getvalue(), '')

        # Post-B unhandled exception after commit
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(de.Executor, 'prove_commit', side_effect=KeyboardInterrupt('post-commit SIGINT')), \
             mock.patch.object(sys, 'stdin', _TtyInput('YES\n')), \
             contextlib.redirect_stdout(out), \
             contextlib.redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt):
                d.main(self._exec_argv())
        self.assertEqual(out.getvalue(), '')
        self.assertIn('Type YES to approve local commit:', err.getvalue())
        self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

    def test_f15_f16_success_byte_exact_and_other_commands_preserved(self):
        # F15: byte-exact success JSON
        rc, raw, _ = self._run_raw(self._exec_argv())
        self.assertEqual(rc, 0, raw)
        head = self.git('rev-parse', 'HEAD').strip()
        expected_obj = {
            'contract': d.CONTRACT,
            'status': 'COMMITTED',
            'plan_digest': self.plan['digest'],
            'commit_sha': head,
            'branch': self.request['expected_branch'],
            'journal': str(self.journal_path),
            'mutations': 'LOCAL_COMMIT_ONLY',
        }
        expected_raw = json.dumps(expected_obj, sort_keys=True, ensure_ascii=True, allow_nan=False) + '\n'
        self.assertEqual(raw, expected_raw)

        # F16: recover returns NONE; native offline refusal returns UNKNOWN
        rec_rc, rec_raw, _ = self._run_raw([
            'recover', '--repo', str(self.repo), '--journal', str(self.journal_path),
            '--repository', self.request['repository'], '--branch', self.request['expected_branch'],
        ])
        rec_payload = json.loads(rec_raw)
        self.assertEqual((rec_rc, rec_payload['status'], rec_payload['mutations']), (0, 'RECONCILED', 'NONE'))

        nat_rc, nat_raw, _ = self._run_raw(['execute', '--native', *self._exec_argv()[1:]])
        nat_payload = json.loads(nat_raw)
        self.assertEqual((nat_rc, nat_payload['status'], nat_payload['mutations']), (2, 'BLOCKED', 'UNKNOWN'))

        # Direct 1-arg execute_cli(argv) backward compatibility against a fresh, valid, current plan (R13)
        self.setUp()
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(sys, 'stdin', _TtyInput('no\n')), contextlib.redirect_stdout(out), \
             contextlib.redirect_stderr(err):
            with self.assertRaises(d.Rejected) as cm:
                d.execute_cli(self._exec_argv()[1:])
        self.assertEqual(str(cm.exception), 'APPROVAL_DENIED')
        self.assertIn('Type YES to approve local commit:', err.getvalue())
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertFalse(self.journal_path.exists())

    def test_repeated_invocations_do_not_leak_armed_state(self):
        # First invocation fails post-B -> UNKNOWN
        self.journal_path.write_bytes(b'{"torn": true')
        rc1, raw1, _ = self._run_raw(self._exec_argv())
        p1 = json.loads(raw1)
        self.assertEqual((rc1, p1['reasons'], p1['mutations']), (2, ['JOURNAL_TORN_TAIL'], 'UNKNOWN'))

        # Subsequent pre-B refusals in the same process must report NONE (no leaked armed state)
        rc2, raw2, _ = self._run_raw(self._exec_argv(), stdin_obj=_TtyInput('no\n'))
        p2 = json.loads(raw2)
        self.assertEqual((rc2, p2['reasons'], p2['mutations']), (2, ['APPROVAL_DENIED'], 'NONE'))

        rc3, raw3, _ = self._run_raw(self._exec_argv(plan=self.meta / 'absent.json'))
        p3 = json.loads(raw3)
        self.assertEqual((rc3, p3['status'], p3['mutations']), (3, 'UNKNOWN', 'NONE'))

    def test_aud02_cli_pre_stage_cleanliness_refusals_and_controls(self):
        # S1-S4: pre-existing unauthorized dirtiness sealed in plan is refused before staging/committing
        # while preserving AUD-01 post-B1 mutations=UNKNOWN reporting and Option 1 verify=READY parity note.
        def _setup_with_b():
            self.setUp()
            self.git('checkout', '--', 'a.txt')
            (self.repo / 'b.txt').write_text('tracked\n', encoding='utf-8')
            self.git('add', 'b.txt')
            self.git('commit', '-m', 'add b')
            self.base_sha = self.git('rev-parse', 'HEAD').strip()
            self.request['base_sha'] = self.base_sha
            self.request['head_sha'] = self.base_sha
            (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')

        dirty_cases = (
            ('S1_untracked', lambda r: (r / 'untracked.txt').write_text('junk\n', encoding='utf-8')),
            ('S2_nested_untracked', lambda r: (
                (r / 'sub').mkdir(exist_ok=True),
                (r / 'sub' / 'extra.txt').write_text('nested\n', encoding='utf-8'),
            )),
            ('S3_modified_tracked', lambda r: (r / 'b.txt').write_text('modified\n', encoding='utf-8')),
            ('S4_deleted_tracked', lambda r: (r / 'b.txt').unlink()),
        )
        for name, mutate in dirty_cases:
            with self.subTest(scenario=name):
                _setup_with_b()
                mutate(self.repo)
                plan, _ = d.plan(self.repo, self.request)
                self.assertEqual(d.verify(self.repo, plan)['status'], 'READY')
                plan_path = self.meta / f'{name}_plan.json'
                plan_path.write_text(json.dumps(plan), encoding='utf-8')
                index_before = (self.repo / '.git' / 'index').read_bytes()

                rc, raw, _ = self._run_raw(self._exec_argv(plan=plan_path))
                payload = json.loads(raw)
                self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                                 (2, 'BLOCKED', ['WORKTREE_CHANGED'], 'UNKNOWN'))
                self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
                self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
                self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index_before)
                statuses, _, pending = self._journal_summary()
                self.assertEqual(statuses, {})
                self.assertEqual(pending, [])

        # S5: .gitignore'd file outside authorized_files -> COMMITTED
        with self.subTest(scenario='S5_ignored_file'):
            _setup_with_b()
            self.git('checkout', '--', 'a.txt')
            (self.repo / '.gitignore').write_text('cache.ignored\n', encoding='utf-8')
            self.git('add', '.gitignore')
            self.git('commit', '-m', 'ignore rule')
            self.base_sha = self.git('rev-parse', 'HEAD').strip()
            self.request['base_sha'] = self.base_sha
            self.request['head_sha'] = self.base_sha
            (self.repo / 'a.txt').write_text('after\n', encoding='utf-8')
            (self.repo / 'cache.ignored').write_text('cache\n', encoding='utf-8')
            plan, _ = d.plan(self.repo, self.request)
            plan_path = self.meta / 's5_plan.json'
            plan_path.write_text(json.dumps(plan), encoding='utf-8')
            rc, raw, _ = self._run_raw(self._exec_argv(plan=plan_path))
            payload = json.loads(raw)
            self.assertEqual((rc, payload['status'], payload['mutations']), (0, 'COMMITTED', 'LOCAL_COMMIT_ONLY'))
            self.assertNotEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)

        # S7: authorized untracked new file -> COMMITTED
        with self.subTest(scenario='S7_authorized_untracked'):
            _setup_with_b()
            (self.repo / 'new.txt').write_text('authorized new\n', encoding='utf-8')
            req = dict(self.request, authorized_files=['a.txt', 'new.txt'])
            plan, _ = d.plan(self.repo, req)
            plan_path = self.meta / 's7_plan.json'
            plan_path.write_text(json.dumps(plan), encoding='utf-8')
            rc, raw, _ = self._run_raw(self._exec_argv(plan=plan_path))
            payload = json.loads(raw)
            self.assertEqual((rc, payload['status'], payload['mutations']), (0, 'COMMITTED', 'LOCAL_COMMIT_ONLY'))
            head = self.git('rev-parse', 'HEAD').strip()
            self.assertNotEqual(head, self.base_sha)
            self.assertEqual(
                self.git('diff-tree', '--no-commit-id', '--name-only', '--no-renames', '-r', head).splitlines(),
                ['a.txt', 'new.txt'],
            )

        # S6: pre-staged unrelated file preserves INDEX_NOT_EMPTY precedence over WORKTREE_CHANGED
        with self.subTest(scenario='S6_index_not_empty_precedence'):
            _setup_with_b()
            (self.repo / 'b.txt').write_text('staged unrelated\n', encoding='utf-8')
            self.git('add', 'b.txt')
            plan, _ = d.plan(self.repo, self.request)
            plan_path = self.meta / 's6_plan.json'
            plan_path.write_text(json.dumps(plan), encoding='utf-8')
            rc, raw, _ = self._run_raw(self._exec_argv(plan=plan_path))
            payload = json.loads(raw)
            self.assertEqual((rc, payload['status'], payload['reasons'], payload['mutations']),
                             (2, 'BLOCKED', ['INDEX_NOT_EMPTY'], 'UNKNOWN'))
            self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base_sha)
            statuses, _, pending = self._journal_summary()
            self.assertEqual(statuses, {})
            self.assertEqual(pending, [])


if __name__ == '__main__':
    unittest.main()
