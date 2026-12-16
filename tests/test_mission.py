"""Gate 1 mission grants over the native delivery path. Disposable repositories and the hosted double only."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_delivery_native_integration as fx  # noqa: E402  (module import: its cases are not collected twice)

from kuwaken import delivery as d  # noqa: E402
from kuwaken import mission as m  # noqa: E402
from kuwaken import native_git as ng  # noqa: E402

OPERATIONS = ['stage', 'commit', 'push', 'pull_request']
# One fresh interpreter per invocation; only the hosted double's state is carried between them.
CHILD = """
import io, json, os, sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path[:0] = [sys.argv[1], os.path.join(sys.argv[1], 'tests')]
import test_delivery_native_integration as fx
from kuwaken import delivery as d
spec = json.loads(Path(sys.argv[2]).read_text())
host = fx.HostedDouble(Path(spec['repo']), spec['request'])
for key, value in spec['host'].items():
    setattr(host, key, value)
out = io.StringIO()
with patch('kuwaken.delivery_native.NativeRemote', return_value=host), patch('sys.stdin', io.StringIO()), \\
        redirect_stdout(out), redirect_stderr(io.StringIO()):
    code = d.main(spec['argv'])
spec['host'] = {k: getattr(host, k) for k in ('remote_head', 'pr', 'mutations')}
spec.update(code=code, result=json.loads(out.getvalue()))
Path(sys.argv[2]).write_text(json.dumps(spec))
"""


class MissionTests(unittest.TestCase):
    git = fx.NativeCLITests.git
    cli = fx.NativeCLITests.cli

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.directory = self.private / 'mission'
        self.directory.mkdir(mode=0o700)

    def envelope(self, **changes):
        value = dict(contract=m.GRANT_CONTRACT, gate='gate1', tier='supervised', mission='Change a',
                     repository=self.request['repository'], base_sha=self.base, branch='feature/test',
                     pr_base='master', allowed_paths=['a.txt'], operations=list(OPERATIONS),
                     required_checks=['ci-gate'], expires_at=int(time.time()) + 3600, attempt_limit=1,
                     minimum_assurance='POLICY_ONLY')
        value.update(changes)
        return value

    def capture(self, envelope=None, directory=None, answer='YES\n', tty=True, **kwargs):
        stdin = fx.io.StringIO(answer)
        with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty), \
                fx.redirect_stderr(fx.io.StringIO()):
            return m.capture(self.repo, envelope or self.envelope(), directory or self.directory, 'Owner', **kwargs)

    def test_gate_one_prompt_bytes_and_outcomes_are_unchanged(self):
        class Spy(fx.io.StringIO):
            flushes = 0

            def flush(self):
                Spy.flushes += 1
                super().flush()
        stdin, err = fx.io.StringIO('YES\n'), Spy()
        with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=True), fx.redirect_stderr(err):
            grant = m.capture(self.repo, self.envelope(), self.directory, 'Owner')
        self.assertGreaterEqual(Spy.flushes, 1)  # the prompt is flushed before the answer is read
        shown = json.dumps(grant, sort_keys=True, indent=2) + '\n'
        self.assertEqual(err.getvalue(), shown + 'Assurance is POLICY_ONLY. This is Gate 1 for delivery only, not acceptance.\n'
                                         'Type YES to grant this mission envelope: ')
        self.assertEqual((grant['backend'], grant['assurance']), ('trusted-terminal', 'POLICY_ONLY'))
        for answer, tty, reason in (('no\n', True, 'APPROVAL_REQUIRED'), ('', True, 'APPROVAL_REQUIRED'),
                                    ('YES\n', False, 'NON_INTERACTIVE_APPROVAL_REQUIRED')):
            fresh = self.private / ('again-' + reason + str(len(answer)) + str(tty))
            fresh.mkdir(mode=0o700)
            with self.subTest(answer=answer, tty=tty):
                stdin, err = fx.io.StringIO(answer), fx.io.StringIO()
                with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty), \
                        fx.redirect_stderr(err), self.assertRaisesRegex(d.Rejected, reason):
                    m.capture(self.repo, self.envelope(), fresh, 'Owner')
                self.assertEqual(err.getvalue() == '', not tty)  # no terminal: the grant is never even shown
                self.assertFalse((fresh / 'grant.json').exists())

    def test_a_terminal_that_hangs_up_after_the_check_gets_the_prompt_and_the_same_refusal(self):
        class Hangup(fx.io.StringIO):
            checks = 0

            def isatty(self):
                Hangup.checks += 1
                return Hangup.checks == 1  # a terminal when the gate starts, gone before the answer
        stdin, err = Hangup(''), fx.io.StringIO()
        with patch('sys.stdin', stdin), fx.redirect_stderr(err), self.assertRaisesRegex(d.Rejected, '^APPROVAL_REQUIRED$'):
            m.capture(self.repo, self.envelope(), self.directory, 'Owner')
        self.assertEqual((Hangup.checks, err.getvalue().endswith('Type YES to grant this mission envelope: ')), (1, True))
        self.assertFalse((self.directory / 'grant.json').exists())

    def test_the_envelope_form_of_grant_cannot_be_confirmed_without_a_terminal(self):
        spec = self.private / 'envelope.json'
        spec.write_text(json.dumps(self.envelope()), encoding='utf-8')
        argv = ['grant', '--repo', str(self.repo), '--envelope', str(spec), '--mission', str(self.directory),
                '--approver', 'Owner']
        for answer, tty, reason in (('YES\n', False, 'NON_INTERACTIVE_APPROVAL_REQUIRED'), ('no\n', True, 'APPROVAL_REQUIRED')):
            stdin, out = fx.io.StringIO(answer), fx.io.StringIO()
            with self.subTest(answer=answer, tty=tty), patch('sys.stdin', stdin), \
                    patch.object(stdin, 'isatty', return_value=tty), fx.redirect_stdout(out), \
                    fx.redirect_stderr(fx.io.StringIO()):
                code = m.main(argv)
            self.assertEqual((code, json.loads(out.getvalue())['reasons']), (2, [reason]))
            self.assertFalse((self.directory / 'grant.json').exists())

    def test_the_shared_confirmation_needs_a_real_terminal_and_a_typed_yes(self):
        try:
            import pty
        except ImportError:  # pragma: no cover - platforms without pty
            self.skipTest('no pty')
        code = 'import sys; sys.path.insert(0, %r); from kuwaken import mission; mission.require_terminal(); mission.confirm("Q: ")' % str(
            Path(m.__file__).resolve().parents[1])
        piped = subprocess.run([sys.executable, '-B', '-c', code], input='YES\n', capture_output=True, text=True)
        self.assertEqual(piped.returncode, 1)
        self.assertIn('NON_INTERACTIVE_APPROVAL_REQUIRED', piped.stderr)
        for typed, expected in ((b'YES\n', 0), (b'yes\n', 1)):
            master, slave = pty.openpty()
            try:
                done = subprocess.Popen([sys.executable, '-B', '-c', code], stdin=slave, stderr=subprocess.PIPE)
                os.write(master, typed)
                _, err = done.communicate(timeout=60)
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(done.returncode, expected, (typed, err))
            self.assertTrue(err.startswith(b'Q: '))

    def deliver(self, *more, **kwargs):
        return self.cli(*more, '--mission', str(kwargs.pop('directory', self.directory)), tty=False, **kwargs)

    def entries(self, event=None):
        lines = (self.directory / 'mission.jsonl').read_text().splitlines()
        return [e for e in map(json.loads, lines) if event is None or e['event'] == event]

    def refused(self, reason, *more, **kwargs):
        code, result, prompts = self.deliver(*more, **kwargs)
        self.assertEqual((code, result['reasons'], prompts), (2, [reason], ''))
        self.assertEqual(self.host.mutations, [])
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')

    def assert_one_consumption_each(self, grant):
        consumed = self.entries('consume')
        self.assertEqual([e['operation'] for e in consumed], OPERATIONS)
        self.assertEqual({e['grant_sha256'] for e in consumed}, {grant['digest']})
        self.assertEqual([e['operation'] for e in self.entries('settled')], OPERATIONS)
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')

    def test_one_grant_delivers_without_prompts_and_never_means_acceptance(self):
        grant = self.capture()
        code, result, prompts = self.deliver()
        self.assertEqual((code, result['status'], result['acceptance'], prompts), (1, 'CI_PENDING', 'PENDING', ''))
        self.assert_one_consumption_each(grant)
        native = [json.loads(x) for x in self.journal.read_text().splitlines()]
        self.assertEqual({e['authorization_id'] for e in native if e['event'] == 'begin'},
                         {'grant-' + grant['digest'][:32]})
        self.assertEqual([e['source'] for e in self.entries('settled')],
                         ['local-journal', 'local-git', 'remote-readback', 'remote-readback'])
        sha = result['commit_sha']
        before = len(self.entries())
        self.assertEqual(self.deliver('--candidate', sha)[1]['status'], 'CI_PENDING')
        self.assertEqual(len(self.entries()), before)
        for rows, status in (([{'name': 'ci-gate', 'bucket': 'fail'}], 'CI_FAILED'),
                             (b'authorization unavailable\n', 'CI_UNKNOWN'),
                             ([{'name': 'ci-gate', 'bucket': 'pass'}], 'DELIVERED')):
            self.host.ci_rows = rows
            self.assertEqual(self.deliver('--candidate', sha)[1]['status'], status)
        self.assertEqual([e['ci'] for e in self.entries('observed')],
                         ['CI_PENDING', 'CI_FAILED', 'CI_UNKNOWN', 'CI_PASS'])
        self.host.ref_drift = True
        self.assertEqual(self.deliver('--candidate', sha)[1]['reasons'], ['REMOTE_HEAD_CHANGED'])
        self.assertEqual(self.entries('stop')[-1]['reason'], 'REMOTE_HEAD_CHANGED')
        self.assertEqual(self.host.mutations, ['push', 'create'])
        with m.Mission(self.repo, self.directory) as held:
            view = held.declarations()
            self.assertEqual((view['remote'], view['acceptance'], view['assurance'], view['unsettled']),
                             ('NOT_OBSERVED', 'PENDING', 'POLICY_ONLY', []))
            for operation in ('merge', 'ready', 'accept'):
                with self.assertRaisesRegex(d.Rejected, '^OPERATION_NOT_GRANTED$'):
                    held.consume(operation, held.journal.entries[2]['plan_digest'], sha)

    def test_without_a_grant_prompts_are_unchanged(self):
        self.capture()
        code, result, prompts = self.cli(approvals='YES\n' * 4)
        self.assertEqual((code, prompts.count('Type YES')), (1, 4))
        self.assertEqual(self.entries('consume'), [])

    def test_capture_needs_a_terminal_confirmation_and_happens_once(self):
        for kwargs, reason in ((dict(tty=False), 'NON_INTERACTIVE_APPROVAL_REQUIRED'),
                               (dict(answer='y\n'), 'APPROVAL_REQUIRED')):
            with self.assertRaisesRegex(d.Rejected, '^%s$' % reason):
                self.capture(**kwargs)
            self.assertEqual(list(self.directory.iterdir()), [])
        self.refused('GRANT_MISSING')
        self.capture()
        with self.assertRaisesRegex(d.Rejected, '^GRANT_EXISTS$'):
            self.capture()

    def test_ungrantable_envelopes_are_never_captured(self):
        now = int(time.time())
        for changes, reason in ((dict(gate='gate2'), 'GRANT_GATE_MISMATCH'),
                                (dict(operations=['merge']), 'OPERATION_NOT_GRANTABLE'),
                                (dict(minimum_assurance='TECHNICALLY_ENFORCED'), 'ASSURANCE_UNAVAILABLE'),
                                (dict(expires_at=now - 1), 'GRANT_EXPIRY_INVALID'),
                                (dict(expires_at=now + m.MAX_LIFETIME + 60), 'GRANT_EXPIRY_INVALID'),
                                (dict(allowed_paths=['../a']), 'GRANT_INVALID')):
            with self.assertRaisesRegex(d.Rejected, '^%s$' % reason):
                self.capture(self.envelope(**changes))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_plan_outside_the_envelope_mutates_nothing(self):
        cases = (('GRANT_REPOSITORY_MISMATCH', dict(repository='https://github.com/o/other')),
                 ('GRANT_BASE_MISMATCH', dict(base_sha='f' * 40)),
                 ('GRANT_BRANCH_MISMATCH', dict(branch='feature/other')),
                 ('GRANT_BRANCH_MISMATCH', dict(pr_base='release')),
                 ('GRANT_PATH_OUTSIDE', dict(allowed_paths=['docs/'])),
                 ('OPERATION_NOT_GRANTED', dict(operations=['stage', 'commit'])),
                 ('OPERATION_NOT_GRANTED', dict(operations=[])),
                 ('GRANT_CHECKS_MISMATCH', dict(required_checks=[])))
        for index, (reason, changes) in enumerate(cases):
            directory = self.private / ('case%d' % index)
            directory.mkdir(mode=0o700)
            self.capture(self.envelope(**changes), directory)
            self.refused(reason, directory=directory)
        self.capture()
        self.refused('GRANT_ATTEMPT_EXCEEDED', '--attempt', '2')

    def test_no_unknown_backend_label_is_read_back_at_either_read_site(self):
        self.capture()
        path = self.directory / 'grant.json'
        original = path.read_bytes()
        for backend, assurance in (('claude-native', 'TECHNICALLY_ENFORCED'), ('Claude-Native', 'POLICY_ONLY'),
                                   ('claude-native ', 'POLICY_ONLY'), ('Trusted-Terminal', 'POLICY_ONLY'), ('trusted-terminal ', 'POLICY_ONLY'),
                                   ('', 'POLICY_ONLY'), ('trusted-terminal', 'policy_only'), ('other', '')):
            with self.subTest(backend=backend, assurance=assurance):
                value = dict(json.loads(original), backend=backend, assurance=assurance)
                value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
                path.write_bytes(d.canonical(value))
                self.refused('ASSURANCE_LABEL_UNPROVEN')
                journal = self.private / ('journal-%d' % len(backend + assurance))
                journal.mkdir(mode=0o700, exist_ok=True)
                with m.MissionJournal(journal / ('mission-%s-%s.jsonl' % (len(backend), len(assurance))),
                                      value['repository'], self.repo) as opened:
                    with self.assertRaisesRegex(d.Rejected, '^JOURNAL_INVALID$'):
                        opened.append('grant', grant_sha256=value['digest'], backend=backend, assurance=assurance,
                                      expires_at=value['expires_at'])
                    self.assertEqual([e['event'] for e in opened.entries], ['header'])
        path.write_bytes(original)
        self.assertEqual(self.deliver()[0], 1)  # the genuine grant is unaffected

    def test_expired_altered_relocated_or_unsafe_grant_mutates_nothing(self):
        past = int(time.time()) - 1000
        self.capture(self.envelope(expires_at=past + 10), clock=lambda: past)
        self.refused('GRANT_EXPIRED')
        shutil.rmtree(self.directory)
        self.directory.mkdir(mode=0o700)
        self.capture()
        path = self.directory / 'grant.json'
        original = path.read_bytes()

        def rewrite(reseal, **changes):
            value = dict(json.loads(original), **changes)
            if reseal:
                value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
            path.write_bytes(d.canonical(value))

        rewrite(False, allowed_paths=['a.txt', 'b.txt'])
        self.refused('GRANT_ALTERED')
        rewrite(True, allowed_paths=['a.txt', 'b.txt'])
        self.refused('GRANT_ALTERED')
        rewrite(True, assurance='TECHNICALLY_ENFORCED')
        self.refused('ASSURANCE_LABEL_UNPROVEN')
        path.write_bytes(original)
        copied = self.private / 'copied'
        shutil.copytree(self.directory, copied)
        copied.chmod(0o700)
        self.refused('GRANT_RELOCATED', directory=copied)
        path.chmod(0o640)
        self.refused('JOURNAL_PATH_INVALID')
        path.chmod(0o600)
        self.directory.chmod(0o755)
        self.refused('NATIVE_PRIVATE_JOURNAL_REQUIRED')
        self.directory.chmod(0o700)
        inside = self.repo / '.git' / 'mission'
        inside.mkdir(mode=0o700)
        self.refused('JOURNAL_INSIDE_REPOSITORY', directory=inside)
        journal = self.directory / 'mission.jsonl'
        journal.write_bytes(journal.read_bytes().replace(b'"expires_at":', b'"expires_at":1', 1))
        self.refused('JOURNAL_CHAIN_BROKEN')

    def test_denials_stop_and_are_recorded(self):
        self.capture()
        readonly = dict(self.host.gh_response('repo'), viewerPermission='READ')
        for name, replacement, reason in (
                ('gh_json', lambda *a: readonly, 'GH_WRITE_CAPABILITY_UNVERIFIED'),
                ('git_transport', fx.native.d.Rejected('NATIVE_COMMAND_FAILED'), 'NATIVE_COMMAND_FAILED')):
            with patch.object(self.host, name, side_effect=replacement):
                self.refused(reason)
            self.assertEqual(self.entries('stop')[-1]['reason'], reason)
        self.assertEqual(self.entries('consume'), [])

    def test_plan_cannot_be_sealed_late_or_changed(self):
        self.capture()
        self.git('commit', '-am', 'Change a')
        sha = self.git('rev-parse', 'HEAD').strip()
        code, result, _ = self.deliver('--candidate', sha)
        self.assertEqual((code, result['reasons']), (2, ['PLAN_SEALED_AFTER_MUTATION']))
        self.assertEqual((self.host.mutations, self.entries('sealed')), ([], []))
        self.git('reset', '--mixed', self.base)
        self.plan_path.write_bytes(d.canonical(d.plan(self.repo, self.request)[0]))
        sha = self.deliver()[1]['commit_sha']
        original = self.plan_path.read_bytes()
        value = json.loads(original)
        value['request']['authorization_ref'] = 'MISSION=other'
        value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
        self.plan_path.write_bytes(d.canonical(value))
        self.assertEqual(self.deliver('--candidate', sha)[1]['reasons'], ['PLAN_CHANGED_AFTER_SEAL'])
        self.plan_path.write_bytes(original)
        other = self.private / 'other.jsonl'
        self.assertEqual(self.deliver('--candidate', sha, journal=other)[1]['reasons'], ['MISSION_JOURNAL_MISMATCH'])
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_spending_rules_for_consumptions(self):
        self.capture()
        with m.Mission(self.repo, self.directory) as held:
            plan = json.loads(self.plan_path.read_text())
            held.seal(plan, self.base, self.journal, True)
            held.consume('stage', plan['digest'], self.base)
            held.consume('stage', plan['digest'], self.base)
            self.assertEqual(len(held.unsettled()), 1)
            with self.assertRaisesRegex(d.Rejected, '^MISSION_OUTCOME_UNRESOLVED$'):
                held.consume('commit', plan['digest'], self.base)
            held.settle('stage', 'local-journal', 'applied')
            with self.assertRaisesRegex(d.Rejected, '^MISSION_OPERATION_CONSUMED$'):
                held.consume('stage', plan['digest'], self.base)
            self.assertFalse(held.authorization('stage'))
            held.consume('push', plan['digest'], 'a' * 40)
            held.settle('push', 'remote-readback', 'a' * 40)
            with self.assertRaisesRegex(d.Rejected, '^MISSION_CANDIDATE_CHANGED$'):
                held.consume('pull_request', plan['digest'], 'b' * 40)
            held.clock = lambda: held.grant['expires_at']
            with self.assertRaisesRegex(d.Rejected, '^GRANT_EXPIRED$'):
                held.consume('commit', plan['digest'], self.base)

    def fresh(self):
        shutil.rmtree(self.private)
        self.tmp.cleanup()
        self.setUp()

    def test_interruption_before_the_durable_attempt_resumes_with_the_same_consumption(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                grant = self.capture()
                real = m.Mission.consume

                def consume(held, name, *args):
                    real(held, name, *args)
                    if name == operation:
                        raise KeyboardInterrupt

                with patch.object(m.Mission, 'consume', consume):
                    self.assertEqual(self.deliver()[0], 3)
                self.assertEqual(self.deliver()[0], 1)
                self.assert_one_consumption_each(grant)
                self.fresh()

    def test_interruption_after_each_mutation_reconciles_without_replay(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                grant = self.capture()
                if operation in ('stage', 'commit'):
                    real = ng.Journal.append

                    def append(journal, event, **kw):
                        if event == 'end' and kw['operation_id'].endswith('-%s-a1' % operation):
                            raise KeyboardInterrupt
                        return real(journal, event, **kw)

                    with patch.object(ng.Journal, 'append', append):
                        self.assertEqual(self.deliver()[0], 3)
                else:
                    self.host.interrupt = 'push' if operation == 'push' else 'create'
                    self.assertEqual(self.deliver()[0], 3)
                    self.host.interrupt = None
                self.assertEqual(self.deliver()[0], 1)
                self.assert_one_consumption_each(grant)
                self.fresh()

    def test_unresolved_attempts_block_without_retry_or_new_consumption(self):
        for operation, target, reason in (('stage', 'add', 'OPERATION_NOT_APPLIED'),
                                          ('commit', 'commit', 'OPERATION_NOT_APPLIED'),
                                          ('push', '_guarded_push', 'REMOTE_OUTCOME_AMBIGUOUS'),
                                          ('pull_request', 'create_pr', 'REMOTE_OUTCOME_AMBIGUOUS')):
            with self.subTest(operation=operation):
                self.capture()
                if operation in ('stage', 'commit'):
                    real = ng.GitAdapter._run

                    def run(adapter, *argv, **kw):
                        if argv[0] == target:
                            raise KeyboardInterrupt
                        return real(adapter, *argv, **kw)

                    interrupted = patch.object(ng.GitAdapter, '_run', run)
                else:
                    interrupted = patch.object(self.host, target, side_effect=KeyboardInterrupt)
                with interrupted:
                    self.assertEqual(self.deliver()[0], 3)
                spent, written = len(self.entries('consume')), list(self.host.mutations)
                head = self.git('rev-parse', 'HEAD')
                for _ in range(2):
                    code, result, _ = self.deliver()
                    self.assertEqual((code, result['reasons']), (2, [reason]))
                self.assertEqual((len(self.entries('consume')), self.host.mutations, self.git('rev-parse', 'HEAD')),
                                 (spent, written, head))
                self.assertEqual(spent, OPERATIONS.index(operation) + 1)
                self.fresh()

    def test_a_second_process_resumes_from_the_mission_directory(self):
        grant = self.capture()
        spec = self.private / 'process.json'
        argv = ['execute', '--native', '--repo', str(self.repo), '--input', str(self.plan_path), '--journal',
                str(self.journal), '--author-name', fx.IDENTITY[0], '--author-email', fx.IDENTITY[1],
                '--mission', str(self.directory)]
        spec.write_text(json.dumps(dict(repo=str(self.repo), request=self.request, argv=argv,
                                        host=dict(interrupt='push'))))
        root = str(Path(__file__).resolve().parents[1])

        def run():
            subprocess.run([sys.executable, '-B', '-c', CHILD, root, str(spec)], check=True, timeout=120)
            return json.loads(spec.read_text())

        first = run()
        self.assertEqual((first['code'], first['host']['mutations']), (3, ['push']))
        second = run()
        self.assertEqual((second['code'], second['result']['status']), (1, 'CI_PENDING'))
        self.host.mutations = second['host']['mutations']
        self.assert_one_consumption_each(grant)

    def test_command_line_status_reports_declarations_only(self):
        self.capture()
        out = fx.io.StringIO()
        with fx.redirect_stdout(out):
            self.assertEqual(m.main(['status', '--repo', str(self.repo), '--mission', str(self.directory)]), 0)
        self.assertEqual(json.loads(out.getvalue())['remote'], 'NOT_OBSERVED')
        with fx.redirect_stdout(fx.io.StringIO()), fx.redirect_stderr(fx.io.StringIO()):
            self.assertEqual(m.main(['grant']), 2)

    def test_s2_grant_persistence_order_and_interruption_fail_closed(self):
        """S2 (M-CORE-MIN-01): grant.json + dir fsync precedes mission.jsonl commit event; interruption leaves orphaned grant unexecutable."""
        env_doc = self.envelope(expires_at=1700003600)
        repo, grant, grant_path, journal_path = m.derive_grant(
            self.repo, env_doc, self.directory, 'Test', lambda: 1700000000, m.BACKEND)

        # Crash between grant.json creation and mission.jsonl journal creation (before journal exists):
        with patch.object(m, 'MissionJournal', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                m.record_grant(repo, grant, grant_path, journal_path)
        self.assertTrue(grant_path.is_file())
        self.assertFalse(journal_path.exists())
        # Orphaned grant.json NEVER establishes authorization:
        with self.assertRaisesRegex(d.Rejected, '^GRANT_MISSING$'):
            m.Mission(self.repo, self.directory, clock=lambda: 1700000000)

        # Crash after journal header creation, before 'grant' event append:
        self.fresh()
        env_doc = self.envelope(expires_at=1700003600)
        repo, grant, grant_path, journal_path = m.derive_grant(
            self.repo, env_doc, self.directory, 'Test', lambda: 1700000000, m.BACKEND)
        real_append = m.MissionJournal.append

        def fail_on_grant(journal_self, event, **fields):
            if event == 'grant':
                raise KeyboardInterrupt
            return real_append(journal_self, event, **fields)

        with patch.object(m.MissionJournal, 'append', fail_on_grant):
            with self.assertRaises(KeyboardInterrupt):
                m.record_grant(repo, grant, grant_path, journal_path)
        self.assertTrue(grant_path.is_file())
        self.assertTrue(journal_path.is_file())
        # Header-only journal without grant commit event fails closed:
        with self.assertRaisesRegex(d.Rejected, '^GRANT_ALTERED$'):
            m.Mission(self.repo, self.directory, clock=lambda: 1700000000)

        # Healthy path verifies parent-directory fsync occurs after grant.json and after mission.jsonl commit:
        self.fresh()
        env_doc = self.envelope(expires_at=1700003600)
        repo, grant, grant_path, journal_path = m.derive_grant(
            self.repo, env_doc, self.directory, 'Test', lambda: 1700000000, m.BACKEND)
        order = []
        real_fsync_dir = getattr(m, '_fsync_dir', None)
        self.assertIsNotNone(real_fsync_dir, '_fsync_dir helper required for durable commit ordering')

        def track_dir(path):
            order.append(('dir_fsync', Path(path), grant_path.exists(), journal_path.exists()))
            return real_fsync_dir(path)

        with patch.object(m, '_fsync_dir', side_effect=track_dir):
            m.record_grant(repo, grant, grant_path, journal_path)
        self.assertEqual(len(order), 2, order)
        self.assertEqual((order[0][2], order[0][3]), (True, False), 'grant.json must be fsynced before mission.jsonl')
        self.assertEqual((order[1][2], order[1][3]), (True, True), 'mission.jsonl commit must be followed by dir fsync')
        with m.Mission(self.repo, self.directory, clock=lambda: 1700000000) as held:
            self.assertEqual(held.grant['digest'], grant['digest'])


if __name__ == '__main__':
    unittest.main()
