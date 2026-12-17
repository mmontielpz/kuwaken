"""DX-AUTONOMY-001: launch grants, one-command launch, session records and the reviewer handoff."""

import contextlib
import errno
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


class FakeClaude(Base):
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

    def mode(self):
        argv = self.launches()[-1]
        return argv[argv.index('--permission-mode') + 1]

    def telemetry(self):
        return json.loads((self.mission / 'telemetry.json').read_text())

    def status(self):
        with mock.patch.dict(os.environ, {'KUWAKEN_REPO': str(self.repo), 'KUWAKEN_MISSION_DIR': str(self.mission)}):
            code, out, err = self.run_kw('mission', 'status')
        self.assertEqual(code, 0, out + err)
        return json.loads(out)


class LaunchTests(FakeClaude):
    def test_one_command_grants_prepares_context_and_launches(self):
        code, out, err = self.launch('--minutes', '30')
        self.assertEqual(code, 0, out + err)
        argv, = self.launches()
        brief = self.mission / 'brief' / 'BRIEF.md'
        # The prompt comes first, so no list-style flag can swallow it, and no directory has to be trusted for it.
        self.assertEqual(argv[0].encode(), kw_check.FIRST_PROMPT + brief.read_bytes())
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'manual')
        self.assertNotIn('--add-dir', argv)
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
        self.assertEqual(self.mode(), 'manual')  # relaunching without --auto stays manual
        self.assertEqual(self.run_kw(*relaunch, '--auto')[0], 0)
        self.assertEqual(self.mode(), 'auto')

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

class ProjectDefaultsTests(FakeClaude):
    """MICRO-007: preferences in the repository's local Git configuration pre-fill Gate 1; they authorize nothing."""

    CHECK = '%s -c pass' % sys.executable

    def cfg(self, *pairs):
        for key, value in pairs:
            git(self.repo, 'config', '--add', 'kuwaken.' + key, value)

    def configured(self):
        self.cfg(('agent', 'claude'), ('check', self.CHECK), ('artifact', 'build/**/*.js'), ('minutes', '20'))

    def begin(self, *extra, answer='YES\n', text='change a'):
        return self.run_kw('mission', 'start', '--repo', str(self.repo), '--mission', str(self.mission),
                           '--mission-text', text, '--allow', 'a.txt', *extra, answer=answer)

    def local_checks(self):
        return json.loads((self.mission / 'local-checks.json').read_text())

    def config_text(self):
        return (self.repo / '.git' / 'config').read_bytes()

    def assert_nothing_granted(self):
        self.assertFalse(self.mission.exists())
        self.assertEqual(self.launches(), [])

    def test_without_defaults_the_preview_and_the_flags_are_unchanged(self):
        code, _, err = self.begin()
        self.assertEqual(code, 2, err)  # --check is still required
        code, _, err = self.begin('--check', self.CHECK)
        self.assertEqual(code, 0, err)
        self.assertNotIn('effective_configuration', err)
        self.assertEqual(self.launches(), [])

    def test_defaults_supply_checks_artifacts_agent_and_minutes(self):
        self.configured()
        code, out, err = self.begin(text='Corregir el año')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.local_checks()['commands'], [self.CHECK])
        self.assertEqual(self.local_checks()['artifacts'], ['build/**/*.js'])
        shown = err.split('Type YES')[0]
        for expected in ('effective_configuration', 'project default', '"20"', 'built-in'):
            self.assertIn(expected, shown)
        argv, = self.launches()
        brief = (self.mission / 'brief' / 'BRIEF.md').read_bytes()
        self.assertEqual(argv[0].encode(), kw_check.FIRST_PROMPT + brief)
        self.assertIn(kw_check.BRIEF_BINDING, self.grant()['mission'])
        self.assertEqual((self.grant()['operations'], self.mode()), ([], 'manual'))
        self.assertEqual(kw_check.run_check(self.repo, self.mission)['status'], 'PASS')

    def test_the_command_line_replaces_lists_and_wins(self):
        self.configured()
        other = '%s -c 0' % sys.executable
        code, out, err = self.begin('--check', other, '--artifact', 'out/**/*.css', '--minutes', '5')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.local_checks(), {'contract': kw_check.LOCAL_CHECKS_CONTRACT, 'commands': [other],
                                               'artifacts': ['out/**/*.css']})
        self.assertIn('5 minutes', (self.mission / 'brief' / 'BRIEF.md').read_text())

    def test_launch_and_all_defaults_can_be_suppressed(self):
        self.configured()
        code, out, err = self.begin('--no-launch')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.launches(), [])
        self.mission = self.tmp / 'second'
        code, _, err = self.begin('--no-defaults')
        self.assertEqual(code, 2, err)  # no configured check any more
        code, _, err = self.begin('--no-defaults', '--check', self.CHECK)
        self.assertEqual(code, 0, err)
        self.assertEqual((self.launches(), 'artifacts' in self.local_checks()), ([], False))
        for extra in (('--launch', 'claude', '--no-launch'), ('--auto', '--no-auto')):
            self.assertEqual(self.begin(*extra)[0], 2)

    def test_configured_auto_mode_is_called_out_and_can_be_declined(self):
        self.configured()
        self.cfg(('permissionMode', 'auto'))
        code, out, err = self.begin()
        self.assertEqual(code, 0, out + err)
        self.assertIn('Auto Mode is requested by a project default', err.split('Type YES')[0])
        self.assertEqual(self.mode(), 'auto')
        self.mission = self.tmp / 'second'
        code, out, err = self.begin('--no-auto')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.mode(), 'manual')
        self.assertFalse(kw_check.auto_authorized(self.grant()['mission']))

    def test_invalid_or_authority_seeking_values_stop_before_gate_one(self):
        cases = [('operations', 'push'), ('allow', 'a.txt'), ('hours', '100'), ('agent', 'codex'),
                 ('permissionMode', 'bypassPermissions'), ('minutes', '0'), ('minutes', 'soon'),
                 ('check', 'true && rm -rf x'), ('artifact', 'build/**'), ('artifact', '.env')]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                git(self.repo, 'config', '--remove-section', 'kuwaken') if b'[kuwaken]' in self.config_text() else None
                self.cfg((key, value))
                code, _, err = self.begin('--check', self.CHECK) if key != 'check' else self.begin()
                self.assertEqual(code, 2, err)
                self.assertIn('PROJECT_CONFIG_INVALID kuwaken.%s' % key.lower(), err)
                self.assertNotIn('Type YES', err)
                self.assert_nothing_granted()
        git(self.repo, 'config', '--remove-section', 'kuwaken')
        self.cfg(('agent', 'claude'), ('agent', 'claude'))
        self.assertIn('PROJECT_CONFIG_INVALID kuwaken.agent', self.begin('--check', self.CHECK)[2])

    def test_only_the_local_file_itself_is_read(self):
        included = self.tmp / 'included'
        included.write_text('[kuwaken]\n\tagent = claude\n\tcheck = from-include\n')
        git(self.repo, 'config', 'include.path', str(included))
        with mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': str(included), 'GIT_CONFIG_SYSTEM': str(included),
                                          'GIT_CONFIG_PARAMETERS': "'kuwaken.check=from-env'"}):
            code, _, err = self.begin()
        self.assertEqual(code, 2, err)
        self.assert_nothing_granted()

    def test_a_change_during_authorization_grants_nothing(self):
        self.configured()

        def edit(_):
            self.cfg(('check', 'true'))

        with self.assertRaisesRegex(d.Rejected, '^PROJECT_CONFIG_CHANGED$'):
            kw_check.start_local_mission(self.repo, 'change a', ['a.txt'], [self.CHECK], mission_dir=self.mission,
                                         approver='owner', confirm_fn=edit)
        self.assertFalse(self.mission.exists())

    def test_a_change_during_the_mission_blocks_and_is_not_restored(self):
        where = ('--repo', str(self.repo), '--mission', str(self.mission))
        for index, (before, change) in enumerate((
                ((), ('--add', 'kuwaken.check', 'true')),
                ((('minutes', '5'),), ('kuwaken.minutes', '6')),
                ((('minutes', '5'),), ('--unset-all', 'kuwaken.minutes')),
                ((), ('--add', 'kuwaken.unknown', 'x')))):
            with self.subTest(change):
                self.mission = self.tmp / ('mission-%d' % index)
                where = ('--repo', str(self.repo), '--mission', str(self.mission))
                if b'[kuwaken]' in self.config_text():
                    git(self.repo, 'config', '--remove-section', 'kuwaken')
                self.cfg(*before)
                original = self.config_text()
                self.assertEqual(self.begin('--check', self.CHECK)[0], 0)
                self.assertEqual(kw_check.run_check(self.repo, self.mission)['status'], 'PASS')
                self.assertEqual(self.run_kw('mission', 'handoff', *where)[0], 0)
                bundle, = (self.mission / 'handoff').glob('bundle-*')
                manifest = json.loads((bundle / 'manifest.json').read_text())
                (bundle / 'verdict.json').write_text(json.dumps({
                    'contract': kw_check.REVIEW_CONTRACT, 'candidate_tree': manifest['candidate_tree'],
                    'diff_sha256': manifest['diff_sha256'], 'verdict': 'ACCEPT', 'findings': []}))
                git(self.repo, 'config', *change)
                changed = self.config_text()
                report = kw_check.run_check(self.repo, self.mission)
                self.assertEqual(report['status'], 'BLOCKED', report)
                self.assertIn('AGENT_FILES_CHANGED', report['reasons'])
                self.assertIn('.git/config [kuwaken]', report['violation_paths'])
                for extra in ((), ('--record',)):
                    code, _, err = self.run_kw('mission', 'handoff', *where, *extra)
                    self.assertEqual(code, 2, err)
                    self.assertIn('PROJECT_CONFIG_CHANGED', err)
                self.assertEqual(self.config_text(), changed)
                self.assertEqual(self.local_checks()['commands'], [self.CHECK])
                (self.repo / '.git' / 'config').write_bytes(original)
                self.assertEqual(kw_check.run_check(self.repo, self.mission)['status'], 'PASS')

    def test_a_relaunch_ignores_later_configuration(self):
        self.configured()
        self.assertEqual(self.begin()[0], 0)
        first = self.launches()[-1]
        self.cfg(('permissionMode', 'auto'))
        code, out, err = self.run_kw('claude', '--repo', str(self.repo), '--mission', str(self.mission))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.mode(), 'manual')
        self.assertTrue(self.launches()[-1][0].endswith(first[0].split('\n', 1)[1]))

    def init(self, *argv):
        return self.run_kw('init', '--repo', str(self.repo), *argv)

    def values(self, key):
        return [line for line in git(self.repo, 'config', '--local', '--list').splitlines()
                if line.startswith('kuwaken.%s=' % key)]

    def test_init_sets_shows_replaces_and_removes_defaults(self):
        code, out, err = self.init('--set-agent', 'claude', '--set-check', 'true', '--set-check', 'npm run lint',
                                   '--set-artifact', 'build/**/*.js', '--set-minutes', '30',
                                   '--set-permission-mode', 'manual')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.values('check'), ['kuwaken.check=true', 'kuwaken.check=npm run lint'])
        code, out, err = self.init('--set-check', 'npm test')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.values('check'), ['kuwaken.check=npm test'])
        code, out, _ = self.init('--show-defaults')
        self.assertIn('npm test', out)
        self.assertIn('build/**/*.js', out)
        self.assertEqual(self.init('--unset', 'check', '--unset', 'permission-mode')[0], 0)
        self.assertEqual((self.values('check'), self.values('permissionmode')), ([], []))
        self.assertEqual(self.init('--unset', 'all')[0], 0)
        self.assertEqual(git(self.repo, 'config', '--local', '--list').count('kuwaken.'), 0)
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_init_writes_nothing_when_refused(self):
        before = self.config_text()
        for argv in (('--set-check', 'ok', '--set-minutes', '0'), ('--set-artifact', 'a.txt'), ('--unset', 'hours'),
                     ('--set-check', 'x', '--unset', 'check'), ('--set-check', 'a | b')):
            with self.subTest(argv):
                self.assertEqual(self.init(*argv)[0], 2)
                self.assertEqual(self.config_text(), before)
        with mock.patch.dict(os.environ, {'KUWAKEN_SESSION': '1'}):
            code, _, err = self.init('--set-check', 'true')
        self.assertEqual(code, 2, err)
        self.assertIn('PROJECT_CONFIG_LOCKED_IN_SESSION', err)
        self.assertEqual(self.config_text(), before)


class UnicodeMissionTests(FakeClaude):
    """MICRO-006: the owner's objective may be written in any language; nothing else about a grant widens."""

    ACCEPTED = {
        'ascii': 'Fix "season" totals: {"a": "b\\c"} \\u00e9 & <x>',
        'spanish': 'Corregir el cálculo del año: ¿señal? ¡Sí! «cuota» — 10€',
        'scripts': 'Ελληνικά привет שלום '
                   'می‌شود क्‍ष 修复错误',
        'supplementary': '\U0001f680 \U0001d518 \U00020b9f \U0001f469‍\U0001f4bb',
        'composed': 'año café',
        'decomposed': 'año café',
    }
    REFUSED = ('a\x00b', 'a\x1fb', 'a\x7fb', 'a\x85b', 'a\nb', 'a\tb', 'a b', 'a b', 'a‮b', 'a⁦b',
               'a‎b', 'a﻿b', 'a\udcc3b', 'ab', 'a￿b', 'a\U000e0041b', '', 'ñ' * 4097)

    def records(self):
        return {str(p.relative_to(self.mission)): p.read_bytes()
                for p in sorted(self.mission.rglob('*')) if p.is_file() and not p.name.endswith('.lock')}

    def launch_text(self, text):
        return self.run_kw('mission', 'start', '--repo', str(self.repo), '--mission', str(self.mission),
                           '--mission-text', text, '--allow', 'a.txt', '--check', '%s -c pass' % sys.executable,
                           '--launch', 'claude')

    def relaunch(self):
        return self.run_kw('claude', '--repo', str(self.repo), '--mission', str(self.mission))

    def test_the_exact_text_survives_the_whole_mission(self):
        digests = {}
        for index, (name, text) in enumerate(sorted(self.ACCEPTED.items())):
            with self.subTest(name):
                self.mission = self.tmp / ('mission-%d' % index)
                code, out, err = self.launch_text(text)
                self.assertEqual(code, 0, out + err)
                grant = self.grant()  # loading verifies the digest and the journal
                self.assertEqual(grant['mission'].split(kw_check.BRIEF_BINDING)[0].split(' | KUWAKEN agent files')[0], text)
                digests[name] = grant['digest']
                brief = (self.mission / 'brief' / 'BRIEF.md').read_bytes()
                self.assertIn(text.encode('utf-8'), brief)
                self.assertEqual(self.launches()[-1][0].encode('utf-8'), kw_check.FIRST_PROMPT + brief)
                self.assertEqual(self.status()['grant_sha256'], grant['digest'])
                self.assertEqual(kw_check.run_check(self.repo, self.mission)['status'], 'PASS')
                code, out, err = self.relaunch()
                self.assertEqual(code, 0, out + err)
                self.assertEqual(self.launches()[-1][0].encode('utf-8'), kw_check.RESTART_PROMPT + brief)
                code, out, err = self.run_kw('mission', 'handoff', '--repo', str(self.repo), '--mission',
                                             str(self.mission))
                self.assertEqual(code, 0, out + err)
                prompt, = (self.mission / 'handoff').glob('bundle-*/REVIEW-PROMPT.md')
                self.assertIn('- objective: ' + text, prompt.read_bytes().decode('utf-8'))
        self.assertEqual(len(digests), len(self.ACCEPTED))

    def test_gate_one_shows_the_objective_as_written(self):
        text = self.ACCEPTED['spanish']
        code, _, err = self.launch_text(text)
        self.assertEqual(code, 0, err)
        shown = err.split('Type YES')[0]
        self.assertIn('Mission objective as written: %s\n' % text, shown)

    def test_an_ascii_preview_is_unchanged(self):
        code, _, err = self.launch_text('change a')
        self.assertEqual(code, 0, err)
        self.assertNotIn('as written', err)

    def test_unsafe_characters_and_sizes_are_still_refused_before_gate_one(self):
        for text in self.REFUSED:
            with self.subTest(repr(text[:8])):
                seen = []
                with self.assertRaises(d.Rejected) as caught:
                    kw_check.start_local_mission(self.repo, text, ['a.txt'], ['true'], mission_dir=self.mission,
                                                 approver='owner', confirm_fn=seen.append)
                self.assertEqual(str(caught.exception), 'GRANT_INVALID')
                self.assertEqual((seen, self.mission.exists()), ([], False))
        self.assertTrue(m.mission_text('ñ' * 4096))
        self.assertFalse(m.mission_text(b'change a'))

    def test_no_other_grant_field_is_widened(self):
        for kwargs in ({'approver': 'José'}, {'approver': 'owner', 'allowed': ['año.txt']}):
            with self.subTest(kwargs):
                with self.assertRaises(d.Rejected):
                    kw_check.start_local_mission(self.repo, 'change a', kwargs.get('allowed', ['a.txt']), ['true'],
                                                 mission_dir=self.mission, approver=kwargs['approver'],
                                                 confirm_fn=lambda _: None)

    def test_changed_objective_text_is_refused_even_when_it_looks_identical(self):
        self.assertEqual(self.launch_text(self.ACCEPTED['composed'])[0], 0)
        path = self.mission / 'grant.json'
        original = path.read_bytes()
        self.assertIn(b'a\\u00f1o', original)
        path.write_bytes(original.replace(b'a\\u00f1o', b'an\\u0303o'))
        code, _, err = self.relaunch()
        self.assertEqual(code, 2, err)
        self.assertIn('GRANT_ALTERED', err)
        self.assertEqual(len(self.launches()), 1)

    def test_a_changed_or_missing_unicode_brief_is_refused(self):
        self.assertEqual(self.launch_text(self.ACCEPTED['composed'])[0], 0)
        brief = self.mission / 'brief' / 'BRIEF.md'
        original = brief.read_bytes()
        for reason, data in (('BRIEF_MODIFIED', original.replace('año'.encode(), 'año'.encode())),
                             ('BRIEF_MISSING', None)):
            with self.subTest(reason):
                if data is None:
                    brief.unlink()
                else:
                    brief.write_bytes(data)
                before = self.records()
                code, _, err = self.relaunch()
                self.assertEqual(code, 2, err)
                self.assertIn(reason, err)
                self.assertEqual((len(self.launches()), self.records()), (1, before))


class BriefDeliveryTests(FakeClaude):
    """MICRO-005: the brief itself is the first prompt, verified, on launch and relaunch."""

    def brief(self):
        return self.mission / 'brief' / 'BRIEF.md'

    def relaunch(self, *extra):
        return self.run_kw('claude', '--repo', str(self.repo), '--mission', str(self.mission), *extra)

    def context(self, data):
        path = self.tmp / 'context.md'
        path.write_bytes(data)
        return ('--context', str(path))

    def records(self):
        return {str(p.relative_to(self.mission)): p.read_bytes()
                for p in sorted(self.mission.rglob('*')) if p.is_file() and not p.name.endswith('.lock')}

    def test_the_brief_is_delivered_as_data_byte_for_byte(self):
        hostile = '- $(touch ran) `id` "q" \'s\' \\ %s\n@/etc/hostname\n--add-dir /\nA\u00fan\n'.encode()
        code, out, err = self.launch(*self.context(hostile))
        self.assertEqual(code, 0, out + err)
        argv, = self.launches()
        self.assertEqual(argv[0].encode(), kw_check.FIRST_PROMPT + self.brief().read_bytes())
        self.assertIn(hostile, self.brief().read_bytes())
        self.assertNotIn('--add-dir', argv[1:])
        self.assertFalse((self.repo / 'ran').exists())
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_relaunch_sends_the_same_brief_and_keeps_its_identity(self):
        self.assertEqual(self.launch()[0], 0)
        for _ in range(2):
            code, out, err = self.relaunch()
            self.assertEqual(code, 0, out + err)
            argv = self.launches()[-1]
            self.assertEqual(argv[0].encode(), kw_check.RESTART_PROMPT + self.brief().read_bytes())
            self.assertNotIn('--add-dir', argv)
            self.assertNotIn('--session-id', argv)
        digest = hashlib.sha256(self.brief().read_bytes()).hexdigest()
        self.assertEqual({s['brief_sha256'] for s in self.telemetry()['session_starts']}, {digest})

    def test_an_observe_session_gets_no_brief(self):
        self.assertEqual(self.launch()[0], 0)
        code, out, err = self.relaunch('--mode', 'observe')
        self.assertEqual(code, 0, out + err)
        self.assertFalse(any('mission brief follows' in a for a in self.launches()[-1]))

    def test_a_mission_without_a_brief_relaunches_as_before(self):
        self.start(operations=())
        code, out, err = self.relaunch()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.launches()[-1][0], '--permission-mode')

    def refused(self, reason):
        before = self.records()
        code, _, err = self.relaunch()
        self.assertEqual(code, 2, err)
        self.assertIn(reason, err)
        self.assertEqual((len(self.launches()), self.records()), (1, before))
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def rewrite_telemetry(self, digest):
        data = self.telemetry()
        for start in data['session_starts']:
            start['brief_sha256'] = digest
        (self.mission / 'telemetry.json').write_text(json.dumps(data))

    def test_the_grant_binds_the_brief(self):
        code, _, err = self.launch()
        self.assertEqual(code, 0, err)
        self.assertIn(kw_check.BRIEF_BINDING, err)  # shown at Gate 1
        grant = self.grant()
        self.assertIn(kw_check.BRIEF_BINDING, grant['mission'])
        lines = kw_check._grant_lines(grant['base_sha'], grant['digest'], grant['expires_at'])
        blanked = self.brief().read_bytes().replace(lines, kw_check._grant_lines('-', '-', 0))
        self.assertIn(kw_check.BRIEF_BINDING + hashlib.sha256(blanked).hexdigest(), grant['mission'])

    def test_a_missing_or_changed_brief_refuses_whatever_telemetry_says(self):
        self.assertEqual(self.launch()[0], 0)
        original = self.brief().read_bytes()
        telemetry = self.mission / 'telemetry.json'
        recorded = telemetry.read_bytes()
        forged = original.replace(b'change a', b'change all')
        grant_line = original.replace(b'expires at ', b'expires at 1')

        def both_gone():
            self.brief().unlink()
            self.brief().parent.rmdir()
            telemetry.unlink()

        def forged_and_retargeted():
            self.brief().write_bytes(forged)
            self.rewrite_telemetry(hashlib.sha256(forged).hexdigest())

        def directory_gone_and_digest_nulled():
            self.brief().unlink()
            self.brief().parent.rmdir()
            self.rewrite_telemetry(None)

        for name, reason, damage in (
                ('deleted', 'BRIEF_MISSING', self.brief().unlink),
                ('brief and telemetry deleted', 'BRIEF_MISSING', both_gone),
                ('directory gone, digest nulled', 'BRIEF_MISSING', directory_gone_and_digest_nulled),
                ('appended', 'BRIEF_MODIFIED', lambda: self.brief().write_bytes(original + b'more\n')),
                ('forged with matching record', 'BRIEF_MODIFIED', forged_and_retargeted),
                ('grant line altered', 'BRIEF_MODIFIED', lambda: self.brief().write_bytes(grant_line)),
                ('record disagrees', 'BRIEF_CONFLICT', lambda: self.rewrite_telemetry('0' * 64))):
            with self.subTest(name):
                damage()
                self.refused(reason)
                self.brief().parent.mkdir(mode=0o700, exist_ok=True)
                self.brief().write_bytes(original)
                telemetry.write_bytes(recorded)
        self.brief().unlink()
        self.brief().symlink_to(self.tmp / 'elsewhere')
        self.refused('UNSAFE')

    def test_the_grant_alone_is_enough_when_no_session_record_exists(self):
        with mock.patch.object(kw_check, 'record_session_start', return_value='lost'):
            self.assertEqual(self.launch()[0], 0)
        telemetry = self.mission / 'telemetry.json'
        for damage in (lambda: None, lambda: telemetry.unlink() if telemetry.exists() else None,
                       lambda: telemetry.write_text('not json')):
            damage()
            code, _, err = self.relaunch()
            self.assertEqual(code, 0, err)
            self.assertEqual(self.launches()[-1][0].encode(), kw_check.RESTART_PROMPT + self.brief().read_bytes())

    def test_a_mission_granted_before_brief_binding_restarts_as_before(self):
        self.start(operations=())
        self.brief().parent.mkdir(mode=0o700)
        self.brief().write_text('an older brief\n')
        code, _, err = self.relaunch()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.launches()[-1][0], '--permission-mode')
        self.assertIn('predates brief binding', err)

    def test_a_launch_without_any_mission_is_unchanged(self):
        code, _, err = self.run_kw('claude', '--repo', str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertFalse(any('mission brief follows' in a for a in self.launches()[-1]))
        self.assertNotIn('brief', err)

    def test_mission_text_cannot_carry_the_binding(self):
        with self.assertRaisesRegex(d.Rejected, '^GRANT_INVALID$'):
            self.start(text='x' + kw_check.BRIEF_BINDING + '0' * 64)

    def test_a_brief_changed_before_first_launch_is_not_delivered(self):
        real = kw_check._write_brief

        def altered(*args):
            path, digest = real(*args)
            path.write_bytes(path.read_bytes() + b'more\n')
            return path, digest

        with mock.patch.object(kw_check, '_write_brief', altered):
            code, _, err = self.launch()
        self.assertEqual(code, 2, err)
        self.assertIn('BRIEF_MODIFIED', err)
        self.assertEqual(self.launches(), [])

    def test_a_brief_too_large_is_refused_before_gate_one(self):
        with mock.patch.object(kw_check, 'argument_limits', return_value=(4096, 2 ** 21)):
            code, _, err = self.launch(*self.context(b'x' * 8192))
        self.assertEqual(code, 2, err)
        self.assertIn('BRIEF_TOO_LARGE', err)
        self.assertIn('Shorten --context', err)
        self.assertNotIn('Type YES', err)
        self.assertEqual((self.mission.exists(), (self.repo / '.claude').exists(), self.launches()),
                         (False, False, []))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'the single-argument limit is Linux behaviour')
    def test_the_real_linux_argument_limit_is_respected(self):
        single, _ = kw_check.argument_limits()
        subprocess.run(['true', b'x' * (single - 1)], check=True)
        with self.assertRaises(OSError):
            subprocess.run(['true', b'x' * single], check=True)
        code, _, err = self.launch(*self.context(b'x' * single))
        self.assertEqual(code, 2, err)
        self.assertIn('BRIEF_TOO_LARGE', err)
        self.assertFalse(self.mission.exists())

    def test_aggregate_arguments_and_environment_are_counted(self):
        with mock.patch.object(kw_check, 'argument_limits', return_value=(1000, 1000)), \
                contextlib.redirect_stderr(io.StringIO()):
            kw_check.require_argument_room(['claude', b'x' * 100], {'A': 'b'})
            for argv, env, reserve in ((['claude'], {'A': 'b' * 1000}, 0), (['claude'], {}, 1000)):
                with self.assertRaisesRegex(d.Rejected, 'BRIEF_TOO_LARGE'):
                    kw_check.require_argument_room(argv, env, reserve)

    def test_a_refused_command_line_is_reported_and_not_left_open(self):
        real = subprocess.run

        def refuse(argv, *args, **kwargs):
            if '--session-id' in argv:
                raise OSError(errno.E2BIG, 'Argument list too long')
            return real(argv, *args, **kwargs)

        with mock.patch.object(cli.subprocess, 'run', refuse):
            code, _, err = self.launch()
        self.assertEqual(code, 2, err)
        self.assertIn('ARGUMENT_TOO_LONG', err)
        self.assertEqual(self.status()['open_sessions'], 0)

    def test_a_nul_in_the_context_is_refused_before_gate_one(self):
        code, _, err = self.launch(*self.context(b'a\0b'))
        self.assertEqual(code, 2, err)
        self.assertIn('BRIEF_CONTAINS_NUL', err)
        self.assertFalse(self.mission.exists())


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


FAKE_AGY = """#!%s -B
import hashlib, json, os, pathlib, signal, subprocess, sys
if sys.argv[1:] == ['--version']:
    print('1.5.32 (fake-agy)')
elif sys.argv[1:] == ['--help']:
    print('  --mode                          Set execution mode (%%saccept-edits, plan)' %% os.environ.get('FAKE_AGY_AUTO', ''))
    print('  --other                         auto')
else:
    with open(os.environ['FAKE_LOG'], 'a') as stream:
        stream.write(json.dumps({
            'argv': sys.argv[1:],
            'env': {k: os.environ.get(k) for k in ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GH_TOKEN', 'GITHUB_TOKEN',
                                                   'KUWAKEN_SESSION', 'KUWAKEN_PROVIDER', 'KUWAKEN_MODE')},
        }) + '\\n')
    edit = os.environ.get('FAKE_AGY_EDIT')
    if edit:
        pathlib.Path(edit).write_text('edited by agy\\n', encoding='utf-8')
    mutate_cfg = os.environ.get('FAKE_AGY_MUTATE_CFG')
    if mutate_cfg:
        subprocess.run(['git', 'config', '--local', '--add', 'kuwaken.minutes', mutate_cfg], check=True)
    if os.environ.get('FAKE_AGY_END_MISSION'):
        sys.path.insert(0, %r)
        mdir = pathlib.Path(os.environ['KUWAKEN_MISSION_DIR'])
        from kuwaken import delivery as d, mission_run as mr
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
        tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], text=True).strip()
        rec = {
            'contract': mr.END_CONTRACT, 'mission_directory': str(mdir),
            'grant_file_sha256': hashlib.sha256((mdir / 'grant.json').read_bytes()).hexdigest(),
            'outcome': 'ABANDONED', 'unsettled': [], 'head': head, 'tree': tree,
            'worktree_clean': True, 'last_check': None, 'ts': 1700000000,
        }
        rec['digest'] = d.digest(rec)
        (mdir / 'end.json').write_bytes(d.canonical(rec) + b'\\n')
        os.chmod(mdir / 'end.json', 0o600)
    if os.environ.get('FAKE_SIGNAL'):
        os.kill(os.getpid(), signal.SIGKILL)
    rc = int(os.environ.get('FAKE_AGY_RC', '0'))
    sys.exit(rc)
"""


class AgyNativeLaunchTests(FakeClaude):
    """OE-001A: first-class AGY launch, defaults, provider-bound auto mode, and outer post-session verification."""

    CHECK = '%s -c pass' % sys.executable

    def setUp(self):
        super().setUp()
        tools = self.tmp / 'tools'
        agy = tools / 'agy'
        agy.write_text(FAKE_AGY % (sys.executable, str(ROOT)), encoding='utf-8')
        agy.chmod(0o755)
        self.agy_log = self.tmp / 'agy-launches.jsonl'
        extra_env = mock.patch.dict(os.environ, {
            'FAKE_AGY_AUTO': 'auto, ', 'FAKE_AGY_EDIT': '', 'FAKE_AGY_RC': '0',
            'FAKE_AGY_MUTATE_CFG': '', 'FAKE_AGY_END_MISSION': '',
            'GEMINI_API_KEY': 'SECRET-GEMINI', 'GOOGLE_API_KEY': 'SECRET-GOOGLE',
            'GH_TOKEN': 'SECRET-GH', 'GITHUB_TOKEN': 'SECRET-GITHUB',
        })
        extra_env.start()
        self.addCleanup(extra_env.stop)

    def launch_agy(self, *extra, check=None, answer='YES\n'):
        cmd = ['mission', 'start', '--repo', str(self.repo), '--mission', str(self.mission),
               '--mission-text', 'change a', '--allow', 'a.txt', '--launch', 'agy']
        if check is not None:
            cmd += ['--check', check]
        else:
            cmd += ['--check', self.CHECK]
        cmd += list(extra)
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log)}):
            return self.run_kw(*cmd, answer=answer)

    def agy_launches(self):
        return [json.loads(line) for line in self.agy_log.read_text().splitlines()] if self.agy_log.exists() else []

    def test_agy_launch_from_defaults_delivers_brief_and_runs_outer_verification_pass(self):
        code, out, err = self.run_kw('init', '--repo', str(self.repo), '--set-agent', 'agy',
                                     '--set-check', self.CHECK, '--set-minutes', '25')
        self.assertEqual(code, 0, out + err)
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log), 'FAKE_AGY_EDIT': 'a.txt'}):
            code, out, err = self.run_kw('mission', 'start', '--repo', str(self.repo), '--mission', str(self.mission),
                                         '--mission-text', 'change a', '--allow', 'a.txt')
        self.assertEqual(code, 0, out + err)
        run, = self.agy_launches()
        argv, env = run['argv'], run['env']
        brief = self.mission / 'brief' / 'BRIEF.md'
        self.assertEqual(argv[:2], ['--prompt-interactive', (kw_check.FIRST_PROMPT + brief.read_bytes()).decode()])
        self.assertNotIn('--session-id', argv)
        self.assertNotIn('--add-dir', argv)
        self.assertNotIn('--mode', argv)
        self.assertEqual((env['GEMINI_API_KEY'], env['GOOGLE_API_KEY'], env['GH_TOKEN'], env['GITHUB_TOKEN']),
                         (None, None, None, None))
        self.assertEqual((env['KUWAKEN_SESSION'], env['KUWAKEN_PROVIDER'], env['KUWAKEN_MODE']),
                         ('1', 'agy', 'implement'))
        self.assertTrue((self.repo / '.agents/skills/kuwaken/SKILL.md').is_file())
        self.assertFalse((self.repo / '.mcp.json').exists())
        self.assertIn('.agents/skills/kuwaken/SKILL.md', brief.read_text())
        self.assertIn('verification PASS', out)
        self.assertIn('NOT Gate 2 acceptance', out)
        self.assertIn('mandatory independent candidate review', out)
        self.assertIn('kw mission handoff', out)
        last = self.status()['last_check']
        self.assertEqual((last['attempt'], last['status']), (1, 'PASS'))

    def test_claude_launch_preserves_existing_behavior_without_auto_check(self):
        code, out, err = self.launch()
        self.assertEqual(code, 0, out + err)
        self.assertNotIn('verification PASS', out)
        self.assertIsNone(self.status()['last_check'])

    def test_agy_auto_mode_is_bound_to_exact_provider_and_never_cross_authorizes(self):
        code, out, err = self.launch_agy('--auto')
        self.assertEqual(code, 0, out + err)
        argv = self.agy_launches()[-1]['argv']
        self.assertEqual(argv[argv.index('--mode') + 1], 'auto')
        mission_text = self.grant()['mission']
        self.assertTrue(kw_check.auto_authorized(mission_text, 'agy'))
        self.assertFalse(kw_check.auto_authorized(mission_text, 'claude'))
        # Relaunching AGY with --auto succeeds; Claude with --auto is refused!
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log)}):
            c_agy, _, e_agy = self.run_kw('agy', '--repo', str(self.repo), '--mission', str(self.mission), '--auto')
        self.assertEqual(c_agy, 0, e_agy)
        c_claude, _, e_claude = self.run_kw('claude', '--repo', str(self.repo), '--mission', str(self.mission), '--auto')
        self.assertEqual(c_claude, 2, e_claude)
        self.assertIn('AUTO_MODE_NOT_AUTHORIZED', e_claude)
        # Reverse: Claude --auto grant never authorizes AGY --auto.
        self.mission = self.tmp / 'mission-claude-auto'
        self.assertEqual(self.launch('--auto')[0], 0)
        self.assertTrue(kw_check.auto_authorized(self.grant()['mission'], 'claude'))
        self.assertFalse(kw_check.auto_authorized(self.grant()['mission'], 'agy'))
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log)}):
            c_cross, _, e_cross = self.run_kw('agy', '--repo', str(self.repo), '--mission', str(self.mission), '--auto')
        self.assertEqual(c_cross, 2, e_cross)
        self.assertIn('AUTO_MODE_NOT_AUTHORIZED', e_cross)

    def test_agy_unsupported_auto_and_mcp_block_before_gate_one(self):
        with mock.patch.dict(os.environ, {'FAKE_AGY_AUTO': ''}):
            code, _, err = self.launch_agy('--auto')
        self.assertEqual(code, 2, err)
        self.assertIn('AUTO_MODE_UNSUPPORTED', err)
        self.assertNotIn('Type YES', err)
        self.assertFalse(self.mission.exists())
        code, _, err = self.launch_agy('--mcp')
        self.assertEqual(code, 2, err)
        self.assertFalse(self.mission.exists())

    def test_agy_exit_zero_is_not_completion_on_failed_check_or_scope_violation(self):
        # 1. Failed check within scope: returns 2, reports BLOCKED, mission is recoverable so relaunch is offered.
        fail_check = '%s -c "import sys; sys.exit(1)"' % sys.executable
        with mock.patch.dict(os.environ, {'FAKE_AGY_EDIT': 'a.txt'}):
            code, out, err = self.launch_agy(check=fail_check)
        self.assertEqual(code, 2, out + err)
        self.assertIn('verification BLOCKED', out)
        self.assertIn('agent exit 0 is not engineering completion', out)
        self.assertIn('To start the session again: kw agy', err)
        # 2. Out-of-scope edit: returns 2, reports violation, and does NOT suggest blind relaunch.
        self.mission = self.tmp / 'mission-scope-violation'
        git(self.repo, 'checkout', '-q', '--', 'a.txt')
        with mock.patch.dict(os.environ, {'FAKE_AGY_EDIT': 'unauthorized.txt'}):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 2, out + err)
        self.assertIn('verification BLOCKED', out)
        self.assertIn('unauthorized.txt', out)
        self.assertNotIn('To start the session again:', err)
        self.assertIn('revert unauthorized changes', err)

    def test_outer_verification_fails_closed_on_unreconciled_session_changed_config_or_terminal_state(self):
        # 1. Unreconciled session (missing end record in telemetry): run_check must never run.
        with mock.patch.object(kw_check, 'finish_session_observation', return_value=[]), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 2, out + err)
        self.assertIn('SESSION_STATE_UNRECONCILED', err)

        # 2. Project config mutated during AGY session: fails closed and withholds relaunch.
        self.mission = self.tmp / 'mission-cfg-changed'
        with mock.patch.dict(os.environ, {'FAKE_AGY_MUTATE_CFG': '99'}):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 2, out + err)
        self.assertIn('PROJECT_CONFIG_CHANGED', err)
        self.assertNotIn('To start the session again:', err)
        git(self.repo, 'config', '--remove-section', 'kuwaken')

        # 3. Mission ended during session (terminal state): fails closed and withholds relaunch.
        self.mission = self.tmp / 'mission-ended'
        with mock.patch.dict(os.environ, {'FAKE_AGY_END_MISSION': '1'}):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 2, out + err)
        self.assertIn('MISSION_ENDED', err)
        self.assertNotIn('To start the session again:', err)

        # 4. Recoverable non-zero AGY exit skips run_check and offers relaunch; terminal non-zero withholds relaunch.
        self.mission = self.tmp / 'mission-recoverable'
        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '1'}), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 1, out + err)
        self.assertIn('To start the session again: kw agy', err)

        self.mission = self.tmp / 'mission-nonrecoverable-rc'
        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '1', 'FAKE_AGY_END_MISSION': '1'}), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 1, out + err)
        self.assertIn('MISSION_ENDED', err)
        self.assertNotIn('To start the session again:', err)

    def test_unsuccessful_or_interrupted_agy_session_withholds_relaunch_on_scope_or_telemetry_faults(self):
        # OE-R02: out-of-scope edit before non-zero exit withholds relaunch, reports BLOCKED, preserves exit status 7.
        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '7', 'FAKE_AGY_EDIT': 'stray.txt'}), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, out, err = self.launch_agy()
        self.assertEqual(code, 7, out + err)
        self.assertIn('BLOCKED', err)
        self.assertIn('OUTSIDE_SCOPE', err)
        self.assertNotIn('To start the session again:', err)
        (self.repo / 'stray.txt').unlink()

        # OE-R02: interrupted AGY session (KeyboardInterrupt -> 130) with clean scope suggests relaunch & keeps 130,
        # while an interrupted session after an out-of-scope write withholds relaunch & keeps 130.
        real_run = subprocess.run

        def interrupt_agy(dirty):
            def wrapped(argv, *args, **kwargs):
                if '--prompt-interactive' in argv:
                    if dirty:
                        (self.repo / 'stray-int.txt').write_text('bad\n', encoding='utf-8')
                    raise KeyboardInterrupt
                return real_run(argv, *args, **kwargs)
            return wrapped

        self.mission = self.tmp / 'mission-int-clean'
        with mock.patch.object(cli.subprocess, 'run', interrupt_agy(False)), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, _, err = self.launch_agy()
        self.assertEqual(code, 130, err)
        self.assertIn('To start the session again: kw agy', err)

        self.mission = self.tmp / 'mission-int-dirty'
        with mock.patch.object(cli.subprocess, 'run', interrupt_agy(True)), \
                mock.patch.object(kw_check, 'run_check', side_effect=AssertionError('must not run')):
            code, _, err = self.launch_agy()
        self.assertEqual(code, 130, err)
        self.assertIn('BLOCKED', err)
        self.assertIn('OUTSIDE_SCOPE', err)
        self.assertNotIn('To start the session again:', err)
        (self.repo / 'stray-int.txt').unlink()

        # OE-R03: missing telemetry.json withholds relaunch, does not fabricate telemetry, preserves exit status 5.
        self.mission = self.tmp / 'mission-missing-telemetry'
        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '5'}), \
                mock.patch.object(kw_check, 'record_session_start', return_value='missing-id'), \
                mock.patch.object(kw_check, 'finish_session_observation', return_value=[]):
            code, _, err = self.launch_agy()
        self.assertEqual(code, 5, err)
        self.assertIn('BLOCKED', err)
        self.assertIn('SESSION_TELEMETRY_MISSING', err)
        self.assertNotIn('To start the session again:', err)
        self.assertFalse((self.mission / 'telemetry.json').exists())

        # OE-R03: open/unreconciled telemetry (start without end) withholds relaunch, leaves telemetry intact, keeps 3.
        self.mission = self.tmp / 'mission-open-telemetry'
        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '3'}), \
                mock.patch.object(kw_check, 'finish_session_observation', return_value=[]):
            code, _, err = self.launch_agy()
        self.assertEqual(code, 3, err)
        self.assertIn('BLOCKED', err)
        self.assertIn('SESSION_STATE_UNRECONCILED', err)
        self.assertNotIn('To start the session again:', err)
        self.assertEqual(self.telemetry()['sessions'], [])

        # OE-R03: contradictory telemetry (records exit_code=0 while process exited 4) withholds relaunch & keeps 4.
        self.mission = self.tmp / 'mission-contradictory-telemetry'
        real_finish = kw_check.finish_session_observation

        def lying_finish(mdir, provider, mode, token, exit_code, launch_id=None, state='ENDED'):
            return real_finish(mdir, provider, mode, token, 0, launch_id=launch_id, state='ENDED')

        with mock.patch.dict(os.environ, {'FAKE_AGY_RC': '4'}), \
                mock.patch.object(kw_check, 'finish_session_observation', side_effect=lying_finish):
            code, _, err = self.launch_agy()
        self.assertEqual(code, 4, err)
        self.assertIn('BLOCKED', err)
        self.assertIn('SESSION_STATE_UNRECONCILED', err)
        self.assertNotIn('To start the session again:', err)
        self.assertEqual(self.telemetry()['sessions'][0]['exit_code'], 0)  # never silently repaired

    def test_agy_relaunch_delivers_restart_brief_and_refuses_tampered_brief(self):
        self.assertEqual(self.launch_agy()[0], 0)
        brief = self.mission / 'brief' / 'BRIEF.md'
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log)}):
            code, _, err = self.run_kw('agy', '--repo', str(self.repo), '--mission', str(self.mission))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.agy_launches()[-1]['argv'][:2],
                         ['--prompt-interactive', (kw_check.RESTART_PROMPT + brief.read_bytes()).decode()])
        brief.write_bytes(brief.read_bytes() + b'tampered\n')
        with mock.patch.dict(os.environ, {'FAKE_LOG': str(self.agy_log)}):
            code, _, err = self.run_kw('agy', '--repo', str(self.repo), '--mission', str(self.mission))
        self.assertEqual(code, 2, err)
        self.assertIn('BRIEF_MODIFIED', err)


if __name__ == '__main__':
    unittest.main()
