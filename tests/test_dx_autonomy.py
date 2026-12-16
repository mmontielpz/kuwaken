"""DX-AUTONOMY-001: launch grants, one-command launch, session records and the reviewer handoff."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kuwaken import check as kw_check  # noqa: E402
from kuwaken import cli, delivery as d, mission as m  # noqa: E402


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return subprocess.run(['git', '-C', str(repo), *args], env=env, capture_output=True, text=True, check=True,
                          timeout=20).stdout


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.repo = self.tmp / 'proj'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.name', 'Test Owner')
        git(self.repo, 'config', 'user.email', 'owner@example.test')
        (self.repo / 'a.txt').write_text('one\n', encoding='utf-8')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'init')
        self.mission = self.tmp / 'mission'
        environment = mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.tmp / 'state'), 'KUWAKEN_SESSION': '',
                                                   'KUWAKEN_REPO': '', 'KUWAKEN_MISSION_DIR': ''})
        environment.start()
        self.addCleanup(environment.stop)

    def start(self, **kwargs):
        seen = []
        result = kw_check.start_local_mission(
            self.repo, kwargs.pop('text', 'change a'), ['a.txt'], ['%s -c pass' % sys.executable],
            mission_dir=self.mission, approver='owner', confirm_fn=seen.append, **kwargs)
        return result, seen[0]

    def grant(self):
        with m.Mission(self.repo, self.mission) as held:
            return held.grant


class GrantOperationTests(Base):
    def test_plain_start_keeps_its_operations(self):
        _, preview = self.start()
        self.assertEqual(preview['operations'], ['stage', 'commit'])
        self.assertEqual(self.grant()['operations'], ['stage', 'commit'])

    def test_an_empty_grant_is_previewed_and_recorded_as_empty(self):
        _, preview = self.start(operations=())
        self.assertEqual(preview['operations'], [])
        self.assertIn('reconciliation', preview['operations_note'])
        self.assertEqual(self.grant()['operations'], [])

    def test_unknown_operations_stay_ungrantable(self):
        with self.assertRaisesRegex(d.Rejected, '^OPERATION_NOT_GRANTABLE$'):
            self.start(operations=('merge',))
        self.assertFalse(self.mission.exists())

FAKE_CLAUDE = """#!%s
import json, os, signal, sys
if sys.argv[1:] == ['--version']:
    print('9.9.9 (fake)')
elif sys.argv[1:] == ['--help']:
    print('  --permission-mode <mode>   Permission mode (choices: "acceptEdits", %%s"manual", "plan")' %% os.environ.get('FAKE_AUTO', ''))
    print('  --other <x>   "auto"')
else:
    with open(os.environ['FAKE_LOG'], 'a') as stream:
        stream.write(json.dumps(sys.argv[1:]) + '\\n')
    if os.environ.get('FAKE_SIGNAL'):
        os.kill(os.getpid(), signal.SIGKILL)
"""


class Tty(io.StringIO):
    def isatty(self):
        return True


class LaunchTests(Base):
    def setUp(self):
        super().setUp()
        tools = self.tmp / 'tools'
        tools.mkdir()
        fake = tools / 'claude'
        fake.write_text(FAKE_CLAUDE % sys.executable, encoding='utf-8')
        fake.chmod(0o755)
        self.log = self.tmp / 'launches.jsonl'
        environment = mock.patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH'],
                                                   'FAKE_LOG': str(self.log), 'FAKE_AUTO': '"auto", ',
                                                   'FAKE_SIGNAL': ''})
        environment.start()
        self.addCleanup(environment.stop)
        launcher = mock.patch.object(cli, '_resolve_launcher', return_value=(str(self.tmp / 'bin' / 'kw'), None))
        launcher.start()
        self.addCleanup(launcher.stop)

    def run_kw(self, *argv, answer='YES\n'):
        out, err = Tty(), Tty()
        with mock.patch('sys.stdin', Tty(answer)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def launch(self, *extra, answer='YES\n'):
        return self.run_kw('mission', 'start', '--repo', str(self.repo), '--mission', str(self.mission),
                           '--mission-text', 'change a', '--allow', 'a.txt', '--check', '%s -c pass' % sys.executable,
                           '--launch', 'claude', *extra, answer=answer)

    def launches(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def telemetry(self):
        return json.loads((self.mission / 'telemetry.json').read_text())

    def status(self):
        with mock.patch.dict(os.environ, {'KUWAKEN_REPO': str(self.repo), 'KUWAKEN_MISSION_DIR': str(self.mission)}):
            code, out, err = self.run_kw('mission', 'status')
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def test_one_command_grants_prepares_context_and_launches(self):
        code, out, err = self.launch('--minutes', '30')
        self.assertEqual(code, 0, out + err)
        argv, = self.launches()
        brief = self.mission / 'brief' / 'BRIEF.md'
        self.assertIn(str(brief), argv[0])  # the prompt comes first, so no list-style flag can swallow it
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'manual')
        self.assertEqual(argv[argv.index('--add-dir') + 1], str(brief.parent))
        self.assertIn('--session-id', argv)
        self.assertIn('Bash(git commit:*)', argv)
        text = brief.read_text()
        for expected in ('change a', 'a.txt', '-c pass', 'NOT_ENFORCED', '30 minutes', 'kw check',
                         '.claude/skills/kuwaken/SKILL.md', 'effective: UNKNOWN'):
            self.assertIn(expected, text)
        self.assertEqual(self.grant()['operations'], [])
        self.assertTrue((self.repo / '.claude/skills/kuwaken/SKILL.md').is_file())
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')
        self.assertIn('.claude/skills/kuwaken/', err)  # previewed before the question
        self.assertLess(err.index('repository_changes'), err.index('Type YES'))
        report = kw_check.run_check(self.repo, self.mission)
        self.assertEqual((report['status'], report['violation_paths']), ('PASS', []), report['reasons'])

    def test_allow_commit_is_the_only_way_to_grant_git_operations(self):
        self.assertEqual(self.launch('--allow-commit')[0], 0)
        self.assertEqual(self.grant()['operations'], ['stage', 'commit'])

    def test_refusing_gate_one_changes_nothing(self):
        exclude = self.repo / '.git' / 'info' / 'exclude'
        before = exclude.read_bytes()
        code, _, err = self.launch(answer='no\n')
        self.assertEqual(code, 2, err)
        self.assertEqual((self.launches(), exclude.read_bytes()), ([], before))
        self.assertFalse((self.repo / '.claude').exists())
        self.assertFalse((self.repo / '.mcp.json').exists())
        self.assertFalse(self.mission.exists())

    def test_existing_user_files_block_before_gate_one_and_are_kept(self):
        mine = self.repo / '.claude/skills/kuwaken/SKILL.md'
        mine.parent.mkdir(parents=True)
        mine.write_text('my own instructions\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'mine')
        code, _, err = self.launch()
        self.assertEqual(code, 2, err)
        self.assertIn('SKILL_PREPARATION_BLOCKED', err)
        self.assertNotIn('Type YES', err)
        self.assertEqual(mine.read_text(), 'my own instructions\n')
        self.assertFalse(self.mission.exists())

    def test_a_users_mcp_file_is_neither_edited_nor_hidden(self):
        (self.repo / '.mcp.json').write_text('{"mcpServers": {}}\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'mcp')
        code, out, err = self.launch()
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.repo / '.mcp.json').read_text(), '{"mcpServers": {}}\n')
        self.assertNotIn('/.mcp.json', (self.repo / '.git/info/exclude').read_text())

    def test_auto_mode_is_requested_only_when_authorized_and_never_claimed_active(self):
        code, out, err = self.launch('--auto')
        self.assertEqual(code, 0, out + err)
        argv, = self.launches()
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'auto')
        self.assertIn('Bash(git push:*)', argv)
        self.assertIn('requested=auto effective=UNKNOWN', err)
        start, = self.telemetry()['session_starts']
        self.assertEqual((start['requested_permission_mode'], start['effective_permission_mode']), ('auto', 'UNKNOWN'))
        relaunch = ('claude', '--repo', str(self.repo), '--mission', str(self.mission))
        self.assertEqual(self.run_kw(*relaunch)[0], 0)
        self.assertEqual(self.launches()[-1][1], 'manual')  # relaunching without --auto stays manual
        self.assertEqual(self.run_kw(*relaunch, '--auto')[0], 0)
        self.assertEqual(self.launches()[-1][1], 'auto')

    def test_auto_is_refused_when_gate_one_did_not_authorize_it(self):
        self.assertEqual(self.launch()[0], 0)
        code, _, err = self.run_kw('claude', '--repo', str(self.repo), '--mission', str(self.mission), '--auto')
        self.assertEqual(code, 2, err)
        self.assertIn('AUTO_MODE_NOT_AUTHORIZED', err)
        self.assertEqual(len(self.launches()), 1)

    def test_unsupported_auto_mode_blocks_before_gate_one(self):
        with mock.patch.dict(os.environ, {'FAKE_AUTO': ''}):
            code, _, err = self.launch('--auto')
        self.assertEqual(code, 2, err)
        self.assertIn('AUTO_MODE_UNSUPPORTED', err)
        self.assertNotIn('Type YES', err)
        self.assertFalse(self.mission.exists())

    def test_launch_only_options_need_launch(self):
        for extra in (('--auto',), ('--allow-commit',), ('--minutes', '5')):
            code, _, err = self.run_kw('mission', 'start', '--repo', str(self.repo), '--mission-text', 't',
                                       '--allow', 'a.txt', '--check', 'true', *extra)
            self.assertEqual(code, 2, err)
            self.assertIn('usage', err)

    def test_session_start_and_end_are_recorded(self):
        self.assertEqual(self.launch('--minutes', '5')[0], 0)
        data = self.telemetry()
        (start,), (end,) = data['session_starts'], data['sessions']
        self.assertEqual((end['launch_id'], end['state']), (start['launch_id'], 'ENDED'))
        self.assertEqual(start['budget'], {'seconds': 300, 'enforcement': 'NOT_ENFORCED'})
        status = self.status()
        self.assertEqual((status['open_sessions'], status['budget_enforcement']), (0, 'NOT_ENFORCED'))

    def test_a_signalled_session_is_recorded_as_such(self):
        with mock.patch.dict(os.environ, {'FAKE_SIGNAL': '1'}):
            self.assertEqual(self.launch()[0], 2)
        end, = self.telemetry()['sessions']
        self.assertEqual(end['state'], 'SIGNALLED')

    def test_an_interrupted_launcher_records_the_interruption_or_leaves_the_session_open(self):
        real = subprocess.run

        def interrupt(argv, *args, **kwargs):
            if '--session-id' in argv:
                raise KeyboardInterrupt
            return real(argv, *args, **kwargs)

        with mock.patch.object(cli.subprocess, 'run', interrupt):
            code, _, err = self.launch()
        self.assertEqual(code, 130, err)
        self.assertIn('The mission is granted', err)
        self.assertEqual(self.telemetry()['sessions'][0]['state'], 'INTERRUPTED')
        data = self.telemetry()
        data['sessions'] = []  # the launcher itself was killed: only the start record exists
        (self.mission / 'telemetry.json').write_text(json.dumps(data))
        self.assertEqual(self.status()['open_sessions'], 1)

    def test_a_launch_refused_at_admission_is_not_left_open(self):
        def refuse(*args):
            raise d.Rejected('GRANT_EXPIRED')

        with mock.patch.object(cli, '_confirm_launch', refuse):
            code, _, err = self.launch()
        self.assertEqual(code, 2, err)
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.telemetry()['sessions'][0]['state'], 'LAUNCH_FAILED')
        self.assertEqual(self.status()['open_sessions'], 0)

    def test_status_reports_the_last_check(self):
        self.assertEqual(self.launch()[0], 0)
        self.assertIsNone(self.status()['last_check'])
        kw_check.run_check(self.repo, self.mission)
        last = self.status()['last_check']
        self.assertEqual((last['attempt'], last['status']), (1, 'PASS'))

class HandoffTests(Base):
    def setUp(self):
        super().setUp()
        self.start(operations=())
        (self.repo / 'a.txt').write_text('two\n', encoding='utf-8')

    def kw(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['mission', 'handoff', '--repo', str(self.repo), '--mission', str(self.mission), *extra])
        return code, out.getvalue(), err.getvalue()

    def bundle(self):
        code, out, err = self.kw('--json')
        self.assertEqual(code, 0, out + err)
        value = json.loads(out)
        return value, Path(value['bundle'])

    def verdict(self, manifest, directory, **changes):
        value = {'contract': 'kuwaken-review-verdict/1', 'candidate_tree': manifest['candidate_tree'],
                 'diff_sha256': manifest['diff_sha256'], 'verdict': 'ACCEPT', 'findings': []}
        value.update(changes)
        (directory / 'verdict.json').write_text(json.dumps(value))

    def rejected(self, reason):
        code, out, err = self.kw('--record', '--json')
        self.assertEqual(code, 2, out + err)
        self.assertEqual(json.loads(out)['reasons'], [reason])

    def test_bundle_is_candidate_bound_and_leaves_index_and_tree_alone(self):
        (self.repo / 'new.txt').write_text('untracked\n', encoding='utf-8')
        state = git(self.repo, 'status', '--porcelain', '-uall')
        index = (self.repo / '.git' / 'index').read_bytes()
        manifest, directory = self.bundle()
        self.assertEqual((self.repo / '.git' / 'index').read_bytes(), index)
        self.assertEqual(git(self.repo, 'status', '--porcelain', '-uall'), state)
        diff = (directory / 'candidate.diff').read_bytes()
        self.assertEqual(hashlib.sha256(diff).hexdigest(), manifest['diff_sha256'])
        self.assertIn(b'+two', diff)
        self.assertIn(b'+untracked', diff)
        self.assertEqual(manifest['changed_paths'], ['a.txt', 'new.txt'])
        self.assertEqual(manifest['outside_scope'], ['new.txt'])
        self.assertEqual(git(self.repo, 'show', manifest['candidate_tree'] + ':a.txt'), 'two\n')
        self.assertEqual((manifest['budget_enforcement'], manifest['check']['binding']), ('NOT_ENFORCED', 'NOT_RUN'))
        prompt = (directory / 'REVIEW-PROMPT.md').read_text()
        for expected in (manifest['candidate_tree'], manifest['diff_sha256'], 'verdict.json', 'change a'):
            self.assertIn(expected, prompt)

    def test_clean_filters_are_not_run_to_build_the_candidate(self):
        marker = self.tmp / 'ran'
        git(self.repo, 'config', 'filter.spy.clean', 'touch %s; cat' % marker)
        (self.repo / '.git' / 'info' / 'attributes').write_text('a.txt filter=spy\n')
        manifest, _ = self.bundle()
        self.assertFalse(marker.exists())
        self.assertEqual(git(self.repo, 'cat-file', 'blob', manifest['candidate_tree'] + ':a.txt'), 'two\n')

    def test_check_evidence_says_whether_it_belongs_to_this_candidate(self):
        kw_check.run_check(self.repo, self.mission)
        manifest, directory = self.bundle()
        self.assertEqual((manifest['check']['binding'], manifest['check']['status']), ('MATCHES_CANDIDATE', 'PASS'))
        self.assertTrue((directory / 'check-report.json').is_file())
        (self.repo / 'a.txt').write_text('three\n', encoding='utf-8')
        self.assertEqual(self.bundle()[0]['check']['binding'], 'STALE')

    def test_a_check_whose_files_changed_while_it_ran_is_not_bound(self):
        other = self.tmp / 'second'
        kw_check.start_local_mission(
            self.repo_clean(), 'edit while checking', ['a.txt'],
            ['%s -c "open(\'a.txt\', \'a\').write(\'x\')"' % sys.executable], mission_dir=other,
            approver='owner', confirm_fn=lambda _: None, operations=())
        self.mission = other
        kw_check.run_check(self.repo, other)
        self.assertEqual(self.bundle()[0]['check']['binding'], 'UNKNOWN')

    def repo_clean(self):
        git(self.repo, 'checkout', '-q', '--', 'a.txt')
        return self.repo

    def test_a_rewritten_diff_and_digest_are_still_rejected(self):
        manifest, directory = self.bundle()
        (directory / 'candidate.diff').write_bytes(b'nothing to see\n')
        manifest = json.loads((directory / 'manifest.json').read_text())
        manifest['diff_sha256'] = hashlib.sha256(b'nothing to see\n').hexdigest()
        (directory / 'manifest.json').write_text(json.dumps(manifest))
        self.verdict(manifest, directory)
        self.rejected('BUNDLE_ALTERED')

    def test_a_checkout_on_another_branch_is_not_bundled_or_recorded(self):
        manifest, directory = self.bundle()
        self.verdict(manifest, directory)
        git(self.repo, 'checkout', '-q', '-b', 'elsewhere')
        self.rejected('GRANT_REPOSITORY_MISMATCH')
        code, out, _ = self.kw('--json')
        self.assertEqual((code, json.loads(out)['reasons']), (2, ['GRANT_REPOSITORY_MISMATCH']))

    def test_a_matching_verdict_is_recorded_as_neither_independent_nor_acceptance(self):
        manifest, directory = self.bundle()
        self.verdict(manifest, directory)
        code, out, err = self.kw('--record', '--json')
        self.assertEqual(code, 0, out + err)
        record = json.loads(out)
        self.assertEqual((record['candidate_before'], record['candidate_after']), (manifest['candidate_tree'],) * 2)
        self.assertEqual((record['reviewer_independence'], record['acceptance']), ('UNVERIFIED', 'NOT_ACCEPTANCE'))
        self.assertEqual(json.loads((directory / 'review-record-1.json').read_text()), record)

    def test_wrong_candidate_identities_are_rejected(self):
        manifest, directory = self.bundle()
        self.verdict(manifest, directory, candidate_tree='0' * 40)
        self.rejected('VERDICT_WRONG_CANDIDATE')
        self.verdict(manifest, directory, diff_sha256='0' * 64)
        self.rejected('VERDICT_WRONG_CANDIDATE')

    def test_a_candidate_that_changed_during_review_is_rejected_and_both_identities_kept(self):
        manifest, directory = self.bundle()
        self.verdict(manifest, directory)
        (self.repo / 'a.txt').write_text('changed by someone\n', encoding='utf-8')
        self.rejected('CANDIDATE_CHANGED')
        record = json.loads((directory / 'review-record-1.json').read_text())
        self.assertEqual(record['candidate_before'], manifest['candidate_tree'])
        self.assertNotEqual(record['candidate_after'], manifest['candidate_tree'])
        self.assertEqual(record['status'], 'REJECTED')

    def test_an_altered_bundle_is_rejected(self):
        manifest, directory = self.bundle()
        self.verdict(manifest, directory)
        (directory / 'candidate.diff').write_text('nothing to see\n')
        self.rejected('BUNDLE_ALTERED')

    def test_malformed_verdicts_are_rejected(self):
        manifest, directory = self.bundle()
        finding = {'severity': 'P2', 'path': 'a.txt', 'summary': 'x'}
        for changes in (dict(verdict='APPROVED'), dict(verdict=None), dict(findings='none'),
                        dict(findings=[finding]), dict(verdict='REQUEST_CHANGES'),
                        dict(verdict='ACCEPT_WITH_FINDINGS', findings=[dict(finding, severity='P0')]),
                        dict(verdict='ACCEPT_WITH_FINDINGS', findings=[dict(finding, extra=1)]),
                        dict(contract='other'), dict(extra=True)):
            with self.subTest(changes):
                self.verdict(manifest, directory, **changes)
                self.rejected('VERDICT_MALFORMED')
        for text in ('', 'not json', '[]', '{"verdict": "ACCEPT", "verdict": "ACCEPT"}', 'x' * (2 << 20)):
            with self.subTest(text=text[:20]):
                (directory / 'verdict.json').write_text(text)
                self.rejected('VERDICT_MALFORMED')
        (directory / 'verdict.json').unlink()
        self.rejected('VERDICT_MISSING')


if __name__ == '__main__':
    unittest.main()
