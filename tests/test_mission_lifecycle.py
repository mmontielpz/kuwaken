"""MISSION-LIFECYCLE-001 Slice A: successive missions, resolution and the owner's explicit end."""

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kuwaken import check as kw_check  # noqa: E402
from kuwaken import adapters, cli, delivery as d, mission as m, mission_run as mr  # noqa: E402
from tests.test_dx_autonomy import Base, FakeClaude, Tty, git  # noqa: E402


def contents(directory):
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob('*'))
            if p.is_file() and not p.name.startswith('.')}


class Lifecycle(Base):
    def slot(self, number=1):
        base = mr.default_directory(self.repo, 'main')
        return base if number == 1 else base.parent / ('%s-%d' % (base.name, number))

    def new(self, directory=None, text='change a', **kwargs):
        return kw_check.start_local_mission(
            self.repo, text, ['a.txt'], ['%s -c pass' % sys.executable], mission_dir=directory, approver='owner',
            confirm_fn=kwargs.pop('confirm_fn', lambda preview: None), **kwargs)

    def end(self, outcome='COMPLETED', directory=None, answer='YES\n', env=None):
        argv = ['end', '--repo', str(self.repo), '--outcome', outcome]
        if directory:
            argv += ['--mission', str(directory)]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), mock.patch('sys.stdin', Tty(answer)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = m.main(argv)
        return code, out.getvalue() + err.getvalue()

    def refused(self, reason, call, *args, **kwargs):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(d.Rejected, '^%s$' % reason):
                call(*args, **kwargs)


class CodexDaemonTests(unittest.TestCase):
    def test_guided_0_180_0_stays_out_of_the_background_server_and_exec_is_unchanged(self):
        profile = {'mode': 'observe', 'args': [], 'mission_dir': None, 'evidence_dir': None}

        def argv(version, *mode_args):
            with mock.patch.object(mr, '_codex_config', return_value=({}, {}, version)), \
                    mock.patch.object(adapters, 'codex_policy', return_value=None), \
                    mock.patch.object(cli, '_require_launcher_now'), \
                    mock.patch.object(cli, '_session_env', return_value={}), \
                    mock.patch.dict(os.environ, {'KUWAKEN_SESSION': ''}):
                return cli._native_invocation('codex', 'codex', '.', profile, 'kw', mode_args)[0]

        self.assertEqual(argv('0.180.0'), ['codex', '--no-daemon'])
        self.assertEqual(argv('0.180.0', 'exec', '--json'), ['codex', 'exec', '--json'])
        self.assertEqual(argv('0.179.0'), ['codex'])


class SuccessionTests(Lifecycle):
    def test_check_in_a_launched_session_uses_the_session_mission(self):
        elsewhere = self.slot().parent.parent / 'chosen'
        self.new(directory=elsewhere)
        session = {'KUWAKEN_SESSION': '1', 'KUWAKEN_REPO': str(self.repo), 'KUWAKEN_MISSION_DIR': str(elsewhere)}
        with mock.patch.dict(os.environ, session):
            self.assertEqual(kw_check.run_check(str(self.repo))['status'], 'PASS')
        self.refused('MISSION_DIRECTORY_UNSAFE', kw_check.run_check, str(self.repo))

    def test_second_mission_after_end_leaves_the_first_byte_identical(self):
        first = self.new(text='Añadir el primer cambio')
        self.assertEqual(Path(first['mission_dir']), self.slot())
        self.assertEqual(self.end()[0], 0)
        before = contents(self.slot())
        second = self.new()
        self.assertEqual(Path(second['mission_dir']), self.slot(2))
        self.assertEqual(mr.current_directory(self.repo, 'main'), self.slot(2))
        self.assertEqual(contents(self.slot()), before)
        self.assertEqual(kw_check.run_check(str(self.repo))['status'], 'PASS')

    def test_unfinished_and_expired_missions_are_never_superseded(self):
        self.new()
        self.refused('GRANT_EXISTS', self.new)
        self.refused('MISSION_UNFINISHED', self.new, self.tmp / 'elsewhere')
        with mock.patch('time.time', return_value=10 ** 10):
            self.assertEqual(mr.mission_state(self.repo, self.slot()), 'EXPIRED')
            self.refused('GRANT_EXISTS', self.new)
        self.assertFalse(self.slot(2).exists())

    def test_two_unfinished_missions_require_an_explicit_choice(self):
        self.new()
        self.assertEqual(self.end()[0], 0)
        self.new()
        (self.slot() / 'end.json').unlink()  # an older runtime or a manual edit
        self.refused('MISSION_AMBIGUOUS', mr.current_directory, self.repo, 'main')
        self.refused('MISSION_AMBIGUOUS', kw_check.run_check, str(self.repo))
        self.refused('MISSION_AMBIGUOUS', self.new)
        self.assertEqual(kw_check.run_check(str(self.repo), str(self.slot(2)))['status'], 'PASS')
        self.assertEqual(self.end('ABANDONED', self.slot())[0], 0)
        self.assertEqual(mr.current_directory(self.repo, 'main'), self.slot(2))

    def test_an_existing_explicit_directory_still_works(self):
        self.new(self.mission)
        self.assertEqual(kw_check.run_check(str(self.repo), str(self.mission))['status'], 'PASS')


class UnsafeRecordTests(Lifecycle):
    def test_interrupted_creation_blocks_until_it_is_abandoned(self):
        with mock.patch.object(m, 'record_grant', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.new()
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'PARTIAL')
        self.refused('MISSION_INCOMPLETE', self.new)
        self.assertEqual(self.end('COMPLETED')[0], 2)
        self.assertEqual(self.end('ABANDONED')[0], 0)
        self.assertEqual(Path(self.new()['mission_dir']), self.slot(2))

    def test_partial_malformed_and_symlinked_directories_refuse(self):
        self.new()
        original = (self.slot() / 'grant.json').read_bytes()
        (self.slot() / 'grant.json').write_bytes(b'{')
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'UNREADABLE')
        self.refused('GRANT_EXISTS', self.new)
        (self.slot() / 'grant.json').unlink()
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'PARTIAL')
        (self.slot() / 'grant.json').write_bytes(original)
        self.assertEqual(self.end()[0], 2)  # the rewritten grant has the wrong mode: not a readable mission
        shutil.move(self.slot(), self.tmp / 'moved')
        self.slot().symlink_to(self.tmp / 'moved')
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'UNSAFE')
        self.assertEqual(self.end('ABANDONED')[0], 2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(d.Rejected):
            self.new()
        self.assertFalse(self.slot(2).exists())

    def test_an_invalid_or_transplanted_end_record_is_not_terminal(self):
        self.new()
        self.assertEqual(self.end()[0], 0)
        path = self.slot() / 'end.json'
        good = path.read_bytes()
        value = json.loads(good)
        for bad in (b'{', d.canonical(dict(value, outcome='ABANDONED')), d.canonical(dict(value, extra=1))):
            path.write_bytes(bad)
            self.assertEqual(mr.mission_state(self.repo, self.slot()), 'UNSAFE')
            self.refused('MISSION_ENDED', kw_check.run_check, str(self.repo))
        path.write_bytes(good)
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'ENDED')


class EndTests(Lifecycle):
    def test_record_is_an_owner_declaration_bound_to_the_mission(self):
        self.new()
        code, out = self.end('INTEGRATED_OUTSIDE')
        self.assertEqual(code, 0, out)
        self.assertIn('not acceptance', out)
        value = json.loads((self.slot() / 'end.json').read_bytes())
        self.assertEqual((value['outcome'], value['mission_directory']), ('INTEGRATED_OUTSIDE', str(self.slot())))
        self.assertEqual((self.slot() / 'end.json').stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.slot() / 'acceptance.json').exists())

    def test_refusals_write_nothing(self):
        self.new()
        before = contents(self.slot())
        for kwargs, reason in ((dict(answer='no\n'), 'APPROVAL'), (dict(env={'KUWAKEN_SESSION': '1'}), 'IN_SESSION'),
                               (dict(outcome='DONE'), 'usage')):
            code, out = self.end(**kwargs)
            self.assertNotEqual(code, 0, reason)
        with mock.patch('sys.stdin', io.StringIO('YES\n')), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(m.main(['end', '--repo', str(self.repo), '--outcome', 'COMPLETED']), 0)
        self.assertEqual(contents(self.slot()), before)

    def test_duplicate_end_is_refused_and_does_not_rewrite(self):
        self.new()
        self.assertEqual(self.end()[0], 0)
        before = contents(self.slot())
        code, out = self.end('ABANDONED')
        self.assertEqual(code, 2)
        self.assertIn('MISSION_ENDED', out)
        self.assertEqual(contents(self.slot()), before)

    def test_an_unsettled_operation_only_allows_abandoned(self):
        self.new()
        pending = mock.patch.object(m.Mission, 'unsettled', return_value=[{'operation': 'commit'}])
        pending.start()
        self.addCleanup(pending.stop)
        for outcome in ('COMPLETED', 'INTEGRATED_OUTSIDE'):
            code, out = self.end(outcome)
            self.assertEqual(code, 2)
            self.assertIn('MISSION_OUTCOME_UNRESOLVED', out)
        self.assertEqual(self.end('ABANDONED')[0], 0)
        self.assertEqual(json.loads((self.slot() / 'end.json').read_bytes())['unsettled'], ['commit'])

    def test_an_ended_mission_refuses_execution_and_delivery(self):
        self.new()
        self.assertEqual(self.end()[0], 0)
        for directory in (None, str(self.slot())):
            self.refused('MISSION_ENDED', kw_check.run_check, str(self.repo), directory)
        self.refused('MISSION_ENDED', kw_check.create_bundle, self.repo, self.slot())
        self.refused('MISSION_ENDED', mr.resume, self.repo, self.slot(), 'message')
        with mock.patch.object(m, 'require_terminal'):
            self.refused('MISSION_ENDED', mr.accept, self.repo, self.slot())
        with m.Mission(self.repo, self.slot()) as held:  # inspection stays; no authority can be spent
            self.refused('MISSION_ENDED', held.consume, 'commit', '0' * 64, '0' * 40)


class ClosedAndInspectionTests(Lifecycle):
    def close(self, **receipt):
        """The records a Gate 2 closure leaves; the closure itself is covered by the delivery tests."""
        with m.Mission(self.repo, self.slot()) as held:
            gate1 = held.grant['digest']
        value = dict(contract=mr.LIFECYCLE_CONTRACT, status='CLOSED', gate1_sha256=gate1, gate2_sha256='a' * 64)
        mr._write(self.slot() / 'acceptance.json', d.canonical({'digest': 'a' * 64}))
        mr._write(self.slot() / 'closure-receipt.json', d.canonical(dict(value, **receipt)))

    def test_a_closed_mission_is_terminal_and_a_new_one_starts(self):
        self.new()
        self.close()
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'CLOSED')
        self.refused('MISSION_CLOSED', kw_check.run_check, str(self.repo))
        self.assertIn('MISSION_CLOSED', self.end()[1])
        self.assertEqual(Path(self.new()['mission_dir']), self.slot(2))

    def test_a_receipt_that_does_not_match_the_grant_closes_nothing(self):
        self.new()
        self.close(gate1_sha256='b' * 64)
        self.assertEqual(mr.mission_state(self.repo, self.slot()), 'UNREADABLE')
        self.refused('GRANT_EXISTS', self.new)

    def test_history_stays_readable_and_refused_checks_write_nothing(self):
        self.new()
        self.assertEqual(self.end()[0], 0)
        before = contents(self.slot())
        self.refused('MISSION_ENDED', kw_check.run_check, str(self.repo))
        for argv in (['status', '--repo', str(self.repo)], ['status', '--repo', str(self.repo), '--mission',
                                                            str(self.slot())]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(m.main(argv), 0)
            self.assertIn('grant_sha256', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            cli.main(['status', '--repo', str(self.repo)])
        self.assertIn('ENDED', out.getvalue())
        self.assertEqual(contents(self.slot()), before)

    def test_a_mission_in_use_cannot_be_ended(self):
        self.new()
        with m.Mission(self.repo, self.slot()):
            for outcome in ('COMPLETED', 'ABANDONED'):
                self.assertNotEqual(self.end(outcome)[0], 0)
        self.assertFalse((self.slot() / 'end.json').exists())
        with kw_check._exclusive_lock(self.slot() / '.check.lock'):
            self.assertIn('MISSION_BUSY', self.end('ABANDONED')[1])
        self.assertFalse((self.slot() / 'end.json').exists())


class LaunchedSuccessionTests(FakeClaude):
    def test_two_launched_missions_with_project_defaults_and_bound_briefs(self):
        git(self.repo, 'config', 'kuwaken.check', '%s -c pass' % sys.executable)
        git(self.repo, 'config', 'kuwaken.agent', 'claude')
        argv = ('mission', 'start', '--repo', str(self.repo), '--allow', 'a.txt', '--mission-text')
        code, _, err = self.run_kw(*argv, 'Primera misión')
        self.assertEqual(code, 0, err)
        first = mr.default_directory(self.repo, 'main')
        code, _, err = self.run_kw(*argv, 'again')
        self.assertNotEqual(code, 0)
        self.assertIn('kw mission end', err)
        self.assertEqual(self.run_kw('mission', 'end', '--repo', str(self.repo), '--outcome', 'COMPLETED')[0], 0)
        before = contents(first)
        code, _, err = self.run_kw(*argv, 'Segunda misión')
        self.assertEqual(code, 0, err)
        second = first.parent / (first.name + '-2')
        self.assertEqual(len(self.launches()), 2)
        self.assertIn('Segunda misión', (second / 'brief' / 'BRIEF.md').read_text(encoding='utf-8'))
        with m.Mission(self.repo, second) as held:
            self.assertIn(kw_check.BRIEF_BINDING, held.grant['mission'])
        code, _, err = self.run_kw('claude', '--repo', str(self.repo), '--mission', str(first))
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.launches()), 2)
        self.assertEqual(contents(first), before)
        git(self.repo, 'config', '--add', 'kuwaken.minutes', '9')
        report = kw_check.run_check(str(self.repo))
        self.assertEqual(report['status'], 'BLOCKED', report)


class ConcurrencyTests(Lifecycle):
    def test_a_start_that_overlaps_another_is_refused(self):
        outcomes = []

        def second(preview):
            try:
                self.new(self.tmp / 'other')
            except d.Rejected as error:
                outcomes.append(str(error))

        self.new(confirm_fn=second)
        self.assertEqual(outcomes, ['MISSION_START_LOCKED'])
        self.assertFalse((self.tmp / 'other').exists())

    def test_a_lock_held_by_another_process_refuses(self):
        fd = os.open(self.repo / '.git', os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.refused('MISSION_START_LOCKED', self.new)
        self.assertFalse(self.slot().exists())


if __name__ == '__main__':
    unittest.main()
