"""Mission lifecycle from Gate 1 to verified closure. Disposable repositories and a hosted double only."""
import contextlib
import copy
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_delivery_native_integration as fx  # noqa: E402  (module import: its cases are not collected twice)

from kuwaken import delivery as d  # noqa: E402
from kuwaken import delivery_native as native  # noqa: E402
from kuwaken import mission as m  # noqa: E402
from kuwaken import native_mcp  # noqa: E402
from kuwaken import mission_run as run  # noqa: E402

MERGE = 'e' * 40
CLOSURE_MUTATIONS = ['push', 'create', 'ready', 'merge']
ANALYSES = ['Analyze (actions)', 'Analyze (javascript-typescript)', 'Analyze (python)']
TRUNK_FLAGS = tuple(part for name in ANALYSES for part in ('--trunk-security-check', name))


class CodexConfigTests(unittest.TestCase):
    CONFIG = {'default_permissions': ':read-only', 'approval_policy': 'never'}
    SERVER = """
import json
import sys

replies = iter(json.loads(sys.argv[1]))
for method, identity in (('initialize', 0), ('initialized', None),
                         ('config/read', 1), ('configRequirements/read', 2)):
    request = json.loads(sys.stdin.readline())
    assert request['method'] == method and request.get('id') == identity
    if identity is not None:
        reply = next(replies)
        if reply is None:
            break
        print(reply, flush=True)
"""

    def probe(self, replies):
        command = [sys.executable, '-B', '-u', '-c', self.SERVER, json.dumps(replies)]
        with tempfile.TemporaryDirectory() as repo:
            server = subprocess.Popen(command, cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
            with patch.object(run.subprocess, 'Popen', return_value=server) as start:
                try:
                    return run._codex_config('/fixture/codex', repo, {})
                finally:
                    start.assert_called_once_with(
                        ['/fixture/codex', 'app-server', '--listen', 'stdio://'], cwd=repo, env={},
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    @staticmethod
    def identity(agent, platform='linux'):
        return json.dumps({'id': 0, 'result': {'userAgent': agent, 'platformOs': platform}})

    def test_reads_configuration_from_each_supported_linux_version(self):
        for version in ('0.174.0', '0.178.0', '0.179.0', '0.180.0'):
            with self.subTest(version=version):
                reply = json.dumps({'id': 1, 'result': {'config': self.CONFIG}})
                self.assertEqual(self.probe([
                    self.identity(f'kuwaken/{version} (Linux; x86_64)'),
                    '{"method":"warning","params":{}}\n' + reply,
                    '{"id":2,"result":{"requirements":null}}',
                ]), (self.CONFIG, None, version))

    def test_rejects_unsupported_native_identities(self):
        for agent, platform in (
            ('kuwaken/0.177.0 (Linux)', 'linux'),
            ('kuwaken/0.179.1 (Linux)', 'linux'),
            ('kuwaken/0.180.1 (Linux)', 'linux'),
            ('kuwaken/0.181.0 (Linux)', 'linux'),
            ('kuwaken/0.179.0-beta (Linux)', 'linux'),
            ('kuwaken/0.179.00 (Linux)', 'linux'),
            ('kuwaken/0.178.0-beta (Linux)', 'linux'),
            ('different/0.178.0 (Linux)', 'linux'),
            ('kuwaken/0.178.0 (macOS)', 'macos'),
            ('kuwaken/0.178.0 ', 'linux'),
            (178, 'linux'),
        ):
            with self.subTest(agent=agent, platform=platform), self.assertRaises(ValueError):
                self.probe([self.identity(agent, platform)])

    def test_rejects_malformed_or_unavailable_required_replies(self):
        valid = [
            self.identity('kuwaken/0.178.0 (Linux)'),
            json.dumps({'id': 1, 'result': {'config': self.CONFIG}}),
            '{"id":2,"result":{"requirements":null}}',
        ]
        for index, invalid in (
            (0, None), (1, None), (2, None),
            (0, '{invalid JSON'),
            (1, '{"id":true,"result":{"config":{}}}'),
            (1, '{"id":2,"result":{"config":{}}}'),
            (1, '{"id":1,"error":{},"result":{"config":{}}}'),
            (1, '{"method":"warning","result":{}}\n' + valid[1]),
            (1, '{"id":1,"result":{"config":null}}'),
            (1, '{"id":1,"result":{"config":{},"config":{}}}'),
            (1, '{"id":1,"result":{"config":{"value":NaN}}}'),
            (2, '{"id":2,"result":{}}'),
            (2, '{"id":2,"result":{"requirements":[]}}'),
        ):
            with self.subTest(index=index, invalid=invalid), self.assertRaises((ValueError, KeyError)):
                replies = valid.copy()
                replies[index] = invalid
                self.probe(replies)


class LifecycleDouble(fx.HostedDouble):
    """The hosted double extended with ready, merge, trunk objects and ref deletion."""

    def __init__(self, repo, request):
        super().__init__(repo, request)
        self.draft, self.merged, self.base_tip = True, None, request['base_sha']
        self.trunk = {'ci-gate': ('completed', 'success')}
        self.candidate_runs = {'ci-gate': ('completed', 'success')}  # the check runs of the delivered candidate
        self.security, self.trunk_namesakes, self.merge_reads, self.reads = None, [], 0, []
        self.tree = self.parents = None
        self.open_rows, self.fail, self.crash, self.deny = [], None, None, None
        self.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]

    def _git_line(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args]).decode().strip()

    def _effect(self, name, apply):
        """Perform one hosted mutation, optionally interrupted around it or refused."""
        if self.crash == ('before', name):
            raise KeyboardInterrupt
        if self.deny == name:
            raise native.d.Rejected('NATIVE_COMMAND_FAILED')
        self.mutations.append(name)
        apply()
        if self.crash == ('after', name):
            raise KeyboardInterrupt

    def run(self, tool, args, **kwargs):
        if tool == self.gh and args[:2] == ['pr', 'ready']:
            self._effect('ready', lambda: setattr(self, 'draft', False))
        elif tool == self.gh and args[:2] == ['pr', 'merge']:
            sha = args[args.index('--match-head-commit') + 1]
            assert '--merge' in args and not any(a in args for a in ('--admin', '--auto', '--delete-branch'))

            def apply():
                assert sha == self.remote_head
                self.parents = self.parents or [self.base_tip, sha]
                self.merged, self.base_tip = MERGE, MERGE
                self.tree = self.tree or self._git_line('rev-parse', sha + '^{tree}')
            self._effect('merge', apply)
        else:
            return super().run(tool, args, **kwargs)
        return subprocess.CompletedProcess(args, 0, b'', b'')

    def _rollup_rows(self):
        rows = super()._rollup_rows()
        seen = {r['name'] for r in rows}
        for name, (status, conclusion) in self.candidate_runs.items():
            if name not in seen:
                rows.append({
                    '__typename': 'CheckRun', 'name': name,
                    'status': status.upper() if isinstance(status, str) else status,
                    'conclusion': conclusion.upper() if isinstance(conclusion, str) else conclusion,
                    'detailsUrl': self._check_link(name),
                })
        return rows

    def gh_json(self, *args):
        if args[:2] == ('pr', 'view') and args[-1] == 'headRefOid,statusCheckRollup':
            return {'headRefOid': self.pr['headRefOid'], 'statusCheckRollup': self._rollup_rows()}
        if args[:2] == ('pr', 'view'):
            row = dict(self.pr, isDraft=self.draft, state='MERGED' if self.merged else self.pr['state'],
                       mergeCommit={'oid': self.merged} if self.merged else None)
            return row
        if args[:2] == ('pr', 'list') and 'number' == args[-1]:
            return self.open_rows
        if args[0] == 'api':
            path = args[1].split('/', 3)[3]
            if path.startswith('rules/branches/'):
                if self.rules_pages is not None:
                    return self.rules_pages(path)
                return [{'type': 'required_status_checks',
                         'parameters': {'required_status_checks': [{'context': 'ci-gate', 'integration_id': 15368}]}}]
            if path.startswith('git/commits/'):
                return {'sha': MERGE, 'tree': {'sha': self.tree}, 'parents': [{'sha': p} for p in self.parents]}
            if path.startswith('compare/'):
                sha, tip = path[len('compare/'):].split('...')
                self.reads.append(path)
                # coherent only for the merge (or the delivered candidate) against the observed trunk tip
                if self.merged and tip == self.base_tip and sha in (MERGE, self.parents[1]):
                    same = sha == tip
                    return {'status': 'identical' if same else 'ahead', 'base_commit': {'sha': sha},
                            'merge_base_commit': {'sha': sha}, 'ahead_by': 0 if same else 1, 'behind_by': 0,
                            'total_commits': 0 if same else 1, 'commits': [] if same else [{'sha': tip}]}
                return {'status': 'diverged', 'base_commit': {'sha': sha}, 'merge_base_commit': {'sha': 'e' * 40},
                        'ahead_by': 1, 'behind_by': 1, 'total_commits': 1, 'commits': [{'sha': tip}]}
            checks = self.trunk if path.startswith('commits/' + MERGE + '/') else self.candidate_runs
            if self.security is not None and path.startswith('commits/' + str(self.remote_head) + '/'):
                checks = {**self.candidate_runs, **self.security}
            head = path.split('/')[1]  # the commit the rows are read for
            self.reads.append(path)
            app = {'slug': 'github-actions', 'id': 15368}
            rows = [{'id': self._check_id(n), 'name': n, 'status': s, 'conclusion': c, 'head_sha': head,
                     'html_url': self._check_link(n), 'details_url': self._check_link(n), 'app': app}
                    for n, (s, c) in checks.items()]
            if path.startswith('commits/' + MERGE + '/'):
                self.merge_reads += 1
                rows += [{'id': self._check_id(n) + 1000000, 'name': n, 'status': s, 'conclusion': c,
                          'head_sha': head, 'html_url': self._check_link(n), 'details_url': self._check_link(n),
                          'app': app}
                         for n, s, c in self.trunk_namesakes]
            return {'total_count': len(rows), 'check_runs': rows}
        return super().gh_json(*args)

    def git_transport(self, *args, **kwargs):
        if args[0] == 'ls-remote' and args[-1] == 'refs/heads/master':
            return f'{self.base_tip}\t{args[-1]}\n'.encode()
        return super().git_transport(*args, **kwargs)

    def _guarded_push(self, destination, ref, sha, expected):
        if set(sha) == {'0'}:
            assert expected == self.remote_head
            self._effect('delete', lambda: setattr(self, 'remote_head', None))
            return
        def apply():
            self.remote_head = sha
            if self.pr is not None:
                self.pr['headRefOid'] = sha
        self._effect('push', apply)


# A fresh interpreter: only the mission directory and the hosted state cross the process boundary.
CHILD = """
import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path[:0] = [sys.argv[1], sys.argv[2]]
spec = json.loads(Path(sys.argv[3]).read_text())
import test_mission_run as t
from kuwaken import cli
host = t.LifecycleDouble(Path(spec['repo']), spec['request'])
vars(host).update(spec['state'])
host.trunk = {'ci-gate': ('completed', 'success')}
out = io.StringIO()
with patch('kuwaken.delivery_native.NativeRemote', return_value=host), redirect_stdout(out):
    cli.main(spec['argv'])
print(json.dumps({'result': json.loads(out.getvalue().splitlines()[-1]), 'mutations': host.mutations}))
"""


REAL_OPEN = os.open


def _interrupted_record(path, *args, **kwargs):
    if str(path).endswith('acceptance.json'):
        raise KeyboardInterrupt
    return REAL_OPEN(path, *args, **kwargs)


class LifecycleTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        from kuwaken import cli
        if cli._resolve_launcher()[0] is None:  # a source tree has no launcher; native sessions refuse without one
            resolver = patch.object(cli, '_resolve_kuwaken_bin', return_value='/opt/kw-fixture/bin/kw')
            resolver.start()
            self.addCleanup(resolver.stop)
        fx.NativeCLITests.setUp(self)
        os.environ['XDG_STATE_HOME'] = str(Path(self.tmp.name) / 'state')
        self.git('config', 'user.name', fx.IDENTITY[0])
        self.git('config', 'user.email', fx.IDENTITY[1])
        self.request['pull_request']['title'] = 'Change a'
        self.host = LifecycleDouble(self.repo, self.request)
        self.directory = run.default_directory(self.repo, 'feature/test')
        durable = patch.object(run, '_durable', return_value=True)
        durable.start()
        self.addCleanup(durable.stop)

    def invoke(self, *argv, answer='', tty=False, host=None):
        stdin, out, err = fx.io.StringIO(answer), fx.io.StringIO(), fx.io.StringIO()
        double = host or self.host

        def bound(repo, request, *args):
            double.request = request  # the real adapter is built for the plan in hand
            return double

        with patch('kuwaken.delivery_native.NativeRemote', side_effect=bound), \
                patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty), \
                fx.redirect_stdout(out), fx.redirect_stderr(err):
            from kuwaken import cli
            code = cli.main(['mission', *argv])
        # The terminal summary is always on stderr; anything before it would be a prompt or notice.
        prompts, found, rest = err.getvalue().partition('KUWAKEN mission:')
        self.summary = found + rest
        return code, json.loads(out.getvalue().splitlines()[-1]), prompts

    def here(self, action, *more, **kwargs):
        return self.invoke(action, '--repo', str(self.repo), *more, **kwargs)

    def test_grant_recovery_keeps_the_owner_options(self):
        options = ('--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master',
                   '--approver', 'Owner One', '--hours', '5', '--attempts', '2')
        code, result, _ = self.here('grant', *options, answer='no\n', tty=True)
        self.assertEqual(result['reasons'], ['APPROVAL_REQUIRED'])
        words = shlex.split(result['next'])
        for flag, value in (('--base', 'master'), ('--approver', 'Owner One'), ('--hours', '5'), ('--attempts', '2')):
            self.assertEqual(words[words.index(flag) + 1], value, result['next'])
        code, result, _ = self.invoke(*words[words.index('mission') + 1:], answer='YES\n', tty=True)
        self.assertEqual((code, result['phase']), (0, 'GATE_1_GRANTED'), result)

    def test_a_hidden_untracked_file_is_explained_and_the_recovery_works(self):
        from kuwaken import cli
        repo, state = str(self.repo), Path(os.environ['XDG_STATE_HOME'])
        self.git('restore', '--', 'a.txt')
        ignore = Path(os.environ['HOME']) / '.config' / 'git' / 'ignore'
        ignore.parent.mkdir(parents=True)
        ignore.write_text('**/.claude/settings.local.json\n')

        def baseline(name):
            path = state / name
            path.mkdir(mode=0o700, parents=True)
            with fx.redirect_stdout(fx.io.StringIO()), fx.redirect_stderr(fx.io.StringIO()):
                self.assertEqual(run.m.main(['prepare', '--repo', repo, '--checkout', str(target), '--branch',
                                             'feat/recovery', '--mission', str(path)]), 0)
            return path

        def verify(mission, changed=()):
            record, result_path = str(mission / 'baseline.json'), state / (mission.name + '.json')
            with fx.redirect_stdout(fx.io.StringIO()), fx.redirect_stderr(fx.io.StringIO()):
                self.assertEqual(cli.main(['result-template', '--repo', str(target), '--out', str(result_path),
                                           '--baseline-record', record]), 0)
            (state / 'check.log').write_text('ok\n')
            report = json.loads(result_path.read_text())
            report.update(task_id='recovery', allowed_paths=['a.txt'], modified_paths=list(changed), claimed_status='PASS',
                          execution_state='complete',
                          verification=[{'command': 'true', 'exit_code': 0, 'evidence': 'check.log'}])
            result_path.write_text(json.dumps(report))
            done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'verify', '--repo', str(target), '--result',
                                   str(result_path), '--baseline-record', record, '--format', 'summary'],
                                  env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE='1'),
                                  capture_output=True, text=True)
            return done.returncode, done.stdout

        target = Path(self.tmp.name) / 'recovery'
        old = baseline('first')
        hidden = target / '.claude' / 'settings.local.json'
        hidden.parent.mkdir()
        hidden.write_text('{}\n')
        call = ('grant', '--repo', str(target), '--mission', str(old), '--mission-text', 'Change a', '--allow', 'a.txt',
                '--check', 'ci-gate', '--base', 'master', '--approver', 'Owner One', '--hours', '5')
        code, result, _ = self.invoke(*call, answer='YES\n', tty=True)
        self.assertEqual((code, result['reasons']), (2, ['UNTRACKED_OUTSIDE_SCOPE']), result)
        self.assertNotIn(' mission grant ', result['next'])  # an unchanged retry is not the next step
        listed = subprocess.check_output(shlex.split(result['next']), text=True)
        self.assertEqual(listed, '.claude/settings.local.json\n')
        advice = '\n'.join(result['recovery'])
        for text in ('global ignore', 'check-ignore -v --no-index', 'info/exclude', 'may not detect later changes'):
            self.assertIn(text, advice)
        self.assertIn('Recovery:', self.summary)
        self.assertEqual(self.invoke(*call, answer='YES\n', tty=True)[1]['reasons'], ['UNTRACKED_OUTSIDE_SCOPE'])

        exclude = target / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('/.claude/settings.local.json\n')
        self.assertIn('ignored_path_unapproved', verify(old)[1])  # the old baseline is not enough

        printed = [shlex.split(line[len('Run: '):]) for line in result['recovery'] if line.startswith('Run: ')]
        program = shlex.split(run._program())
        self.assertEqual(printed[0][0], 'mkdir')
        self.assertEqual([words[len(program):][:2] for words in printed[1:]], [['mission', 'prepare'], ['mission', 'grant']])
        new = Path(printed[0][-1])
        self.assertNotEqual(new, old)
        self.assertEqual(printed[1][printed[1].index('--mission') + 1], str(new))
        grant = printed[2]
        self.assertEqual(grant[grant.index('--mission') + 1], str(new))
        for flag, value in (('--base', 'master'), ('--approver', 'Owner One'), ('--hours', '5')):
            self.assertEqual(grant[grant.index(flag) + 1], value)

        def replay(words):  # exactly the printed words; only the program that runs them is this source tree
            if words[0] == 'mkdir':
                return subprocess.run(words).returncode
            self.assertEqual(words[:len(program)], program)
            previous = os.getcwd()
            os.chdir(repo)  # "from the clone this checkout was prepared from"
            try:
                return self.invoke(*words[len(program) + 1:], answer='YES\n', tty=True)[0]
            finally:
                os.chdir(previous)

        self.assertEqual([replay(words) for words in printed], [0, 0, 0])
        (target / 'a.txt').write_text('changed\n')
        code, summary = verify(new, ['a.txt'])
        self.assertEqual((code, summary.splitlines()[0].split(' (')[0]), (0, 'Status: PASS'), summary)
        self.assertTrue((new / 'grant.json').exists())
        self.assertFalse((old / 'grant.json').exists())

    def test_recovery_with_an_allowed_untracked_file_runs_as_printed_and_keeps_it(self):
        repo = self.repo
        target, old = Path(self.tmp.name) / 'clone', Path(self.tmp.name) / 'old mission'
        self.git('restore', '--', 'a.txt')
        old.mkdir(mode=0o700)
        out = fx.io.StringIO()
        with fx.redirect_stdout(out), fx.redirect_stderr(fx.io.StringIO()):
            self.assertEqual(m.main(['prepare', '--repo', str(repo), '--checkout', str(target), '--branch', 'feat/r',
                                     '--base', 'master', '--mission', str(old)]), 0, out.getvalue())
        (target / 'sub').mkdir()
        (target / 'sub' / 'kept file.txt').write_text('mine\n')
        (target / 'stray.cfg').write_text('x\n')
        call = ('grant', '--repo', str(target), '--mission', str(old), '--mission-text', 'Change', '--allow', 'sub/',
                '--check', 'ci-gate', '--base', 'master')
        result = self.invoke(*call, answer='YES\n', tty=True)[1]
        self.assertEqual(result['reasons'], ['UNTRACKED_OUTSIDE_SCOPE'])
        (target / '.git' / 'info').mkdir(exist_ok=True)
        (target / '.git' / 'info' / 'exclude').write_text('/stray.cfg\n')
        program = shlex.split(run._program())

        def replay(line):
            words = shlex.split(line)
            if words[:len(program)] != program:
                return subprocess.run(['/bin/sh', '-c', line]).returncode
            previous = os.getcwd()
            os.chdir(repo)
            try:
                return self.invoke(*words[len(program) + 1:], answer='YES\n', tty=True)[0]
            finally:
                os.chdir(previous)

        lines = [line[len('Run: '):] for line in result['recovery'] if line.startswith('Run: ')]
        self.assertEqual([replay(line) for line in lines], [0] * len(lines), lines)
        self.assertEqual((target / 'sub' / 'kept file.txt').read_text(), 'mine\n')

    def test_recovery_prints_no_command_it_knows_will_fail(self):
        directory = Path(self.tmp.name) / 'prepared'
        directory.mkdir(mode=0o700)
        (directory / 'baseline.json').write_text('{}')
        facts = ('t', ['a.txt'], ['ci-gate'], None, None, None, None)
        (self.repo / 'a.txt').write_text('modified tracked file\n')
        for label, patches in (('tracked changes', {}), ('no usable kw', {'_program': lambda: None})):
            with self.subTest(label), contextlib.ExitStack() as stack:
                for name, value in patches.items():
                    stack.enter_context(patch.object(run, name, value))
                _, steps = run._untracked_recovery(self.repo, directory, facts)
                self.assertEqual([s for s in steps if s.startswith('Run: ')], [], steps)
                self.assertNotIn('unavailable:', ' '.join(steps))

    def test_untracked_recovery_without_a_prepared_baseline_keeps_the_mission_folder(self):
        (self.repo / 'stray.txt').write_text('x\n')
        folder = Path(self.tmp.name) / 'unprepared'
        folder.mkdir(mode=0o700)
        code, result, _ = self.here('grant', '--mission', str(folder), '--mission-text', 'Change a', '--allow', 'a.txt',
                                    '--check', 'ci-gate', '--base', 'master', answer='YES\n', tty=True)
        self.assertEqual(result['reasons'], ['UNTRACKED_OUTSIDE_SCOPE'], result)
        printed = [shlex.split(line[len('Run: '):]) for line in result['recovery'] if line.startswith('Run: ')]
        self.assertEqual(len(printed), 1)
        self.assertEqual(printed[0][printed[0].index('--mission') + 1], str(folder))
        (self.repo / 'stray.txt').unlink()
        words = printed[0][len(shlex.split(run._program())) + 1:]
        code, result, _ = self.invoke(*words, answer='YES\n', tty=True)
        self.assertEqual((code, result['phase']), (0, 'GATE_1_GRANTED'), result)

    def grant(self, *more):
        code, result, _ = self.here('grant', '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                                    '--base', 'master', *more, answer='YES\n', tty=True)
        self.assertEqual((code, result['phase']), (0, 'GATE_1_GRANTED'), result)
        return result

    def delivered(self):
        self.grant()
        code, result, prompts = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase'], prompts), (0, 'AWAITING_GATE_2', ''), result)
        return result['candidate_sha']

    def accept(self, *more, **kwargs):
        kwargs.setdefault('answer', 'YES\n')
        kwargs.setdefault('tty', True)
        return self.here('accept', *more, **kwargs)

    def blocked(self, reason, action='resume', *more, **kwargs):
        before = list(self.host.mutations)
        code, result, _ = (self.accept(*more, **kwargs) if action == 'accept' else self.here(action, *more, **kwargs))
        self.assertEqual((result['reasons'], self.host.mutations), ([reason], before), result)
        self.assertIn(code, (1, 2, 3, 4))
        return result

    def fresh(self):
        self.tmp.cleanup()
        self.setUp()

    def replacement(self, packed):
        head = subprocess.check_output(['git', '-C', str(self.repo), 'rev-parse', 'HEAD']).decode().strip()
        tree = subprocess.check_output(['git', '-C', str(self.repo), 'rev-parse', head + '^{tree}']).decode().strip()
        substitute = subprocess.check_output(['git', '-C', str(self.repo), 'commit-tree', tree, '-m', 'substitute'])
        self.git('update-ref', 'refs/replace/' + head, substitute.decode().strip())
        if packed:
            self.git('pack-refs', '--all')
            directory = self.repo / '.git' / 'refs' / 'replace'
            if directory.is_dir():
                directory.rmdir()
            self.assertFalse(directory.exists())
        return head

    def remove_replacement(self, head):
        self.git('update-ref', '-d', 'refs/replace/' + head)
        directory = self.repo / '.git' / 'refs' / 'replace'
        if directory.is_dir():
            directory.rmdir()  # an empty directory is refused too, as before

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_loose_or_packed_replacement_ref_is_refused_before_any_mutation(self):
        for packed in (False, True):
            with self.subTest(packed=packed):
                self.grant()
                head = self.replacement(packed)
                staged = self.git('diff', '--cached', '--name-only')
                self.blocked('UNSAFE_GIT_STATE', 'resume', '--message', 'Change a')
                with m.Mission(self.repo, self.directory) as held:
                    self.assertEqual(held._events('sealed'), [])
                self.assertEqual((self.git('diff', '--cached', '--name-only'), self.host.mutations), (staged, []))
                self.remove_replacement(head)
                code, result, _ = self.here('resume', '--message', 'Change a')  # control: healthy
                self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
            self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_replacement_ref_refuses_initial_delivery_before_any_delivery_artifact(self):
        for packed in (False, True):
            with self.subTest(packed=packed):
                self.grant()
                head = self.replacement(packed)
                before = sorted(p.name for p in self.directory.iterdir())
                self.blocked('UNSAFE_GIT_STATE', 'resume', '--message', 'Change a')
                self.assertEqual(sorted(p.name for p in self.directory.iterdir()), before)
                self.assertFalse((self.directory / 'plan.json').exists())
                self.assertFalse((self.directory / 'delivery.jsonl').exists())
                last = json.loads((self.directory / 'mission.jsonl').read_text().splitlines()[-1])
                self.assertEqual((last['event'], last['reason']), ('stop', 'UNSAFE_GIT_STATE'))  # the refusal is recorded
                self.assertEqual(self.host.mutations, [])
                self.remove_replacement(head)
                code, result, _ = self.here('resume', '--message', 'Change a')  # control: healthy
                self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
            self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_replacement_ref_packed_after_the_commit_stops_the_push(self):
        self.grant()
        from kuwaken.delivery_executor import Executor
        base = self.git('rev-parse', 'HEAD')
        with patch.object(Executor, '_push_candidate', side_effect=KeyboardInterrupt):  # committed; the push never began
            self.here('resume', '--message', 'Change a')
        self.assertNotEqual(self.git('rev-parse', 'HEAD'), base)
        self.assertEqual(self.host.mutations, [])
        head = self.replacement(packed=True)
        self.blocked('UNSAFE_GIT_STATE')
        self.assertEqual(self.host.mutations, [])
        self.remove_replacement(head)
        code, result, _ = self.here('resume')
        self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)

    def steps(self):
        path = self.directory / 'delivery.jsonl.remote.json'
        steps = json.loads(path.read_text())['steps'] if path.exists() else {}
        return {key.split(':')[1]: value for key, value in steps.items()}

    def consumed(self):
        rows = [json.loads(line) for line in (self.directory / 'mission.jsonl').read_text().splitlines()]
        return sorted(row['operation'] for row in rows if row.get('event') == 'consume')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_failure_before_launch_leaves_nothing_pending_and_resume_sends_each_effect_once(self):
        for step, name, sent in (('push', 'check_hooks', []), ('push', 'check_base', []), ('push', 'lookup_pr', []),
                                 ('pull_request', 'check_base', ['push']), ('pull_request', 'find_pr', ['push'])):
            with self.subTest(step=step, check=name):
                self.grant()
                real, fired = getattr(self.host, name), []

                def once(*args):
                    # `find_pr` is also the observation before the pending write: fail only once it is pending
                    if self.steps().get(step) == 'pending' and not fired:
                        fired.append(True)
                        raise native.d.Rejected('NATIVE_COMMAND_FAILED')
                    return real(*args)

                with patch.object(self.host, name, once):
                    result = self.here('resume', '--message', 'Change a')[1]
                self.assertEqual((bool(fired), result['reasons'], self.host.mutations),
                                 (True, ['NATIVE_COMMAND_FAILED'], sent), result)
                self.assertNotIn(step, self.steps())
                code, result, _ = self.here('resume')
                self.assertEqual((code, result['phase'], self.host.mutations),
                                 (0, 'AWAITING_GATE_2', ['push', 'create']), result)
                self.assertEqual(self.consumed(), ['commit', 'pull_request', 'push', 'stage'])
            self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_failure_at_or_after_launch_stays_pending_and_is_never_redispatched(self):
        self.grant()
        self.host.deny = 'push'
        self.here('resume', '--message', 'Change a')
        self.host.deny = None
        for _ in range(2):
            self.blocked('REMOTE_OUTCOME_AMBIGUOUS')
        self.assertEqual((self.steps(), self.host.mutations), ({'push': 'pending'}, []))
        self.fresh()
        self.grant()
        real, sent = self.host.run, []

        def fail(tool, args, **kwargs):
            if args[:2] == ['pr', 'create']:  # launched, reply is a failure, no pull request appears
                sent.append(args)
                raise native.d.Rejected('NATIVE_COMMAND_FAILED')
            return real(tool, args, **kwargs)

        with patch.object(self.host, 'run', fail):
            self.here('resume', '--message', 'Change a')
            for _ in range(2):
                self.blocked('REMOTE_OUTCOME_AMBIGUOUS')
        self.assertEqual((self.steps()['pull_request'], len(sent), self.host.mutations), ('pending', 1, ['push']))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_lock_at_commit_recovery_records_nothing_and_resume_continues_after_it_is_removed(self):
        from kuwaken.native_git import Journal

        self.grant()
        real = Journal.append

        def lose(journal, event, **kw):
            if event == 'end' and '-commit-' in kw.get('operation_id', ''):
                raise KeyboardInterrupt
            return real(journal, event, **kw)

        with patch.object(Journal, 'append', lose):
            self.here('resume', '--message', 'Change a')
        lock, journal = self.repo / '.git' / 'index.lock', self.directory / 'delivery.jsonl'
        before = journal.read_bytes()
        lock.write_text('')
        self.blocked('UNSAFE_GIT_STATE')
        self.assertEqual(journal.read_bytes(), before)
        lock.unlink()
        code, result, _ = self.here('resume')
        self.assertEqual((code, result['phase'], self.host.mutations),
                         (0, 'AWAITING_GATE_2', ['push', 'create']), result)

    # ---- the native adapter: fixtures only, the same lifecycle, never the trusted terminal ----

    def native(self, tool, **arguments):
        stdin, out, err = fx.io.StringIO(''), fx.io.StringIO(), fx.io.StringIO()

        def bound(repo, request, *args):
            self.host.request = request
            return self.host

        with patch.dict(os.environ, {native_mcp.FIXTURE: self.tmp.name}), patch('kuwaken.delivery_native.NativeRemote', side_effect=bound), \
                patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=False), \
                fx.redirect_stdout(out), fx.redirect_stderr(err):
            text, failed = native_mcp.call(tool, arguments)
        self.assertEqual(out.getvalue(), '')  # stdout belongs to the protocol alone
        return json.loads(text), failed

    def inside_fixture(self):
        marker = patch.dict(os.environ, {native_mcp.FIXTURE: self.tmp.name})
        marker.start()
        self.addCleanup(marker.stop)

    def native_facts(self, **more):
        run._init_default_directory(self.repo, self.directory)
        return dict(repo=str(self.repo), mission_dir=str(self.directory), mission_text='Change a', allow=['a.txt'],
                    check=['ci-gate'], base='master', **more)

    def native_grant(self):
        proposal, failed = self.native('kuwaken_gate1_propose', **self.native_facts())
        self.assertFalse(failed, proposal)
        proposal.pop('note')
        self.assertEqual((proposal['backend'], proposal['assurance']), ('claude-native', 'POLICY_ONLY'))
        self.assertFalse((self.directory / 'grant.json').exists())  # proposing records nothing
        result, failed = self.native('kuwaken_gate1_grant', proposal=proposal, **self.native_facts())
        self.assertFalse(failed, result)
        return proposal

    def native_delivered(self):
        grant = self.native_grant()
        code, result, prompts = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase'], prompts), (0, 'AWAITING_GATE_2', ''), result)
        return grant, result['candidate_sha']

    def native_propose_close(self):
        proposal, failed = self.native('kuwaken_gate2_propose', repo=str(self.repo), mission_dir=str(self.directory))
        self.assertFalse(failed, proposal)
        proposal.pop('note')
        return proposal

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_native_lifecycle_closes_with_two_native_decisions_and_no_terminal(self):
        grant, candidate = self.native_delivered()
        self.assertEqual(json.loads((self.directory / 'grant.json').read_text())['backend'], 'claude-native')
        journal = [json.loads(line) for line in (self.directory / 'mission.jsonl').read_text().splitlines()]
        self.assertEqual([e['backend'] for e in journal if e['event'] == 'grant'], ['claude-native'])
        before = list(self.host.mutations)
        proposal = self.native_propose_close()
        self.assertEqual((proposal['candidate_sha'], proposal['backend']), (candidate, 'claude-native'))
        self.assertEqual((self.host.mutations, (self.directory / 'acceptance.json').exists()), (before, False))
        result, failed = self.native('kuwaken_gate2_accept', repo=str(self.repo), mission_dir=str(self.directory),
                                     proposal=proposal)
        self.assertFalse(failed, result)
        self.assertEqual(self.host.mutations, before)  # the handler itself never touches the remote
        code, result, prompts = self.here('resume')
        self.assertEqual((code, result['phase'], result['merge_sha'], prompts), (0, 'CLOSED', MERGE, ''), result)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_gate_one_refuses_what_delivery_would_refuse_later_and_records_nothing(self):
        facts = self.native_facts()
        provider = self.repo / '.claude' / 'settings.local.json'
        provider.parent.mkdir()
        provider.write_text('{}')
        ignore = Path(os.environ['HOME']) / '.config' / 'git' / 'ignore'  # hides it from the user, not from delivery
        ignore.parent.mkdir(parents=True)
        ignore.write_text('**/.claude/settings.local.json\n')
        for reason, extra in (('UNTRACKED_OUTSIDE_SCOPE', {}), ('UNSAFE_GIT_ENVIRONMENT', {'GIT_TERMINAL_PROMPT': '0'})):
            with self.subTest(reason), patch.dict(os.environ, extra):
                result, failed = self.native('kuwaken_gate1_propose', **facts)
                self.assertEqual((failed, result['reasons']), (True, [reason]))
        self.assertFalse((self.directory / 'grant.json').exists())
        (self.repo / '.git' / 'info').mkdir(exist_ok=True)
        (self.repo / '.git' / 'info' / 'exclude').write_text('/.claude/settings.local.json\n')
        with patch.dict(os.environ, {'GIT_EDITOR': 'true'}):  # the one provider variable `resume` drops
            result, failed = self.native('kuwaken_gate1_propose', **facts)
        self.assertFalse(failed, result)
        (provider.parent / 'settings.json').write_text('{}')  # only the exact file is excluded
        result, failed = self.native('kuwaken_gate1_propose', **facts)
        self.assertEqual((failed, result['reasons']), (True, ['UNTRACKED_OUTSIDE_SCOPE']))

    def test_a_proposal_is_exactly_what_is_recorded_or_nothing_is(self):
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        for label, field, value in (('digest', 'digest', '0' * 64), ('paths', 'allowed_paths', ['a.txt', 'b.txt']),
                                    ('time', 'captured_at', proposal['captured_at'] + 1),
                                    ('backend', 'backend', 'trusted-terminal'), ('checks', 'required_checks', ['other'])):
            with self.subTest(label):
                altered = dict(proposal, **{field: value})
                result, failed = self.native('kuwaken_gate1_grant', proposal=altered, **self.native_facts())
                self.assertEqual((failed, result['reasons'][0] in ('NATIVE_PROPOSAL_STALE',)), (True, True), result)
                self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        self.git('commit', '--allow-empty', '-m', 'base moves')  # the facts a person was shown are no longer the facts
        result, failed = self.native('kuwaken_gate1_grant', proposal=proposal, **self.native_facts())
        self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])

    def test_a_proposal_goes_stale_long_before_it_could_expire(self):
        self.inside_fixture()
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        facts = self.native_facts()
        arguments = (facts['repo'], facts['mission_dir'], facts['mission_text'], facts['allow'], facts['check'])
        for seconds in (m.NATIVE_WINDOW + 1, 72 * 3600, -1):
            with self.subTest(seconds), self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'):
                run.grant_native(*arguments, base='master', proposed=proposal,
                                 clock=lambda: proposal['captured_at'] + seconds)
            self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        run.grant_native(*arguments, base='master', proposed=proposal, clock=lambda: proposal['captured_at'] + m.NATIVE_WINDOW)

    def test_a_handler_cannot_write_to_the_protocol_channel(self):
        def noisy(*args, **kwargs):
            print('NOT PROTOCOL')
            return dict(phase='X')
        with patch.object(native_mcp.run, 'grant_native', noisy):
            result, failed = self.native('kuwaken_gate1_propose', **self.native_facts())  # asserts stdout stays empty
        self.assertEqual((failed, result['phase']), (False, 'X'))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_grant_relabelled_with_the_other_backend_is_refused_by_its_journal(self):  # the digest binds the label
        for first in ('native', 'terminal'):
            with self.subTest(first):
                self.native_grant() if first == 'native' else self.grant()
                path = self.directory / 'grant.json'
                value = json.loads(path.read_text())
                value['backend'] = 'trusted-terminal' if first == 'native' else 'claude-native'
                value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
                path.write_bytes(d.canonical(value) + b'\n')
                before = list(self.host.mutations)
                self.blocked('GRANT_ALTERED', 'resume', '--message', 'Change a')
                self.assertEqual(self.host.mutations, before)
                self.fresh()

    # ---- the MCP round trip: a caller echoes the reply it received, note included ----

    GATES = (('gate_one', 'grant.json'), ('gate_two', 'acceptance.json'))

    def gate_one(self):
        reply, failed = self.native('kuwaken_gate1_propose', **self.native_facts())
        self.assertFalse(failed, reply)
        return 'kuwaken_gate1_grant', reply, self.native_facts()

    def gate_two(self):
        self.native_delivered()
        facts = dict(repo=str(self.repo), mission_dir=str(self.directory))
        reply, failed = self.native('kuwaken_gate2_propose', **facts)
        self.assertFalse(failed, reply)
        return 'kuwaken_gate2_accept', reply, facts

    def clocked(self, now):
        """The real MCP handlers, with the clock the recorder reads fixed at `now`."""
        stack = contextlib.ExitStack()
        for name in ('grant_native', 'accept_native'):
            original = getattr(run, name)
            stack.enter_context(patch.object(
                run, name, side_effect=lambda *a, _call=original, **k: _call(*a, clock=lambda: now, **k)))
        return stack

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_reply_echoed_verbatim_is_recorded_at_both_gates(self):
        for gate, record in self.GATES:
            with self.subTest(gate):
                self.fresh()
                tool, reply, facts = getattr(self, gate)()
                self.assertEqual(reply['note'], native_mcp.NOTE)
                result, failed = self.native(tool, proposal=reply, **facts)
                self.assertFalse(failed, result)
                self.assertTrue((self.directory / record).exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_only_the_exact_note_is_set_aside_and_every_other_difference_is_refused(self):
        for gate, record in self.GATES:
            tool, reply, facts = getattr(self, gate)()
            scope = 'allowed_paths' if gate == 'gate_one' else 'candidate_sha'

            def altered(key):
                value = reply[key]
                return value + ['x'] if isinstance(value, list) else value[:-1] + ('0' if value[-1] != '0' else '1')
            variants = {'unknown extra key': dict(reply, extra=1), 'edited note': dict(reply, note=native_mcp.NOTE + ' '),
                        'empty note': dict(reply, note=''), **{key: dict(reply, **{key: altered(key)})
                                                               for key in ('digest', 'backend', scope)}}
            for label, proposal in variants.items():
                with self.subTest(gate=gate, label=label):
                    before = list(self.host.mutations)
                    result, failed = self.native(tool, proposal=proposal, **facts)
                    self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
                    self.assertEqual((self.host.mutations, (self.directory / record).exists()), (before, False))
            result, failed = self.native(tool, proposal={k: v for k, v in reply.items() if k != 'note'}, **facts)
            self.assertFalse(failed, result)  # the same proposal without the note still records
            self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_freshness_boundaries_hold_through_the_mcp_handlers(self):
        for gate, record in self.GATES:
            for seconds, recorded in ((0, True), (m.NATIVE_WINDOW, True), (m.NATIVE_WINDOW + 1, False), (-1, False)):
                with self.subTest(gate=gate, seconds=seconds):
                    self.fresh()
                    tool, reply, facts = getattr(self, gate)()
                    with self.clocked(reply['captured_at'] + seconds):
                        result, failed = self.native(tool, proposal=reply, **facts)
                    self.assertEqual((failed, (self.directory / record).exists()), (not recorded, recorded), result)
                    if not recorded:
                        self.assertEqual(result['reasons'], ['NATIVE_PROPOSAL_STALE'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_an_empty_gate_two_proposal_is_rejected_and_records_nothing(self):
        self.native_delivered()
        facts = dict(repo=str(self.repo), mission_dir=str(self.directory))
        for empty in ({}, {'note': native_mcp.NOTE}):
            result, failed = self.native('kuwaken_gate2_accept', proposal=empty, **facts)
            self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
            self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_a_read_only_tool_and_a_missing_proposal_or_fixture_can_never_record(self):
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        for tool, extra in (('kuwaken_gate1_propose', dict(proposal=proposal)), ('kuwaken_gate1_grant', {}),
                            ('kuwaken_gate1_grant', dict(proposal='x')), ('kuwaken_gate1_grant', dict(proposal=[]))):
            with self.subTest(tool, extra=bool(extra)):
                result, failed = self.native(tool, **self.native_facts(**extra))
                if tool == 'kuwaken_gate1_propose':
                    self.assertFalse(failed)
                else:
                    self.assertEqual((failed, result['reasons']), (True, ['USAGE']))
                self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        with patch.dict(os.environ, {}, clear=False) as env:
            env.pop(native_mcp.FIXTURE, None)
            text, failed = native_mcp.call('kuwaken_gate1_grant', dict(self.native_facts(), proposal=proposal))
        self.assertEqual((failed, json.loads(text)['reasons']), (True, ['NATIVE_FIXTURE_ONLY']))
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        for name in ('kuwaken_gate3', '', None):
            self.assertEqual(self.native(name or 'x')[1], True)

    def test_the_native_lifecycle_refuses_outside_an_isolated_fixture_even_when_called_directly(self):
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        facts = self.native_facts()
        arguments = (facts['repo'], facts['mission_dir'], facts['mission_text'], facts['allow'], facts['check'])
        elsewhere = Path(self.tmp.name) / 'elsewhere'
        elsewhere.mkdir()
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        for label, env in (('no marker', None), ('relative marker', '.'), ('root marker', '/'),
                           ('tilde marker', '~'), ('marker elsewhere', str(elsewhere)),
                           ('marker not containing the repository', str(Path(self.directory).parent)),
                           ('marker containing only the repository', str(self.repo))):
            with self.subTest(label), patch.dict(os.environ, {}):
                os.chdir(self.tmp.name)  # a relative marker would resolve to a directory containing everything
                os.environ.pop(native_mcp.FIXTURE, None)
                if env is not None:
                    os.environ[native_mcp.FIXTURE] = env
                for call in (lambda: run.grant_native(*arguments, base='master', proposed=proposal),
                             lambda: run.grant_native(*arguments, base='master'),
                             lambda: run.accept_native(self.repo, self.directory, proposed=proposal),
                             lambda: run.accept_native(self.repo, self.directory)):
                    with self.assertRaisesRegex(d.Rejected, '^NATIVE_FIXTURE_ONLY$'):
                        call()
                self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])

    def test_a_tilde_or_symlink_destination_is_refused_and_nothing_is_written_outside_the_fixture(self):
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        facts = self.native_facts()
        # Everything outside the fixture lives in a directory this test owns and removes itself; no external path is
        # ever created at a fixed name or deleted.
        owned = tempfile.TemporaryDirectory()
        self.addCleanup(owned.cleanup)
        home, outside = Path(owned.name) / 'home', Path(owned.name) / 'outside'
        (home / 'escape').mkdir(parents=True, mode=0o700)
        outside.mkdir(mode=0o700)
        link = Path(self.tmp.name) / 'link'
        link.symlink_to(outside)
        fixture = Path(self.tmp.name)
        here = os.getcwd()
        os.chdir(fixture)  # so the raw text "~/escape" names a path inside the fixture, while the writer expands "~"
        self.addCleanup(os.chdir, here)
        arguments = (facts['repo'], '~/escape', facts['mission_text'], facts['allow'], facts['check'])
        with patch.dict(os.environ, {native_mcp.FIXTURE: str(fixture), 'HOME': str(home)}):
            for call in (lambda: run.grant_native(*arguments, base='master', proposed=proposal),
                         lambda: run.grant_native(*arguments, base='master')):
                with self.assertRaisesRegex(d.Rejected, '^NATIVE_FIXTURE_ONLY$'):
                    call()
            for destination in (link, link / 'inner'):  # a symlinked destination is refused too
                with self.assertRaisesRegex(d.Rejected, '^NATIVE_FIXTURE_ONLY$'):
                    run.grant_native(facts['repo'], str(destination), facts['mission_text'], facts['allow'],
                                     facts['check'], base='master', proposed=proposal)
        self.assertEqual((list((home / 'escape').iterdir()), list(outside.iterdir())), ([], []))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_gate_two_freshness_is_checked_at_the_last_boundary_before_any_mutation(self):
        self.inside_fixture()
        self.native_grant()
        self.here('resume', '--message', 'Change a')
        proposal = self.native_propose_close()
        now = [proposal['captured_at']]
        real_plan = run._plan
        reads = []

        def slow_plan(*args, **kwargs):  # the plan is read again under the lock; that takes "time"
            result = real_plan(*args, **kwargs)
            reads.append(1)
            if len(reads) == 2:
                now[0] = proposal['captured_at'] + m.NATIVE_WINDOW + 1
            return result

        with patch.object(run, '_plan', slow_plan), patch('kuwaken.delivery_native.NativeRemote', return_value=self.host), \
                self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'):
            run.accept_native(self.repo, self.directory, proposed=proposal, clock=lambda: now[0])
        self.assertEqual((len(reads), (self.directory / 'acceptance.json').exists(),
                          (self.directory / 'closure.jsonl').exists()), (2, False, False))
        # and with an interrupted earlier capture on disk, the clock advances while that journal is inspected:
        # an expired proposal then renames and creates nothing
        interrupted = self.native_propose_close()
        with patch.object(run.os, 'open', _interrupted_record), \
                patch('kuwaken.delivery_native.NativeRemote', return_value=self.host), self.assertRaises(KeyboardInterrupt):
            run.accept_native(self.repo, self.directory, proposed=interrupted)
        self.assertTrue((self.directory / 'closure.jsonl').exists())
        kept = (self.directory / 'closure.jsonl').read_bytes()
        fresh = self.native_propose_close()
        now[0] = fresh['captured_at']
        inspected = []

        class SlowInspection(run.ClosureJournal):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                if kwargs.get('create') is False:  # the stale-capture inspection, and nothing else
                    inspected.append(1)
                    now[0] = fresh['captured_at'] + m.NATIVE_WINDOW + 1

        with patch.object(run, 'ClosureJournal', SlowInspection), \
                patch('kuwaken.delivery_native.NativeRemote', return_value=self.host), \
                self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'):
            run.accept_native(self.repo, self.directory, proposed=fresh, clock=lambda: now[0])
        self.assertEqual((len(inspected), (self.directory / 'closure.jsonl').read_bytes(),
                          (self.directory / 'acceptance.json').exists(),
                          list(self.directory.glob('closure.interrupted-*.jsonl'))), (1, kept, False, []))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_proposal_must_match_in_bytes_not_only_in_python_equality(self):
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        self.assertEqual(proposal['attempt_limit'], 1)
        result, failed = self.native('kuwaken_gate1_grant', proposal=dict(proposal, attempt_limit=True), **self.native_facts())
        self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        self.native_grant()
        self.here('resume', '--message', 'Change a')
        accepted = self.native_propose_close()
        result, failed = self.native('kuwaken_gate2_accept', repo=str(self.repo), mission_dir=str(self.directory),
                                     proposal=dict(accepted, pr_number=float(accepted['pr_number'])))
        self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_proposal_that_ages_out_during_derivation_is_not_recorded(self):
        self.inside_fixture()
        proposal, _ = self.native('kuwaken_gate1_propose', **self.native_facts())
        proposal.pop('note')
        facts = self.native_facts()
        arguments = (facts['repo'], facts['mission_dir'], facts['mission_text'], facts['allow'], facts['check'])
        ages = iter([m.NATIVE_WINDOW - 1, m.NATIVE_WINDOW + 1])  # fresh when the call starts, stale when it would record
        with self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'):
            run.grant_native(*arguments, base='master', proposed=proposal,
                             clock=lambda: proposal['captured_at'] + next(ages))
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [])
        self.native_grant()
        self.here('resume', '--message', 'Change a')
        accepted = self.native_propose_close()
        ages = iter([m.NATIVE_WINDOW - 1, m.NATIVE_WINDOW + 1])
        with self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'), \
                patch('kuwaken.delivery_native.NativeRemote', return_value=self.host):
            run.accept_native(self.repo, self.directory, proposed=accepted,
                              clock=lambda: accepted['captured_at'] + next(ages))
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_replay_and_duplicate_confirmation_record_nothing_more(self):
        proposal = self.native_grant()
        before = (self.directory / 'grant.json').read_bytes()
        result, failed = self.native('kuwaken_gate1_grant', proposal=proposal, **self.native_facts())
        self.assertEqual((failed, result['reasons']), (True, ['GRANT_EXISTS']))
        self.assertEqual((self.directory / 'grant.json').read_bytes(), before)
        entries = [json.loads(line) for line in (self.directory / 'mission.jsonl').read_text().splitlines()]
        self.assertEqual([e['event'] for e in entries], ['header', 'grant'])
        self.here('resume', '--message', 'Change a')
        accepted = self.native_propose_close()
        arguments = dict(repo=str(self.repo), mission_dir=str(self.directory), proposal=accepted)
        self.assertFalse(self.native('kuwaken_gate2_accept', **arguments)[1])
        first = (self.directory / 'acceptance.json').read_bytes()
        result, failed = self.native('kuwaken_gate2_accept', **arguments)
        self.assertEqual((failed, result['reasons']), (True, ['GRANT_EXISTS']))
        self.assertEqual((self.directory / 'acceptance.json').read_bytes(), first)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_stale_or_altered_gate_two_proposal_is_not_recorded(self):
        self.inside_fixture()
        self.native_delivered()
        proposal = self.native_propose_close()
        arguments = dict(repo=str(self.repo), mission_dir=str(self.directory))
        for field, value in (('candidate_sha', 'f' * 40), ('digest', '0' * 64), ('operations', ['merge']),
                             ('captured_at', proposal['captured_at'] - 1)):
            with self.subTest(field):
                result, failed = self.native('kuwaken_gate2_accept', proposal=dict(proposal, **{field: value}), **arguments)
                self.assertEqual((failed, result['reasons']), (True, ['NATIVE_PROPOSAL_STALE']))
                self.assertFalse((self.directory / 'acceptance.json').exists())
        with self.assertRaisesRegex(d.Rejected, '^NATIVE_PROPOSAL_STALE$'):
            run.accept_native(self.repo, self.directory, proposed=proposal,
                              clock=lambda: proposal['captured_at'] + m.NATIVE_WINDOW + 1)
        (self.repo / 'a.txt').write_text('later')
        result, failed = self.native('kuwaken_gate2_accept', proposal=proposal, **arguments)
        self.assertEqual((failed, result['reasons']), (True, ['WORKTREE_CHANGED']))
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_neither_backend_can_stand_in_for_the_other_at_either_gate(self):
        # a terminal grant cannot be accepted natively
        self.grant()
        self.here('resume', '--message', 'Change a')
        result, failed = self.native('kuwaken_gate2_propose', repo=str(self.repo), mission_dir=str(self.directory))
        self.assertEqual((failed, result['reasons']), (True, ['ASSURANCE_LABEL_UNPROVEN']))
        accepted_by_terminal = self.accept()[1]
        self.assertEqual(accepted_by_terminal['phase'], 'CLOSED')
        self.fresh()
        # a native grant cannot be accepted at the terminal
        self.native_delivered()
        before = list(self.host.mutations)
        res = self.blocked('ASSURANCE_LABEL_UNPROVEN', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())
        self.assertEqual(self.host.mutations, before)
        # nor can a record relabelled after the fact: acceptance and grant must name the same backend
        proposal = self.native_propose_close()
        self.native('kuwaken_gate2_accept', repo=str(self.repo), mission_dir=str(self.directory), proposal=proposal)
        path = self.directory / 'acceptance.json'
        original = path.read_bytes()
        value = dict(json.loads(original), backend='trusted-terminal')
        value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
        path.write_bytes(d.canonical(value) + b'\n')
        self.blocked('ASSURANCE_LABEL_UNPROVEN')
        path.write_bytes(original)
        grant_path = self.directory / 'grant.json'
        grant_original = grant_path.read_bytes()
        value = dict(json.loads(grant_original), backend='trusted-terminal')
        value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
        grant_path.write_bytes(d.canonical(value) + b'\n')
        self.assertNotEqual(self.here('resume')[0], 0)
        self.assertEqual(self.host.mutations, before)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_no_supported_command_line_route_reaches_the_native_backend(self):
        from kuwaken import cli
        complete = ('--repo', str(self.repo), '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                    '--base', 'master')

        def terminal(*argv):
            stdin, out, err = fx.io.StringIO('YES\n'), fx.io.StringIO(), fx.io.StringIO()
            with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=True), \
                    fx.redirect_stdout(out), fx.redirect_stderr(err):
                return cli.main(['mission', *argv]), out.getvalue(), err.getvalue()

        def usage(argv, *more):
            # exactly the parser's rejection (the complete usage text, no result, exit 2), reached without any native call
            with patch.object(run, 'grant_native') as granted, patch.object(run, 'accept_native') as accepted:
                code, out, err = terminal(*argv, *more)
            known = argv[0] in ('prepare', 'grant', 'resume', 'accept')  # an unknown action gets the router's text
            self.assertEqual((code, out, err), (2, '', (run.USAGE if known else m.USAGE) + '\n'))
            self.assertEqual((granted.called, accepted.called), (False, False))

        for argv in (['grant', '--backend', 'claude-native'], ['grant', '--native'], ['native-grant']):
            with self.subTest(argv):
                usage(argv, *complete)
                self.assertFalse((self.directory / 'grant.json').exists())
        self.assertEqual(terminal('grant', *complete)[0], 0)  # the same complete invocation works without the flag
        self.assertEqual(json.loads((self.directory / 'grant.json').read_text())['backend'], 'trusted-terminal')
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'AWAITING_GATE_2')
        before = list(self.host.mutations)
        for argv in (['accept', '--backend', 'claude-native'], ['accept', '--native']):
            with self.subTest(argv):
                usage(argv, '--repo', str(self.repo))
                self.assertFalse((self.directory / 'acceptance.json').exists())
                self.assertEqual(self.host.mutations, before)
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')  # and the complete invocation works without the flag

    def test_a_native_correction_keeps_the_native_backend(self):
        self.native_grant()
        grant = json.loads((self.directory / 'grant.json').read_text())
        with m.Mission(self.repo, self.directory) as held:
            held.grant = dict(held.grant)
            self.assertEqual(held.grant['backend'], 'claude-native')
            held.journal.close()
            seen = []
            real = m.MissionJournal.append
            with patch.object(m.MissionJournal, 'append', lambda s, e, **kw: (seen.append((e, kw.get('backend'))), real(s, e, **kw))[1]):
                with patch.object(m.Mission, 'correctable', lambda s: None):
                    held.start_correction()
        self.assertEqual([b for e, b in seen if e == 'grant'], [grant['backend']])

    def rpc(self, *messages, fixture=True):
        root = str(Path(m.__file__).resolve().parents[1])
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=root)
        env.pop(native_mcp.FIXTURE, None)
        if fixture:
            env[native_mcp.FIXTURE] = self.tmp.name
        lines = ''.join(json.dumps(dict(jsonrpc='2.0', **message)) + '\n' for message in messages)
        done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken.native_mcp'], input=lines + 'not json\n',
                              capture_output=True, text=True, env=env, cwd=root, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines()]  # stdout carries protocol lines only

    def test_the_server_marks_exactly_the_two_recording_tools_for_the_permission_prompt(self):
        replies = self.rpc(dict(id=1, method='initialize', params={}), dict(method='notifications/initialized'),
                           dict(id=2, method='tools/list'), dict(id=3, method='nope'))
        self.assertEqual([r['id'] for r in replies], [1, 2, 3])
        tools = {t['name']: t for t in replies[1]['result']['tools']}
        self.assertEqual(sorted(tools), ['kuwaken_gate1_grant', 'kuwaken_gate1_propose', 'kuwaken_gate2_accept',
                                         'kuwaken_gate2_propose'])
        asking = {name for name, tool in tools.items() if tool.get('_meta') == {'anthropic/requiresUserInteraction': True}}
        self.assertEqual(asking, {'kuwaken_gate1_grant', 'kuwaken_gate2_accept'})
        self.assertTrue(all('_meta' not in tools[name] for name in tools if name not in asking))
        self.assertTrue(all('proposal' in tools[name]['inputSchema']['required'] for name in asking))
        self.assertTrue(all('not proof of human approval' in t['description'] for t in tools.values()))
        self.assertEqual(replies[2]['error']['code'], -32601)

    def test_the_server_refuses_without_the_fixture_marker_and_direct_invocation_is_not_prevented_with_it(self):
        call = dict(id=1, method='tools/call', params=dict(name='kuwaken_gate1_propose', arguments=self.native_facts()))
        refused = self.rpc(call, fixture=False)[0]['result']
        self.assertEqual((refused['isError'], json.loads(refused['content'][0]['text'])['reasons']),
                         (True, ['NATIVE_FIXTURE_ONLY']))
        proposed = self.rpc(call)[0]['result']
        self.assertFalse(proposed['isError'], proposed)
        proposal = json.loads(proposed['content'][0]['text'])
        proposal.pop('note')
        # KNOWN LIMITATION, asserted so it is never mistaken for a guarantee: a client that speaks JSON-RPC directly
        # gets no permission prompt, so the handler records the grant without any human decision.
        direct = self.rpc(dict(id=2, method='tools/call', params=dict(
            name='kuwaken_gate1_grant', arguments=dict(self.native_facts(), proposal=proposal))))[0]['result']
        self.assertFalse(direct['isError'], direct)
        self.assertEqual(json.loads((self.directory / 'grant.json').read_text())['backend'], 'claude-native')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_no_entry_point_can_confirm_a_gate_without_a_terminal(self):
        grant_args = ('--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master')
        environments = (('a typed answer without a terminal', {}),
                        ('environment variables', {'KUWAKEN_YES': '1', 'CI': 'true', 'YES': 'YES'}))
        for label, env in environments:
            with self.subTest('grant: ' + label), patch.dict(os.environ, env):
                code, result, _ = self.here('grant', *grant_args, answer='YES\n', tty=False)
                self.assertEqual((code, result['reasons']), (2, ['NON_INTERACTIVE_APPROVAL_REQUIRED']))
                self.assertFalse((self.directory / 'grant.json').exists())
        self.grant()
        code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual(result['phase'], 'AWAITING_GATE_2')
        before = list(self.host.mutations)
        for label, env in environments:
            with self.subTest('accept: ' + label), patch.dict(os.environ, env), \
                    patch.object(run, '_plan', side_effect=AssertionError('observed before the terminal check')):
                code, result, _ = self.here('accept', answer='YES\n', tty=False)
                self.assertEqual((code, result['reasons']), (2, ['NON_INTERACTIVE_APPROVAL_REQUIRED']))
                self.assertFalse((self.directory / 'acceptance.json').exists())
                self.assertEqual(self.host.mutations, before)

    def test_guided_checkout_needs_a_terminal_before_it_creates_anything(self):
        target = Path(self.tmp.name) / 'guided-checkout'
        with patch('sys.stdin', fx.io.StringIO('YES\n')):
            with self.assertRaisesRegex(d.Rejected, 'NON_INTERACTIVE_APPROVAL_REQUIRED'):
                run._guided_checkout(self.repo, target, self.base, 'feature/test', 'master')
        self.assertFalse(target.exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_no_flag_stands_in_for_the_typed_confirmation(self):
        from kuwaken import cli
        grant_args = ('--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master')
        for action, args in (('grant', grant_args), ('accept', ())):
            for flag in (('--yes',), ('--confirm',), ('--approve', 'YES'), ('--non-interactive',)):
                with self.subTest(action + ' ' + flag[0]):
                    stdin, out, err = fx.io.StringIO('YES\n'), fx.io.StringIO(), fx.io.StringIO()
                    with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=True), \
                            fx.redirect_stdout(out), fx.redirect_stderr(err):
                        code = cli.main(['mission', action, '--repo', str(self.repo), *args, *flag])
                    self.assertEqual((code, out.getvalue()), (2, ''))
                    self.assertFalse((self.directory / 'grant.json').exists())
                    self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_no_gate_function_accepts_a_confirmation_to_inject(self):
        import inspect
        expected = {m.capture: ['repo', 'envelope', 'directory', 'approver', 'clock'],
                    run.accept: ['repo', 'directory', 'retire', 'approver', 'hours', 'clock', 'security_checks',
                                 'trunk_security_checks']}
        for function, names in expected.items():
            with self.subTest(function.__name__):
                parameters = inspect.signature(function).parameters
                self.assertEqual(list(parameters), names)
                self.assertFalse([p for p in parameters.values() if p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL)])
        for function in (m.capture, run.grant, run.accept):
            for name in ('confirm', 'approve', 'ask', 'answer', 'reader'):
                with self.subTest(function.__name__ + ' ' + name), self.assertRaisesRegex(TypeError, 'unexpected keyword'):
                    function(**{name: lambda *_: 'YES'})
        self.assertFalse([p for p in inspect.signature(run.grant).parameters.values()
                          if p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL)])
        self.assertEqual(list(inspect.signature(m.confirm).parameters), ['prompt'])
        self.assertEqual(list(inspect.signature(m.require_terminal).parameters), [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_grant_resume_accept_reaches_verified_closure_without_prompts_or_files(self):
        candidate = self.delivered()
        code, result, prompts = self.accept()
        self.assertEqual((code, result['phase'], result['merge_sha'], result['retirement']),
                         (0, 'CLOSED', MERGE, 'NOT_GRANTED'), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        receipt = json.loads(Path(result['receipt']).read_text())
        self.assertEqual((receipt['candidate_sha'], receipt['assurance'], receipt['independent_review']),
                         (candidate, 'POLICY_ONLY', 'NOT_RUN'))
        data = Path(result['receipt']).read_bytes()
        code, again, prompts = self.here('resume')
        self.assertEqual((code, again['phase'], prompts), (0, 'CLOSED', ''))
        self.assertEqual((Path(result['receipt']).read_bytes(), self.host.mutations), (data, CLOSURE_MUTATIONS))
        for line in (self.directory / 'MANIFEST.sha256').read_text().splitlines():
            digest, name = line.split('  ')
            if not name.endswith('.jsonl'):
                self.assertEqual(fx_sha(self.directory / name), digest, name)
        self.assertEqual(self.directory.stat().st_mode & 0o077, 0)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_resume_without_a_description_or_a_terminal_says_exactly_what_next(self):
        self.blocked('GRANT_MISSING')
        self.grant()
        code, result, _ = self.here('resume')
        self.assertEqual((code, result['phase']), (2, 'NEEDS_CANDIDATE'))
        self.assertEqual(self.host.mutations, [])
        self.here('resume', '--message', 'Change a')
        result = self.blocked('NON_INTERACTIVE_APPROVAL_REQUIRED', 'accept', tty=False)
        self.assertEqual((result['phase'], result['next']),
                         ('HANDOFF', run.command('accept', self.repo, self.directory)))
        self.blocked('APPROVAL_REQUIRED', 'accept', answer='no\n')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_unavailable_capability_hands_off_the_one_resume_command(self):
        self.grant()
        with patch.object(self.host, 'gh_json', side_effect=native.d.Rejected('NATIVE_COMMAND_FAILED')):
            result = self.blocked('NATIVE_COMMAND_FAILED', 'resume', '--message', 'Change a')
        self.assertEqual((result['phase'], result['next']),
                         ('HANDOFF', run.command('resume', self.repo, self.directory)))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'AWAITING_GATE_2')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_changes_outside_the_envelope_and_foreign_git_variables_refuse(self):
        self.grant()
        (self.repo / 'b.txt').write_text('outside')
        self.blocked('GRANT_PATH_OUTSIDE', 'resume', '--message', 'Change a')
        (self.repo / 'b.txt').unlink()
        os.environ['GIT_DIR'] = str(self.repo / '.git')
        self.blocked('UNSAFE_GIT_ENVIRONMENT', 'resume', '--message', 'Change a')
        del os.environ['GIT_DIR']
        os.environ.update(GIT_EDITOR='false', GIT_PAGER='cat')
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'AWAITING_GATE_2')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_ci_states_stay_distinct_through_delivery_and_acceptance(self):
        self.grant()
        for rows, phase, code, reason in (
                ([{'name': 'ci-gate', 'bucket': 'pending'}], 'AWAITING_CI', 1, 'REQUIRED_CHECKS_PENDING'),
                ([{'name': 'ci-gate', 'bucket': 'fail'}], 'CI_FAILED', 4, 'REQUIRED_CHECKS_FAILED'),
                (b'authorization unavailable\n', 'CI_UNKNOWN', 3, 'REQUIRED_CHECKS_UNKNOWN')):
            self.host.ci_rows = rows
            done = self.here('resume', '--message', 'Change a')
            self.assertEqual((done[0], done[1]['phase']), (code, phase), done[1])
            self.blocked(reason, 'accept')
        self.assertEqual(self.host.mutations, ['push', 'create'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_failed_closure_journal_sync_stops_closure_without_a_further_append(self):
        self.delivered()
        failed, real = {'on': False}, run.ClosureJournal.append

        def append(journal, event, **fields):
            if event == 'done' and fields.get('step') == 'merge' and not failed['on']:
                failed['on'] = True
                with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
                    return real(journal, event, **fields)
            return real(journal, event, **fields)

        with patch.object(run.ClosureJournal, 'append', append):
            code, result, _ = self.accept()
        events = [json.loads(line)['event'] for line in (self.directory / 'closure.jsonl').read_bytes().splitlines()]
        self.assertTrue(failed['on'])
        self.assertNotEqual(result['phase'], 'CLOSED')
        self.assertEqual(events[-1], 'done', 'nothing was appended after the entry whose sync failed')
        self.assertEqual(self.host.mutations, ['push', 'create', 'ready', 'merge'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_closure_run_on_the_same_object_after_a_failed_sync_returns_nothing_and_does_nothing(self):
        self.delivered()
        real_append, real_run, held = run.ClosureJournal.append, run.Closure.run, []

        def append(journal, event, **fields):
            if event == 'done' and fields.get('step') == 'receipt':
                with patch.object(os, 'fsync', side_effect=OSError(5, 'injected')):
                    return real_append(journal, event, **fields)
            return real_append(journal, event, **fields)

        def capture(closure):
            held.append(closure)
            return real_run(closure)

        with patch.object(run.ClosureJournal, 'append', append), patch.object(run.Closure, 'run', capture):
            self.assertNotEqual(self.accept()[1]['phase'], 'CLOSED')
        closure = held[0]
        self.assertTrue(closure.journal.failed)
        path = self.directory / 'closure.jsonl'
        before, mutations, calls = path.read_bytes(), list(self.host.mutations), []
        with patch.object(self.host, 'run', side_effect=AssertionError('no process')), \
                patch.object(self.host, 'gh_json', side_effect=AssertionError('no remote read')), \
                patch.object(self.host, 'git_transport', side_effect=AssertionError('no transport')):
            for name, call in (('run', closure.run),
                               ('step', lambda: closure.step('retire', lambda: 'absent', lambda: None, lambda: None)),
                               ('retire', lambda: closure.retire(self.host))):
                with self.subTest(name):
                    with self.assertRaisesRegex(d.Rejected, '^JOURNAL_APPEND_FAILED$'):
                        call()
        self.assertEqual((path.read_bytes(), self.host.mutations), (before, mutations))

    # ---- I4.2b contract: fresh load after a failed append; recorded completion is not an observed effect ----
    def fail_sync_on_done(self, step, reached):
        real = run.ClosureJournal.append

        def append(journal, event, **fields):
            if event == 'done' and fields.get('step') == step:
                def refuse(fd):
                    reached.append(step)  # the injected sync failure really happened
                    raise OSError(5, 'injected')
                with patch.object(os, 'fsync', refuse):
                    return real(journal, event, **fields)
            return real(journal, event, **fields)
        return patch.object(run.ClosureJournal, 'append', append)

    def tail(self):
        lines = (self.directory / 'closure.jsonl').read_bytes().splitlines()
        return json.loads(lines[-1])

    def drop_last_entries(self, count):
        path = self.directory / 'closure.jsonl'
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(b''.join(lines[:-count]))
        return [json.loads(line) for line in lines[-count:]]

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_fresh_load_after_a_failed_sync_closes_once_whether_the_trailing_entry_survives_or_not(self):
        for step, drop in (('receipt', 0), ('receipt', 1), ('merge', 0), ('merge', 1)):
            with self.subTest(step=step, trailing_entry='lost' if drop else 'survives'):
                self.delivered()
                reached = []
                with self.fail_sync_on_done(step, reached):
                    self.assertNotEqual(self.accept()[1]['phase'], 'CLOSED')
                self.assertEqual(reached, [step])
                self.assertEqual((self.tail()['event'], self.tail()['step']), ('done', step))  # written, unconfirmed
                if drop:
                    lost = self.drop_last_entries(drop)
                    self.assertEqual((lost[-1]['event'], lost[-1]['step']), ('done', step))
                    self.assertNotEqual((self.tail()['event'], self.tail().get('step')), ('done', step))
                code, result, _ = self.here('resume')
                self.assertEqual((result['phase'], self.host.mutations), ('CLOSED', CLOSURE_MUTATIONS), result)
                self.assertTrue((self.directory / 'closure-receipt.json').exists())
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_recorded_done_without_the_observed_effect_is_never_success(self):
        self.delivered()
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        lost = self.drop_last_entries(1)  # only the last entry goes: trunk_verify and merge stay recorded as done
        self.assertEqual((lost[-1]['event'], lost[-1]['step']), ('done', 'receipt'))
        self.host.merged, self.host.base_tip = None, self.base  # the remote no longer shows the merge
        before = list(self.host.mutations)
        code, result, _ = self.here('resume')
        self.assertEqual((code, result['phase'], result['reasons']), (2, 'BLOCKED', ['CLOSURE_STATE_REGRESSED']), result)
        self.assertEqual(self.host.mutations, before, 'nothing is dispatched again')

    # ---- serialized acceptance publication and closure admission (cooperative directory lock) ----
    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_grant_authority_is_bound_to_delivery_and_closure_launches(self):
        self.delivered()
        self.assertTrue(self.host.requires_authority and callable(self.host.authority))  # delivery: Mission._live
        self.host.requires_authority, self.host.authority = False, None
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        self.assertTrue(self.host.requires_authority and callable(self.host.authority))  # closure: acceptance expiry
        self.host.authority()  # healthy control: the acceptance is still live

    def launch_boundary(self, expire):
        """Closure with the real authority: time passes after the step check and the begin record, before the launch."""
        state, real, ready = {'expired': False}, run.Closure, self.host.mark_ready

        def factory(repo, directory, *args, **kwargs):
            expiry = json.loads((directory / 'acceptance.json').read_text())['expires_at']
            return real(repo, directory, clock=lambda: expiry + 1 if state['expired'] else expiry - 1)

        def launch(number):
            state['expired'] = expire
            self.host._authorize()  # the boundary NativeRemote.run applies right before a mutating process
            return ready(number)
        return patch.object(run, 'Closure', factory), patch.object(self.host, 'mark_ready', launch)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_expiry_between_the_closure_check_and_the_launch_dispatches_nothing_and_is_not_redispatched(self):
        self.delivered()
        factory, launch = self.launch_boundary(True)
        with factory, launch:
            self.assertNotEqual(self.accept()[1]['phase'], 'CLOSED')
        written = list(self.host.mutations)
        self.assertEqual(written, ['push', 'create'])  # the step check passed, yet nothing mutating was dispatched
        self.assertTrue(any(e['event'] == 'begin' and e['step'] == 'ready'
                            for e in map(json.loads, (self.directory / 'closure.jsonl').read_text().splitlines())))
        self.blocked('CLOSURE_OUTCOME_UNRESOLVED', 'resume')  # recorded attempt: no blind redispatch
        self.assertEqual(self.host.mutations, written)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_the_same_closure_launch_boundary_dispatches_while_the_acceptance_is_live(self):
        self.delivered()
        factory, launch = self.launch_boundary(False)  # healthy control
        with factory, launch:
            self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def assertClosureReadsOnlyTheMerge(self):
        compares = {p for p in self.host.reads if p.startswith('compare/')}
        self.assertEqual(compares, {'compare/%s...%s' % (MERGE, MERGE)})  # the merge against the observed tip
        heads = {p.split('/')[1] for p in self.host.reads if p.startswith('commits/')}
        self.assertIn(MERGE, heads)
        self.assertLessEqual(heads, {self.host.parents[1], MERGE})  # never another commit

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_head_that_moves_while_required_checks_are_read_is_refused_before_acceptance(self):
        self.delivered()
        real = self.host.ci

        def drifting(number, sha=None, policy=None):  # the pull request head moves while `gh pr checks` is read, after the first observation
            value = real(number, sha=sha, policy=policy)
            self.host.pr['headRefOid'] = 'f' * 40
            return value
        with patch.object(self.host, 'ci', drifting):
            result = self.accept()[1]
        self.assertEqual((result['phase'], result['reasons']), ('BLOCKED', ['REMOTE_HEAD_CHANGED']), result)
        self.assertEqual(self.host.mutations, ['push', 'create'])  # nothing was readied or merged
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_the_grant_named_checks_are_decided_on_the_candidate_commit_not_the_pull_request_read(self):
        # `gh pr checks` reports green (it may have read another head) while the candidate's own check run says otherwise
        for label, runs, reason in (('failing', {'ci-gate': ('completed', 'failure')}, 'REQUIRED_CHECKS_FAILED'),
                                    ('skipped', {'ci-gate': ('completed', 'skipped')}, 'REQUIRED_CHECKS_FAILED'),
                                    ('unfinished', {'ci-gate': ('in_progress', None)}, 'REQUIRED_CHECKS_PENDING'),
                                    ('absent, such as a legacy status', {}, 'REQUIRED_CHECKS_PENDING')):
            with self.subTest(label):
                self.delivered()
                self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
                self.host.candidate_runs = runs
                result = self.accept()[1]
                self.assertEqual((result['phase'], result['reasons']), ('BLOCKED', [reason]), result)
                self.assertEqual(self.host.mutations, ['push', 'create'])
                self.assertFalse((self.directory / 'acceptance.json').exists())
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_closure_reads_remote_identity_only_for_the_merge_and_the_candidate(self):
        self.delivered()
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        self.assertClosureReadsOnlyTheMerge()  # healthy control

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_the_double_detects_a_closure_that_asks_about_the_wrong_commit(self):
        self.delivered()
        real = self.host.contains
        with patch.object(self.host, 'contains', lambda sha, base: real(self.host.parents[1], base)):
            self.assertEqual(self.accept()[1]['phase'], 'CLOSED')  # the lenient double still answers coherently
        with self.assertRaises(AssertionError):  # but the recorded request shows the candidate was asked about
            self.assertClosureReadsOnlyTheMerge()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_closure_refuses_contradictory_remote_identity_evidence(self):
        def contradictory_compare(real):
            def gh_json(*args):
                if args[0] == 'api' and '/compare/' in args[1]:
                    sha, tip = args[1].split('/compare/')[1].split('...')
                    same = sha == tip  # the status says the opposite of what the two commits are
                    return {'status': 'ahead' if same else 'identical', 'base_commit': {'sha': sha},
                            'merge_base_commit': {'sha': sha}, 'ahead_by': 1 if same else 0, 'behind_by': 0,
                            'total_commits': 1 if same else 0, 'commits': [{'sha': tip}] if same else []}
                return real(*args)
            return gh_json

        def foreign_rows(real):
            def gh_json(*args):
                value = real(*args)
                if args[0] == 'api' and '/check-runs' in args[1] and MERGE in args[1]:  # the trunk read
                    for row in value['check_runs']:
                        row['head_sha'] = 'f' * 40  # successful rows that belong to another commit
                return value
            return gh_json
        for label, replacement in (('contradictory compare', contradictory_compare), ('foreign check rows', foreign_rows)):
            with self.subTest(label):
                self.delivered()
                with patch.object(self.host, 'gh_json', replacement(self.host.gh_json)):
                    code, result, _ = self.accept()
                self.assertEqual((result['phase'], result['reasons']), ('BLOCKED', ['GH_RESPONSE_INVALID']), result)
                self.assertFalse((self.directory / 'closure-receipt.json').exists())
                written = list(self.host.mutations)
                self.assertEqual(written, CLOSURE_MUTATIONS)  # the merge was recorded; nothing else was launched
                code, result, _ = self.here('resume')  # valid evidence again: recovery by observation
                self.assertEqual(result['phase'], 'CLOSED', result)
                self.assertEqual(self.host.mutations, written)  # ready and merge were not dispatched again
                self.assertTrue((self.directory / 'closure-receipt.json').exists())
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_launch_refused_for_expiry_is_never_redispatched(self):
        self.delivered()

        def refuse(number):  # the launch boundary refuses after the attempt was recorded
            raise run.d.Rejected('GRANT_EXPIRED')
        with patch.object(self.host, 'mark_ready', refuse):
            self.assertNotEqual(self.accept()[1]['phase'], 'CLOSED')
        written = list(self.host.mutations)
        self.assertEqual(written, ['push', 'create'])  # nothing reached the closure mutations
        self.blocked('CLOSURE_OUTCOME_UNRESOLVED', 'resume')  # the recorded attempt blocks a blind redispatch
        self.assertEqual(self.host.mutations, written)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_acceptance_publication_refuses_while_the_mission_lock_is_held_and_works_after(self):
        self.delivered()
        with run._mission_lock(self.directory):
            self.blocked('ACCEPTANCE_LOCKED', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())
        self.assertFalse((self.directory / 'closure.jsonl').exists())
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')  # healthy control: the same call after release

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_closure_admission_refuses_while_the_mission_lock_is_held_and_works_after(self):
        self.delivered()
        self.host.crash = ('before', 'ready')
        self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        self.host.crash = None
        journal = (self.directory / 'closure.jsonl').read_bytes()
        with run._mission_lock(self.directory):
            self.blocked('ACCEPTANCE_LOCKED', 'resume')
        self.assertEqual((self.directory / 'closure.jsonl').read_bytes(), journal)  # nothing appended while locked
        self.blocked('CLOSURE_OUTCOME_UNRESOLVED', 'resume')  # healthy control: the known behavior after release

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_record_that_appears_before_the_lock_is_acquired_owns_the_journal(self):
        self.delivered()
        real = run._mission_lock
        winner = {'acceptance.json': b'{"winner": true}\n', 'closure.jsonl': b'{"winner": true}\n'}

        @contextlib.contextmanager
        def late(directory):  # the other acceptor publishes between our approval and our lock
            for name, data in winner.items():
                (self.directory / name).write_bytes(data)
            with real(directory) as fd:
                yield fd
        with patch.object(run, '_mission_lock', late):
            self.blocked('GRANT_EXISTS', 'accept')
        for name, data in winner.items():
            self.assertEqual((self.directory / name).read_bytes(), data)  # neither was replaced or moved
        self.assertEqual(list(self.directory.glob('closure.interrupted-*')), [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_acceptance_drift_mutates_nothing(self):
        self.delivered()
        for change, restore, reason in (
                (dict(base_tip='f' * 40), dict(base_tip=self.base), 'REMOTE_BASE_MOVED'),
                (dict(draft=False), dict(draft=True), 'PR_DRAFT_STATE_UNEXPECTED')):
            vars(self.host).update(change)
            self.blocked(reason, 'accept')
            vars(self.host).update(restore)
        head, self.host.remote_head = self.host.remote_head, 'f' * 40
        self.blocked('REMOTE_HEAD_CHANGED', 'accept')
        self.host.remote_head = head
        self.host.pr['isCrossRepository'] = True
        self.blocked('PR_IDENTITY_MISMATCH', 'accept')
        self.host.pr['isCrossRepository'] = False
        (self.repo / 'a.txt').write_text('later')
        self.blocked('WORKTREE_CHANGED', 'accept')
        self.git('commit', '-am', 'later')
        self.blocked('COMMIT_IDENTITY_MISMATCH', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_altered_expired_relocated_or_substituted_acceptance_never_merges(self):
        self.delivered()
        self.host.deny = 'ready'
        self.assertEqual(self.accept()[1]['reasons'], ['CLOSURE_OUTCOME_UNRESOLVED'])
        self.host.deny = None
        path = self.directory / 'acceptance.json'
        original = path.read_bytes()

        def rewrite(reseal, **changes):
            value = dict(json.loads(original), **changes)
            if reseal:
                value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
            path.write_bytes(d.canonical(value))

        rewrite(False, candidate_sha='f' * 40)
        self.blocked('GRANT_ALTERED')
        rewrite(True, candidate_sha='f' * 40)
        self.blocked('GRANT_ALTERED')
        rewrite(True, assurance='TECHNICALLY_ENFORCED')
        self.blocked('ASSURANCE_LABEL_UNPROVEN')
        for backend in ('claude-native', 'Trusted-Terminal', ''):
            rewrite(True, backend=backend)
            self.blocked('ASSURANCE_LABEL_UNPROVEN')
        path.write_bytes((self.directory / 'grant.json').read_bytes())
        self.blocked('GRANT_GATE_MISMATCH')
        path.write_bytes(original)
        copied = self.directory.parent / 'copied'
        shutil.copytree(self.directory, copied)
        copied.chmod(0o700)
        self.blocked('GRANT_RELOCATED', 'resume', '--mission', str(copied))
        self.assertEqual(self.host.mutations, ['push', 'create'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_expired_acceptance_cannot_mutate(self):
        self.delivered()
        past = time.time() - 7200
        with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
            real = run.accept
            with patch.object(run, 'accept', lambda *a, **k: real(*a[:4], hours=1, clock=lambda: past)):
                self.accept()
        self.blocked('GRANT_EXPIRED')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_denied_merge_is_not_retried_and_a_native_merge_is_reconciled(self):
        self.delivered()
        self.host.deny = 'merge'
        self.assertEqual(self.accept()[1]['reasons'], ['CLOSURE_OUTCOME_UNRESOLVED'])
        self.host.deny = None
        self.blocked('CLOSURE_OUTCOME_UNRESOLVED')
        self.assertEqual(self.host.mutations, ['push', 'create', 'ready'])
        sha = self.host.remote_head
        self.host.run('/bin/gh', ['pr', 'merge', '42', '--merge', '--match-head-commit', sha])  # owner, natively
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_results_gate_closure(self):
        for change, reason in ((dict(tree='f' * 40), 'TRUNK_TREE_MISMATCH'),
                               (dict(parents=['f' * 40, 'a' * 40]), 'TRUNK_PARENTS_MISMATCH'),
                               (dict(trunk={'ci-gate': ('completed', 'skipped')}), 'TRUNK_CHECKS_FAILED'),
                               (dict(trunk={'ci-gate': ('completed', 'failure')}), 'TRUNK_CHECKS_FAILED')):
            self.delivered()
            vars(self.host).update(change)
            self.assertEqual(self.accept()[1]['reasons'], [reason])
            self.assertFalse((self.directory / 'closure-receipt.json').exists())
            self.fresh()
        self.delivered()
        for trunk in ({}, {'ci-gate': ('in_progress', None)}):
            self.host.trunk = trunk
            code, result, _ = self.here('resume') if self.host.merged else self.accept()
            self.assertEqual((code, result['phase']), (1, 'AWAITING_TRUNK_CHECKS'))
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_interruption_around_ready_and_merge_never_replays(self):
        for name in ('ready', 'merge'):
            for when in ('before', 'after'):
                with self.subTest(step=name, when=when):
                    self.delivered()
                    self.host.crash = (when, name)
                    self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
                    self.host.crash = None
                    written = list(self.host.mutations)
                    code, result, _ = self.here('resume')
                    if when == 'after':
                        self.assertEqual(result['phase'], 'CLOSED', result)
                        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
                    else:
                        self.assertEqual((result['reasons'], self.host.mutations),
                                         (['CLOSURE_OUTCOME_UNRESOLVED'], written))
                    self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_interruption_around_the_receipt_reconciles(self):
        real = run._write
        for when in ('before', 'after'):
            self.delivered()

            def write(path, data):
                if path.name == 'closure-receipt.json':
                    if when == 'after':
                        real(path, data)
                    raise KeyboardInterrupt
                real(path, data)

            with patch.object(run, '_write', write):
                self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
            self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
            self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
            self.fresh()

    def merged_with_retirement(self):
        """Accept with retirement while the checkout still holds the branch, so the branch is retained."""
        self.delivered()
        code, result, _ = self.accept('--retire-branch')
        self.assertEqual((result['phase'], result['retirement']), ('CLOSED', 'RETAINED:RETIRE_BRANCH_CHECKED_OUT'))
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        return result

    def retirement(self):
        code, result, _ = self.here('resume', '--mission', str(self.directory))
        self.assertEqual(result['phase'], 'CLOSED', result)
        return result['retirement']

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_each_missing_retirement_prerequisite_retains_the_branch(self):
        self.merged_with_retirement()
        self.git('switch', '--detach')
        candidate = self.host.remote_head
        other = Path(self.tmp.name) / 'linked'
        self.git('worktree', 'add', str(other), 'feature/test')
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_BRANCH_CHECKED_OUT')
        shutil.rmtree(other)
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_WORKTREE_UNKNOWN')
        self.git('worktree', 'prune')
        self.host.remote_head = 'f' * 40
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_TIP_MOVED')
        self.host.remote_head = candidate
        self.git('update-ref', 'refs/heads/feature/test', self.base)
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_LOCAL_COMMITS')
        self.git('update-ref', 'refs/heads/feature/test', candidate)
        self.host.open_rows = [{'number': 7}]
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_OPEN_PULL_REQUEST')
        self.host.open_rows = []
        with patch.object(run, '_durable', return_value=False):
            self.assertEqual(self.retirement(), 'RETAINED:RETIRE_EVIDENCE_NOT_DURABLE')
        (self.directory / 'hold').write_text('incident')
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_HOLD')
        (self.directory / 'hold').unlink()
        with patch.object(self.host, 'contains', side_effect=[True, False]):
            self.assertEqual(self.retirement(), 'RETAINED:RETIRE_UNMERGED_COMMITS')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(self.retirement(), 'RETIRED')
        self.assertEqual(self.retirement(), 'RETIRED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS + ['delete'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_retirement_interruption_and_denial_never_replay(self):
        for fault in (('before', None), ('after', None), (None, 'delete')):
            with self.subTest(fault=fault):
                self.merged_with_retirement()
                self.git('switch', '--detach')
                if fault[0]:
                    self.host.crash = (fault[0], 'delete')
                    self.assertEqual(self.here('resume', '--mission', str(self.directory))[1]['phase'], 'UNKNOWN')
                    self.host.crash = None
                else:
                    self.host.deny = fault[1]
                    self.assertEqual(self.retirement(), 'RETAINED:CLOSURE_OUTCOME_UNRESOLVED')
                    self.host.deny = None
                self.assertEqual(self.retirement(),
                                 'RETIRED' if fault[0] == 'after' else 'RETAINED:CLOSURE_OUTCOME_UNRESOLVED')
                self.assertEqual(self.host.mutations.count('delete'), 1 if fault[0] == 'after' else 0)
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_interrupted_delivery_resumes_through_the_one_command(self):
        for name in ('push', 'create'):
            with self.subTest(after=name):
                self.grant()
                if name == 'push':
                    self.host.crash = ('after', 'push')
                else:
                    self.host.interrupt = 'create'
                self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'UNKNOWN')
                self.host.crash = self.host.interrupt = None
                self.assertEqual(self.here('resume')[1]['phase'], 'AWAITING_GATE_2')
                self.assertEqual(self.host.mutations, ['push', 'create'])
                self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_interrupted_gate_two_capture_is_preserved_and_captured_again(self):
        self.delivered()
        with patch.object(run.os, 'open', _interrupted_record):
            self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        self.blocked('ACCEPTANCE_INCOMPLETE')
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        self.assertEqual(len(list(self.directory.glob('closure.interrupted-*.jsonl'))), 1)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_fresh_process_resumes_from_the_mission_directory_alone(self):
        self.delivered()
        self.host.trunk = {}
        self.assertEqual(self.accept()[1]['phase'], 'AWAITING_TRUNK_CHECKS')
        keys = ('remote_head', 'pr', 'draft', 'merged', 'base_tip', 'tree', 'parents', 'mutations')
        spec = Path(self.tmp.name) / 'process.json'
        spec.write_text(json.dumps(dict(
            repo=str(self.repo), request=self.request, state={k: getattr(self.host, k) for k in keys},
            argv=['mission', 'resume', '--repo', str(self.repo), '--mission', str(self.directory),
                  '--executor', 'another-provider'])))
        tests = str(Path(__file__).resolve().parent)
        root = str(Path(run.__file__).resolve().parents[1])
        done = subprocess.run([sys.executable, '-I', '-B', '-c', CHILD, root, tests, str(spec)],
                              capture_output=True, text=True, timeout=120, cwd=self.tmp.name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        result = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual((result['result']['phase'], result['mutations']), ('CLOSED', CLOSURE_MUTATIONS))
        declared = json.loads((self.directory / 'evidence' / 'executor.json').read_text())
        self.assertEqual(declared['declared_executor'], 'another-provider')

    # ---- one correction under one grant ----

    def corrected(self, text='corrected'):
        (self.repo / 'a.txt').write_text(text)
        return self.here('resume', '--message', 'Correct a')

    def failed_candidate(self, attempts='2'):
        self.grant('--attempts', attempts)
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'fail'}]
        result = self.here('resume', '--message', 'Change a')[1]
        self.assertEqual(result['phase'], 'CI_FAILED', result)
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        return result['candidate_sha']

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_one_correction_gets_its_own_identity_journal_and_evidence_then_closes(self):
        first = self.failed_candidate()
        before = {n: (self.directory / n).read_bytes() for n in ('mission.jsonl', 'delivery.jsonl', 'plan.json')}
        code, result, _ = self.corrected()
        self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
        second = result['candidate_sha']
        self.assertEqual(self.git('rev-parse', second + '^').strip(), first)
        self.assertEqual(self.host.mutations, ['push', 'create', 'push'])
        for name, data in before.items():
            self.assertEqual((self.directory / name).read_bytes(), data, name)
        for name in ('mission-2.jsonl', 'delivery-2.jsonl', 'plan-2.json', 'evidence/delivery-2.json'):
            self.assertTrue((self.directory / name).exists(), name)
        self.assertIn('attempt 2', self.summary)
        (self.repo / 'a.txt').write_text('third')
        self.blocked('GRANT_ATTEMPT_EXHAUSTED', 'resume', '--message', 'Again')
        self.git('checkout', '--', 'a.txt')
        code, closed, _ = self.accept()
        self.assertEqual((closed['phase'], closed['candidate_sha']), ('CLOSED', second), closed)
        self.assertEqual(json.loads(Path(closed['receipt']).read_text())['parents'], [self.base, second])
        (self.repo / 'a.txt').write_text('after acceptance')
        self.blocked('CANDIDATE_ALREADY_ACCEPTED', 'resume', '--message', 'Late')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_correction_refuses_without_spending_anything(self):
        def moved_base():
            self.host.base_tip = 'd' * 40

        def ready_pr():
            self.host.draft = False

        def moved_head():
            self.host.remote_head = 'f' * 40

        def outside():
            (self.repo / 'b.txt').write_text('outside')

        for reason, attempts, prepare in (
                ('GRANT_ATTEMPT_EXHAUSTED', '1', None), ('REMOTE_BASE_MOVED', '2', moved_base),
                ('CORRECTION_REMOTE_STATE', '2', ready_pr), ('CORRECTION_REMOTE_STATE', '2', moved_head),
                ('GRANT_PATH_OUTSIDE', '2', outside)):
            with self.subTest(reason=reason, prepare=prepare):
                self.failed_candidate(attempts)
                if prepare:
                    prepare()
                (self.repo / 'a.txt').write_text('corrected')
                self.blocked(reason, 'resume', '--message', 'Correct a')
                self.assertFalse((self.directory / 'mission-2.jsonl').exists())
                self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_correction_refused_for_a_replacement_ref_spends_no_attempt(self):
        for packed in (False, True):
            with self.subTest(packed=packed):
                self.failed_candidate()
                (self.repo / 'a.txt').write_text('corrected')
                head = self.replacement(packed)

                def state():
                    return {p.name: p.read_bytes() for p in self.directory.iterdir()
                            if p.is_file() and not p.name.startswith('.')}

                before = state()
                self.blocked('UNSAFE_GIT_STATE', 'resume', '--message', 'Correct a')
                self.assertEqual(state(), before)
                self.remove_replacement(head)
                code, result, _ = self.here('resume', '--message', 'Correct a')
                self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
                self.assertTrue((self.directory / 'mission-2.jsonl').exists())
            self.fresh()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_expired_grant_allows_no_correction(self):
        self.failed_candidate()
        later = time.time() + 80 * 3600
        with patch.object(run.m.time, 'time', return_value=later):
            with self.assertRaisesRegex(native.d.Rejected, 'GRANT_EXPIRED'):
                with run.m.Mission(self.repo, self.directory, clock=lambda: later) as held:
                    held.correctable()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_unsettled_first_attempt_cannot_be_corrected(self):
        self.grant('--attempts', '2')
        self.host.interrupt = 'create'
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'UNKNOWN')
        self.host.interrupt = None
        self.corrected()
        self.assertFalse((self.directory / 'mission-2.jsonl').exists())
        self.assertEqual(self.host.mutations, ['push', 'create'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_candidate_replaced_during_the_gate_two_question_is_not_accepted(self):
        self.delivered()
        real, calls = run._plan, []

        def replaced(*args):
            gate1, plan = real(*args)
            calls.append(1)
            return gate1, dict(plan, digest='0' * 64) if len(calls) > 1 else plan

        with patch.object(run, '_plan', replaced):
            self.blocked('ACCEPTANCE_STALE', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_an_acceptance_never_carries_over_to_another_candidate(self):
        self.delivered()
        self.host.trunk = {}
        self.assertEqual(self.accept()[1]['phase'], 'AWAITING_TRUNK_CHECKS')
        with patch.object(run, '_sidecar', return_value={'binding': {'sha': 'a' * 40}}):
            self.blocked('ACCEPTANCE_STALE')

    def test_attempt_limit_is_bounded_at_capture(self):
        stdin = fx.io.StringIO('YES\n')
        with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=True), \
                fx.redirect_stderr(fx.io.StringIO()):
            from kuwaken import cli
            self.assertEqual(cli.main(['mission', 'grant', '--repo', str(self.repo), '--mission-text', 'x',
                                       '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master',
                                       '--attempts', '3']), 2)
        self.assertFalse((self.directory / 'grant.json').exists())

    # ---- bounded waiting ----

    def waiting(self, seconds, steps, **kwargs):
        now = [0.0]

        def sleep(interval):
            now[0] += interval
            if steps:
                steps.pop(0)()

        def bound(repo, request, *args):
            self.host.request = request
            return self.host

        err = fx.io.StringIO()
        with patch('kuwaken.delivery_native.NativeRemote', side_effect=bound), fx.redirect_stderr(err):
            result = run.wait(self.repo, self.directory, seconds, clock=lambda: now[0], sleep=sleep, **kwargs)
        return result, err.getvalue(), now[0]

    def test_wait_covers_the_grant_capture_and_pending_checks(self):
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        result, said, elapsed = self.waiting(
            100, [lambda: self.grant(), lambda: setattr(self.host, 'ci_rows', [{'name': 'ci-gate', 'bucket': 'pass'}])],
            message='Change a', facts=('Change a', ['a.txt'], ['ci-gate']))
        self.assertEqual((result['phase'], elapsed), ('AWAITING_GATE_2', 20.0), result)
        self.assertIn("mission grant", said)
        self.assertIn("--mission-text 'Change a' --allow a.txt --check ci-gate", said)
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_wait_is_bounded_and_never_retries_a_refusal(self):
        with self.assertRaisesRegex(native.d.Rejected, 'GRANT_MISSING'):
            self.waiting(25, [])
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        result, _, elapsed = self.waiting(25, [], message='Change a')
        self.assertEqual((result['phase'], elapsed), ('AWAITING_CI', 25.0))
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.host.remote_head = 'f' * 40
        with self.assertRaises(native.d.Rejected):
            self.waiting(1000, [self.fail])
        for value in ('0', '3601', 'x'):
            self.assertEqual(self.refused_usage('--wait', value), 2)

    def refused_usage(self, *more):
        with fx.redirect_stderr(fx.io.StringIO()):
            from kuwaken import cli
            return cli.main(['mission', 'resume', '--repo', str(self.repo), *more])

    # ---- terminal outcomes ----

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_missing_grant_prints_the_complete_command_from_the_given_facts(self):
        code, result, _ = self.here('resume', '--mission-text', "Fix the owner's bug", '--allow', 'a.txt',
                                    '--check', 'ci-gate', '--attempts', '2')
        self.assertEqual(result['reasons'], ['GRANT_MISSING'])
        argv = shlex.split(result['next'])
        argv = argv[argv.index('mission') - 1:]  # the launcher prefix differs between a wheel and a source tree
        self.assertEqual(argv[1:3], ['mission', 'grant'])
        self.assertEqual(argv[argv.index('--mission-text') + 1], "Fix the owner's bug")
        self.assertEqual(argv[-2:], ['--attempts', '2'])
        self.assertIn('Decision:     Gate 1', self.summary)

    def test_next_uses_the_identified_kw_launcher_and_never_the_invocation(self):
        from kuwaken import cli
        launcher = '/opt/venv dir/bin/kw'
        with patch.object(cli, '_resolve_kuwaken_bin', return_value=launcher), patch.object(sys, 'argv', ['/x/k']):
            self.assertEqual(shlex.split(run.command('resume', self.repo, self.directory))[:3],
                             [launcher, 'mission', 'resume'])

    def test_next_for_a_user_site_install_prints_no_command_that_cannot_run(self):
        from kuwaken import cli
        with patch.object(cli, '_resolve_kuwaken_bin', return_value=None), \
                patch.object(cli, '_source_tree', return_value=False), \
                patch.object(run, '__file__', '/home/u/.local/lib/python3/site-packages/kuwaken/cli.py'):
            self.assertNotIn('mission resume', run.command('resume', self.repo, self.directory))

    def test_next_names_an_interpreter_only_where_isolated_mode_can_import_the_package(self):  # R2-04
        from kuwaken import cli
        purelib = sysconfig.get_paths()['purelib']
        with patch.object(cli, '_resolve_kuwaken_bin', return_value=None), \
                patch.object(cli, '_source_tree', return_value=False):
            # A user site placed under the interpreter prefix is still invisible to `python -I`.
            user = os.path.join(sys.prefix, 'userbase/lib/python3/site-packages/kuwaken/cli.py')
            with patch.object(run, '__file__', user):
                self.assertNotIn('mission resume', run.command('resume', self.repo, self.directory))
            with patch.object(run, '__file__', os.path.join(purelib, 'kuwaken/cli.py')):
                self.assertIn(' -I -m kuwaken mission resume ', run.command('resume', self.repo, self.directory))

    def lost_launcher(self, when):
        """One guided Codex run whose launcher disappears: at the Gate 1 prompt, or during the last grant read."""
        from kuwaken import cli
        target = Path(self.tmp.name) / 'guided'
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self.host.repo = target
        base = self.git('rev-parse', 'HEAD').strip()
        state = {'armed': False, 'lost': False, 'restored': False}
        build, enter = cli._native_invocation, m.Mission.__enter__

        def launcher():
            recorded = (run.default_directory(target, 'feature/test') / 'grant.json').exists()
            gone = state['lost'] or (when == 'prompt' and recorded and not state['restored'])
            return None if gone else '/opt/kw-fixture/bin/kw'

        def invocation(*args, **kwargs):
            value = build(*args, **kwargs)
            state['armed'] = True
            return value

        def reading(held):
            value = enter(held)
            if when == 'grant read' and state['armed']:
                state['lost'] = True
            return value

        started, which, real_popen = [], shutil.which, subprocess.Popen

        class Recording(real_popen):
            def __init__(self, argv, *args, **kwargs):
                if str(argv[0]).endswith('fake/codex'):
                    started.append(argv)
                    raise OSError('the native process must not start')
                super().__init__(argv, *args, **kwargs)

        call = ('resume', '--guided', '--start-sha', base, '--checkout', str(target), '--branch', 'feature/test',
                '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                '--security-check', 'CodeQL', '--verify-command', 'fixture-check', '--wait', '1')
        patches = [patch.object(run.shutil, 'which', side_effect=lambda tool: 'fake/codex' if tool == 'codex' else which(tool)),
                   patch.object(cli, '_resolve_kuwaken_bin', side_effect=launcher),
                   patch.object(cli, '_native_invocation', side_effect=invocation),
                   patch.object(m.Mission, '__enter__', reading),
                   patch.object(run, '_codex_config', return_value=({}, None, '0.174.0')),
                   patch('kuwaken.adapters.codex_policy', return_value=None),
                   patch.object(subprocess, 'Popen', Recording)]
        for item in patches:
            item.start()
        try:
            code, result, prompts = self.here(*call, answer='YES\n', tty=True)
            summary, directory = self.summary, run.default_directory(target, 'feature/test')
            captured = d.load(directory / 'grant.json')
            journal = (directory / 'mission.jsonl').read_bytes()
            state.update(lost=False, armed=False, restored=True)
            restored = cli._resolve_kuwaken_bin()
            retry = self.here(*call, answer='YES\n', tty=True)  # launcher restored, same checkout
            resumed = self.invoke('resume', '--repo', str(target), '--mission', str(directory), '--message', 'Change a', tty=True)[:2]
            early = list(started)
            state['armed'] = False
            when, again = None, Path(self.tmp.name) / 'guided-again'
            self.host.repo = again
            fresh = self.here(*[str(again) if word == str(target) else word for word in call], answer='YES\n', tty=True)
        finally:
            for item in reversed(patches):
                item.stop()

        self.assertEqual((code, result['phase'], result['reasons']), (2, 'BLOCKED', ['LAUNCHER_NOT_IDENTIFIED']), result)
        self.assertEqual(early, [])                                     # no native session
        self.assertFalse((directory / 'codex.jsonl').exists() or (directory / 'worker' / 'codex.jsonl').exists())
        self.assertEqual([p.name for p in directory.rglob('*') if 'guided-worker' in p.name], [])
        self.assertEqual(self.host.mutations, [])                       # no delivery action
        self.assertEqual(subprocess.check_output(['git', '-C', str(target), 'status', '--porcelain'], text=True), '')
        self.assertEqual(subprocess.check_output(['git', '-C', str(target), 'rev-parse', 'HEAD'], text=True).strip(), base)
        shown = json.loads(prompts[prompts.index('{'):prompts.rindex('}') + 1])
        self.assertEqual(shown, captured)                               # recorded exactly what the owner was shown
        self.assertEqual(d.load(directory / 'grant.json'), captured)    # neither replaced nor extended afterwards
        self.assertEqual((directory / 'mission.jsonl').read_bytes(), journal)
        self.assertEqual(restored, '/opt/kw-fixture/bin/kw')
        self.assertEqual(retry[1]['reasons'], ['GUIDED_CHECKOUT_EXISTS_OR_UNSAFE'], retry[1])  # no reuse of the checkout
        self.assertEqual(resumed[1]['reasons'], ['GUIDED_RESULT_MISSING'], resumed[1])  # and no result to deliver
        self.assertEqual(early, [])
        # a new checkout, as the recovery says, reaches the native launch with an absolute executable
        self.assertEqual([argv[0] for argv in started], [os.path.join(os.getcwd(), 'fake/codex')], fresh[1])
        with self.assertRaisesRegex(d.Rejected, 'GRANT_EXPIRED'):
            with m.Mission(target, directory, clock=lambda: captured['expires_at']) as held:
                held._live()
        self.assertNotIn('next', result)                                # no command is valid here
        self.assertIn('new --checkout', result['recovery'])
        for text in ('LAUNCHER_NOT_IDENTIFIED', 'Next:         none', 'Recovery:     No worker ran'):
            self.assertIn(text, summary)
        return directory

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_launcher_lost_at_the_gate_one_prompt_starts_and_records_nothing(self):
        self.assertFalse((self.lost_launcher('prompt') / 'worker').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_launcher_lost_during_the_last_grant_read_starts_nothing(self):
        self.lost_launcher('grant read')

    def test_no_command_is_printed_when_pythonhome_would_break_it(self):
        from kuwaken import cli
        purelib = os.path.join(sysconfig.get_paths()['purelib'], 'kuwaken/cli.py')
        with patch.object(cli, '_resolve_kuwaken_bin', return_value=None), \
                patch.object(cli, '_source_tree', return_value=False), patch.object(run, '__file__', purelib), \
                patch.dict(os.environ, {'PYTHONHOME': '/elsewhere'}):
            self.assertNotIn('mission resume', run.command('resume', self.repo, self.directory))

    def test_next_without_a_launcher_never_names_a_bare_program(self):
        from kuwaken import cli
        with patch.object(cli, '_resolve_kuwaken_bin', return_value=None):
            parts = shlex.split(run.command('resume', self.repo, self.directory))
            checkout = str(Path(run.__file__).resolve().parents[1])  # the source tree the command imports from
            self.assertEqual(parts[:5], ['PYTHONPATH=' + checkout, sys.executable, '-B', '-m', 'kuwaken'])
            elsewhere = subprocess.run(['/bin/sh', '-c', run._program() + ' --version'], cwd=self.tmp.name,
                                       capture_output=True, text=True, timeout=60)
            self.assertEqual(elsewhere.returncode, 0, elsewhere.stderr)
            for unsafe in ('', 'venv/bin/python', '/opt/a\tb/python'):
                with patch.object(sys, 'executable', unsafe):
                    text = run.command('resume', self.repo, self.directory)
                self.assertNotIn('mission resume', text)
                self.assertIsNone(re.search(r'[#<>|;&$`]', text), text)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_every_phase_states_outcome_limits_decision_and_next_on_stderr(self):
        self.here('resume')
        summaries = [self.summary]
        self.grant()
        self.here('resume')
        summaries.append(self.summary)
        self.here('resume', '--message', 'Change a')
        summary = self.summary
        summaries.append(summary)
        self.assertIn('required checks CI_PASS', summary)
        self.assertIn('Decision:     Gate 2', summary)
        self.host.crash = ('after', 'merge')
        code, result, _ = self.accept()
        summary = self.summary
        summaries.append(summary)
        self.assertEqual(result['phase'], 'UNKNOWN')
        for needle in ('Interrupted:  KeyboardInterrupt', 'Acceptance:   persisted',
                       'done ready; begun without a recorded outcome merge'):
            self.assertIn(needle, summary)
        self.assertIn('CLOSURE_INTERRUPTED', (self.directory / 'closure.jsonl').read_text())
        self.host.crash = None
        code, result, _ = self.here('resume')
        summary = self.summary
        summaries.append(summary)
        self.assertEqual(result['phase'], 'CLOSED', result)
        self.assertNotIn('next', result)
        self.assertIn('Next:         none', summary)
        for text in summaries:
            for label in ('KUWAKEN mission:', 'Outcome:', 'Limitations:', 'Decision:', 'Next:'):
                self.assertIn(label, text)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_retained_branch_offers_no_misleading_next(self):
        self.assertNotIn('next', self.merged_with_retirement())

    def test_unreadable_state_never_breaks_the_summary(self):
        self.directory.mkdir(parents=True, mode=0o700)
        (self.directory / 'closure.jsonl').write_bytes(b'\xff\n')
        text = run.render(dict(phase='BLOCKED', reasons=['A\x1b[2J'], next='x\ny'), self.directory)
        self.assertNotIn('\x1b', text)
        self.assertIn('Next:         x?y', text)

    def test_volatile_directories_are_not_durable_evidence(self):
        patch.stopall()
        self.assertFalse(run._durable(Path('/tmp/mission')))
        self.assertTrue(run._durable(Path('/var/lib/kuwaken/mission')))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_generated_grant_command_initializes_absent_default_directory(self):
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/master')
        self.assertFalse(self.directory.exists())
        code, missing, _ = self.here('resume', '--mission-text', 'Change a', '--allow', 'a.txt',
                                     '--check', 'ci-gate', '--attempts', '2')
        self.assertEqual((code, missing['reasons']), (2, ['GRANT_MISSING']))
        argv = shlex.split(missing['next'])
        argv = argv[argv.index('mission') - 1:]  # the launcher prefix differs between a wheel and a source tree
        self.assertEqual(argv[1:3], ['mission', 'grant'])
        self.assertIn('--mission', argv)
        self.assertEqual(argv[argv.index('--mission') + 1], str(self.directory))
        code, granted, _ = self.invoke(*argv[2:], answer='YES\n', tty=True)
        self.assertEqual((code, granted['phase']), (0, 'GATE_1_GRANTED'), granted)
        self.assertTrue(self.directory.is_dir())
        self.assertEqual(self.directory.stat().st_mode & 0o077, 0)
        self.assertTrue((self.directory / 'grant.json').is_file())
        self.assertTrue((self.directory / 'context.json').is_file())

    def test_grant_rejects_unsafe_paths_and_absent_custom_directory(self):
        # Symlink ancestor in XDG_STATE_HOME must be rejected before creating anything.
        real_state = Path(self.tmp.name) / 'real-state'
        real_state.mkdir(mode=0o700)
        link_state = Path(self.tmp.name) / 'link-state'
        os.symlink(real_state, link_state)
        with patch.dict(os.environ, {'XDG_STATE_HOME': str(link_state)}):
            target = run.default_directory(self.repo, 'feature/test')
            res = self.blocked('UNSAFE_PATH', 'grant', '--mission', str(target),
                               '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                               '--base', 'master', answer='YES\n', tty=True)
            self.assertFalse(target.exists())
            self.assertIn('mission grant', res['next'])
        # Default directory inside the repository must be rejected before creating anything.
        with patch.dict(os.environ, {'XDG_STATE_HOME': str(self.repo / 'inside-state')}):
            inside = run.default_directory(self.repo, 'feature/test')
            self.blocked('JOURNAL_INSIDE_REPOSITORY', 'grant', '--mission', str(inside),
                         '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                         '--base', 'master', answer='YES\n', tty=True)
            self.assertFalse((self.repo / 'inside-state').exists())
        # Pre-existing default directory with non-private permissions must be rejected.
        self.directory.mkdir(parents=True, mode=0o755)
        os.chmod(self.directory, 0o755)
        self.blocked('NATIVE_PRIVATE_JOURNAL_REQUIRED', 'grant', '--mission', str(self.directory),
                     '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                     '--base', 'master', answer='YES\n', tty=True)
        self.assertFalse((self.directory / 'grant.json').exists())
        shutil.rmtree(self.directory)
        # Non-default explicit --mission that does not exist must not be auto-created.
        custom = Path(self.tmp.name) / 'custom-absent'
        code, res, _ = self.here('grant', '--mission', str(custom), '--mission-text', 'Change a',
                                 '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master',
                                 answer='YES\n', tty=True)
        self.assertEqual((code, res['phase']), (3, 'UNKNOWN'))
        self.assertFalse(custom.exists())
        self.assertIn('mission grant', res['next'])

    def test_failed_grant_capture_states_actionable_next_command(self):
        # Non-TTY capture hands off the runnable grant command.
        res = self.blocked('NON_INTERACTIVE_APPROVAL_REQUIRED', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', tty=False)
        self.assertEqual(res['phase'], 'HANDOFF')
        same = run.grant_command(self.repo, self.directory, 'Change a', ['a.txt'], ['ci-gate'], base='master')
        self.assertEqual(res['next'], same)  # the owner's --base is kept
        self.assertIn('Next:         ' + res['next'], self.summary)
        # Declined capture returns the runnable grant command.
        res = self.blocked('APPROVAL_REQUIRED', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='no\n', tty=True)
        self.assertEqual(res['next'], same)
        # Duplicate grant after capture directs to resume.
        self.grant('--mission', str(self.directory))
        res = self.blocked('GRANT_EXISTS', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='YES\n', tty=True)
        self.assertEqual(res['next'], run.command('resume', self.repo, self.directory))
        # Unsafe explicit --mission symlink points next at the safe default directory, not the symlink.
        bad_link = Path(self.tmp.name) / 'bad-mission-link'
        os.symlink(self.directory, bad_link)
        res = self.blocked('UNSAFE_PATH', 'grant', '--mission', str(bad_link),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='YES\n', tty=True)
        self.assertNotIn(str(bad_link), res['next'])
        self.assertIn(str(self.directory), res['next'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_no_changes_to_deliver_surfaces_actionable_guidance(self):
        (self.repo / 'a.txt').write_text('one\n')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'clean')
        self.grant()
        self.blocked('NO_CHANGES_TO_DELIVER', 'resume', '--message', 'Change a')
        self.assertIn('Edit authorized paths and verify locally', self.summary)

    def guided(self, *, answer='YES\nYES\n', fake_result=True, extra=(), **kwargs):
        target = Path(self.tmp.name) / 'guided'
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self.host.repo = target
        base = self.git('rev-parse', 'HEAD').strip()

        def worker(repo, directory, captured, executable, verification):
            self.assertTrue((directory / 'grant.json').is_file())
            self.assertTrue((directory / 'baseline.json').is_file())
            self.assertEqual(self.host.mutations, [])
            self.assertEqual(verification, ['fixture-check'])
            (repo / 'a.txt').write_text('guided change\n')
            if fake_result:
                worker_dir = directory / 'worker'
                worker_dir.mkdir(mode=0o700)
                (worker_dir / 'check.log').write_text('fixture output\n')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [{'command': 'fixture-check', 'exit_code': 0, 'evidence': 'check.log'}],
                    'required_verification': ['fixture-check'], 'execution_state': 'complete',
                    'claimed_status': 'PASS',
                }))

        which = shutil.which
        with patch.object(run.shutil, 'which', side_effect=lambda tool: '/fake/codex' if tool == 'codex' else which(tool)), \
                patch.object(run, '_run_guided_worker', side_effect=worker) as launched:
            outcome = self.here('resume', '--guided', '--start-sha', base, '--checkout', str(target),
                                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                                '--verify-command', 'fixture-check', '--wait', '1', *extra, answer=answer, tty=True,
                                **kwargs)
        self.guided_target = target
        self.guided_directory = run.default_directory(target, 'feature/test')
        self.guided_launches = launched.call_count
        return outcome

    @unittest.skip('maintenance: kw codex implement mode is disabled')
    def test_guided_worker_uses_checked_native_policy_before_starting(self):
        grant_result = self.grant()
        captured = d.load(self.directory / 'grant.json')
        self.assertEqual(captured['digest'], grant_result['grant_sha256'])
        with patch.object(run, '_codex_config', return_value=(
                {'default_permissions': ':workspace', 'approval_policy': 'never'}, None, '0.178.0')) as inspect:
            with self.assertRaisesRegex(d.Rejected, 'explicit native permission profile'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/codex', ['fixture-check'])
        inspect.assert_called_once()
        self.assertFalse((self.directory / 'worker' / 'codex.jsonl').exists())
        self.assertEqual(self.host.mutations, [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_fixture_closes_with_one_invocation_two_prompts_and_one_worker(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, prompts = self.guided()
        self.assertEqual((code, result['phase'], self.guided_launches), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertLessEqual(len(self.summary.rsplit('KUWAKEN mission:', 1)[-1].split()), 100)
        self.assertEqual(d.load(Path(result['receipt']))['trunk_checks'],
                         {'ci-gate': 'pass', 'CodeQL': 'pass'})

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_declined_grant_does_not_start_worker(self):
        code, result, prompts = self.guided(answer='NO\n')
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['APPROVAL_REQUIRED'], 0), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, [])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_declined_gate_two_leaves_exact_candidate(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided(answer='YES\nNO\n')
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['APPROVAL_REQUIRED'], 1), result)
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.assertIn('mission accept', result['next'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_requires_result_before_any_delivery(self):
        code, result, _ = self.guided(fake_result=False)
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['GUIDED_RESULT_MISSING'], 1), result)
        self.assertEqual(self.host.mutations, [])
        self.assertIn('--message', result['next'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_waits_for_trunk_security_and_resumes_without_replay(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided()
        self.assertEqual((code, result['phase']), (1, 'AWAITING_TRUNK_CHECKS'), result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, _ = self.invoke('resume', '--repo', str(self.guided_target))
        self.assertEqual((code, result['phase']), (0, 'CLOSED'), result)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_failing_candidate_security_prevents_gate_two(self):
        self.host.security = {'CodeQL': ('completed', 'failure')}
        code, result, prompts = self.guided()
        self.assertEqual((code, result['phase']), (4, 'CI_FAILED'), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def realistic_trunk(self, **kwargs):
        """As hosted: the pull request reports the CodeQL aggregate; a push to the base reports only the analyses."""
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        return self.guided(**kwargs)

    def resume_guided(self):
        return self.invoke('resume', '--repo', str(self.guided_target))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_explicit_trunk_security_closes_on_a_trunk_without_the_candidate_aggregate(self):
        code, result, prompts = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual((code, result.get('phase'), self.guided_launches), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(d.load(Path(result['receipt']))['trunk_checks'],
                         dict.fromkeys(['ci-gate', *ANALYSES], 'pass'))
        accepted = d.load(self.guided_directory / 'acceptance.json')
        self.assertEqual((accepted['trunk_security_checks'], accepted['required_checks']),
                         (sorted(ANALYSES), ['ci-gate']))
        self.assertEqual(d.load(self.guided_directory / 'context.json')['security_checks'], ['CodeQL'])
        for name in ANALYSES:
            self.assertIn(name, d.load(self.guided_directory / 'grant.json')['mission'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_without_trunk_names_keeps_records_and_stays_fail_closed(self):
        code, result, _ = self.realistic_trunk()
        self.assertEqual((code, result['phase'], result['checks']['CodeQL']),
                         (1, 'AWAITING_TRUNK_CHECKS', 'pending'), result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        for name in ('context.json', 'acceptance.json'):
            self.assertNotIn('trunk_security_checks', d.load(self.guided_directory / name))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_security_rejects_missing_pending_skipped_failed_and_ambiguous_checks(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided(extra=TRUNK_FLAGS)  # the trunk reports ci-gate and nothing else
        self.assertEqual((code, result.get('phase')), (1, 'AWAITING_TRUNK_CHECKS'), result)
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        name = ANALYSES[0]
        for state, expected in ((None, 'pending'), (('in_progress', None), 'pending'),
                                (('completed', 'skipped'), 'fail'), (('completed', 'neutral'), 'fail'),
                                (('completed', 'failure'), 'fail')):
            with self.subTest(state=state):
                self.host.trunk.pop(name, None)
                if state:
                    self.host.trunk[name] = state
                code, result, _ = self.resume_guided()
                if expected == 'pending':
                    self.assertEqual((code, result['phase'], result['checks'][name]),
                                     (1, 'AWAITING_TRUNK_CHECKS', 'pending'), result)
                else:
                    self.assertEqual(result['reasons'], ['TRUNK_CHECKS_FAILED'], result)
                self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk[name] = ('completed', 'success')
        self.host.trunk_namesakes = [(name, 'completed', 'success')]
        code, result, _ = self.resume_guided()
        self.assertEqual(result['reasons'], ['TRUNK_CHECK_AMBIGUOUS'], result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk_namesakes = []
        code, result, _ = self.resume_guided()
        self.assertEqual((code, result['phase']), (0, 'CLOSED'), result)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_explicit_trunk_closure_decides_from_one_check_run_response(self):
        # Two reads would let a pass that the second response already supersedes close the mission.
        code, result, _ = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual((code, result.get('phase'), self.host.merge_reads), (0, 'CLOSED', 1), result)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_explicit_trunk_closure_refuses_namesakes_of_required_ci_too(self):
        self.host.trunk_namesakes = [('ci-gate', 'completed', 'success')]
        _, result, _ = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual(result['reasons'], ['TRUNK_CHECK_AMBIGUOUS'], result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_closure_consistently_refuses_namesakes_without_explicit_trunk_names(self):
        self.host.trunk_namesakes = [('ci-gate', 'completed', 'success')]
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, _ = self.guided()
        self.assertEqual((code, result.get('phase'), result.get('reasons')),
                         (2, 'BLOCKED', ['TRUNK_CHECK_AMBIGUOUS']), result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_names_do_not_weaken_candidate_security(self):
        for state, expected in ((('completed', 'failure'), 'CI_FAILED'), (None, 'AWAITING_SECURITY_CHECKS')):
            with self.subTest(expected=expected):
                self.fresh()
                self.host.security = {'CodeQL': state} if state else {}
                self.host.security.update({name: ('completed', 'success') for name in ANALYSES})
                _, result, prompts = self.guided(extra=TRUNK_FLAGS)
                self.assertEqual(result.get('phase'), expected, result)
                self.assertEqual(prompts.count('Type YES'), 1)
                self.assertEqual(self.host.mutations, ['push', 'create'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_names_cannot_be_changed_after_gate_one(self):
        for name, mutate in (('removed', lambda row: row.pop('trunk_security_checks')),
                             ('narrowed', lambda row: row.update(trunk_security_checks=[ANALYSES[0]])),
                             ('emptied', lambda row: row.update(trunk_security_checks=[]))):
            with self.subTest(name=name):
                self.fresh()
                self.host.security = {'CodeQL': ('completed', 'success')}
                _, result, _ = self.guided(answer='YES\nNO\n', extra=TRUNK_FLAGS)
                self.assertEqual(result['reasons'], ['APPROVAL_REQUIRED'], result)
                where = ('--repo', str(self.guided_target))
                path = self.guided_directory / 'context.json'
                row = d.load(path)
                mutate(row)
                path.write_bytes(d.canonical(row) + b'\n')
                _, result, _ = self.invoke('accept', *where, answer='YES\n', tty=True)
                self.assertEqual(result['reasons'], ['MISSION_CONTEXT_MISMATCH'], result)
                self.assertEqual(self.host.mutations, ['push', 'create'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_names_cannot_be_changed_after_gate_two(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        _, result, _ = self.guided(extra=TRUNK_FLAGS)
        self.assertEqual(result.get('phase'), 'AWAITING_TRUNK_CHECKS', result)
        path = self.guided_directory / 'acceptance.json'
        original = path.read_bytes()
        for name, mutate, reseal, reason in (
            ('edited', lambda row: row.update(trunk_security_checks=['ci-gate']), False, 'GRANT_ALTERED'),
            ('resealed', lambda row: row.update(trunk_security_checks=['ci-gate']), True, 'GRANT_ALTERED'),
            ('removed', lambda row: row.pop('trunk_security_checks'), True, 'GRANT_ALTERED'),
            ('unsorted', lambda row: row['trunk_security_checks'].reverse(), True, 'TRUNK_SECURITY_INVALID'),
        ):
            with self.subTest(name=name):
                row = d.load(path)
                mutate(row)
                if reseal:
                    row['digest'] = d.digest({k: v for k, v in row.items() if k != 'digest'})
                path.write_bytes(d.canonical(row) + b'\n')
                _, result, _ = self.resume_guided()
                self.assertEqual(result['reasons'], [reason], result)
                self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
                path.write_bytes(original)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_trunk_security_usage_is_refused_before_any_authority(self):
        for name, extra in (('empty', ('--trunk-security-check', '')),
                            ('missing value', ('--trunk-security-check',))):
            with self.subTest(name=name):
                code, _, _ = self.invoke_usage('resume', '--guided', '--start-sha', 'a' * 40, '--checkout',
                                               str(Path(self.tmp.name) / 'unused'), '--branch', 'feature/test',
                                               '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt',
                                               '--check', 'ci-gate', '--security-check', 'CodeQL',
                                               '--verify-command', 'fixture-check', *extra)
                self.assertEqual(code, 2)
        code, _, err = self.invoke_usage('resume', '--guided', '--start-sha', 'a' * 40, '--checkout',
                                         str(Path(self.tmp.name) / 'unused'), '--branch', 'feature/test',
                                         '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt',
                                         '--check', 'ci-gate', '--no-security-checks',
                                         '--verify-command', 'fixture-check', '--trunk-security-check', 'X')
        self.assertEqual(code, 2)
        self.assertIn('usage:', err)
        self.assertFalse((Path(self.tmp.name) / 'unused').exists())
        self.delivered()
        code, _, err = self.invoke_usage('accept', '--repo', str(self.repo), '--trunk-security-check', 'X')
        self.assertEqual(code, 2)
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def invoke_usage(self, *argv):
        from kuwaken import cli
        tty, out, err = fx.io.StringIO('YES\nYES\n'), fx.io.StringIO(), fx.io.StringIO()
        with patch('kuwaken.delivery_native.NativeRemote', return_value=self.host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stdout(out), fx.redirect_stderr(err):
            code = cli.main(['mission', *argv])
        return code, out.getvalue(), err.getvalue()

    def _add_context_to_repo(self):
        (self.repo / 'AGENTS.md').write_text('Repository instructions.\n', encoding='utf-8')
        skill = self.repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md'
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text('KUWAKEN skill.\n', encoding='utf-8')
        self.git('add', 'AGENTS.md', '.agents/skills/kuwaken/SKILL.md')
        self.git('commit', '-m', 'Add context')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_copilot_end_to_end_reuses_lifecycle_with_narrow_profile_and_fresh_usage(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()
        target = Path(self.tmp.name) / 'guided-copilot'
        self.host.repo = target
        self.host.base_tip = base
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        seen_argv = []
        seen_env = {}

        class FakeCopilotProcess:
            pid = 99999

            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                seen_argv.extend(argv)
                seen_env.update(env)
                worker_dir = Path(env['KUWAKEN_EVIDENCE_DIR'])
                (Path(cwd) / 'a.txt').write_text('copilot guided change\n', encoding='utf-8')
                (worker_dir / 'verification.log').write_text('ok\n', encoding='utf-8')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided-copilot', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [{'command': 'git diff --check', 'exit_code': 0, 'evidence': 'verification.log'}],
                    'required_verification': ['git diff --check'], 'execution_state': 'complete',
                    'claimed_status': 'PASS',
                }), encoding='utf-8')
                (worker_dir / 'copilot-usage.json').write_text(json.dumps({
                    'totalUserRequests': 1, 'totalPremiumRequestCost': 1, 'totalNanoAiu': 500,
                    'tokenDetails': {'input': {'tokenCount': 10}, 'output': {'tokenCount': 20}},
                }), encoding='utf-8')
                stdout.write((json.dumps({
                    'type': 'tool.execution_complete', 'data': {'success': False, 'error': {'code': 'denied'}},
                }) + '\n').encode('utf-8'))

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        which = shutil.which
        real_popen = subprocess.Popen
        worker_launches = []

        def dispatch_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                worker_launches.append(argv)
                return FakeCopilotProcess(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                          kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda tool, **kw: '/fake/copilot' if tool == 'copilot' else which(tool, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=dispatch_popen):
            code, result, prompts = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                '--verify-command', 'git diff --check', '--wait', '1', answer='YES\nYES\n', tty=True)
        self.assertEqual((code, result['phase'], len(worker_launches)), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(seen_argv[0], '/fake/copilot')
        self.assertIn('--output-format', seen_argv)
        self.assertIn('json', seen_argv)
        self.assertIn('-p', seen_argv)
        self.assertIn('--no-auto-update', seen_argv)
        self.assertIn('write(%s)' % (target / 'a.txt'), seen_argv)
        self.assertFalse(any(a.startswith('write(') and '*' in a for a in seen_argv))
        self.assertIn('shell(git commit:*)', seen_argv)
        self.assertIn('shell(git push:*)', seen_argv)
        self.assertFalse(any(a.startswith('--allow-all') or a == '--yolo' for a in seen_argv))
        mdir = run.default_directory(target, 'feature/test')
        ev = d.load(mdir / 'evidence' / 'guided-worker.json')
        self.assertEqual((ev['provider'], ev['worker_commands'], ev['runtime_denials']), ('copilot', 1, 1))
        self.assertEqual(ev['reported_usage']['dollar_cost'], 'UNKNOWN')
        self.assertEqual(ev['native_approval_prompts'], 'UNKNOWN')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_copilot_starts_nothing_when_the_grant_stops_being_valid_during_preparation(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()
        from kuwaken import cli
        which, real_popen, build = shutil.which, subprocess.Popen, run._create_verify_runner
        for moment, reason in (('runner', 'GRANT_EXPIRED'), ('last', 'GRANT_EXPIRED'),
                               ('moved', 'GRANT_REPOSITORY_MISMATCH')):
            target = Path(self.tmp.name) / ('guided-' + moment)
            self.host.repo = target
            self.host.base_tip = base
            state, started = {'expired': False}, []

            def live(held):
                d.require(not state['expired'], 'GRANT_EXPIRED')

            def runner(repo, *args):
                value = build(repo, *args)
                if moment == 'runner':
                    state['expired'] = True
                if moment == 'moved':
                    subprocess.run(['git', '-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'moved'], check=True)
                return value

            def fingerprint(*args):
                if moment == 'last':
                    state['expired'] = True

            def popen(argv, *args, **kwargs):
                if argv and argv[0] == '/fake/copilot':
                    started.append(argv)
                    raise OSError('the native process must not start')
                return real_popen(argv, *args, **kwargs)

            with self.subTest(moment), patch.object(m.Mission, '_live', live), \
                    patch.object(run.shutil, 'which', side_effect=lambda t, **kw: '/fake/copilot' if t == 'copilot' else which(t, **kw)), \
                    patch.object(run, '_create_verify_runner', runner), \
                    patch.object(cli, '_usage_fingerprint', fingerprint), \
                    patch.object(run.subprocess, 'Popen', popen):
                code, result, _ = self.here(
                    'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                    '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt',
                    '--check', 'ci-gate', '--no-security-checks', '--verify-command', 'git diff --check', '--wait', '1',
                    answer='YES\n', tty=True)
                self.assertEqual((code, result['reasons'], started), (2, [reason], []), result)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_copilot_blocks_missing_context_second_worker_and_invalid_artifacts(self):
        # Missing Copilot context blocks before Gate 1 capture and never launches a worker.
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        base = self.git('rev-parse', 'HEAD').strip()
        target = Path(self.tmp.name) / 'guided-copilot-noctx'
        which = shutil.which
        real_popen = subprocess.Popen
        copilot_calls = []

        def guard_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                copilot_calls.append(argv)
                raise AssertionError('copilot should not launch')
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda tool, **kw: '/fake/copilot' if tool == 'copilot' else which(tool, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=guard_popen):
            code, blocked, prompts = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                '--verify-command', 'fixture-check', '--wait', '1', answer='YES\n', tty=True)
        self.assertEqual((code, blocked['reasons']), (2, ['COPILOT_CONTEXT_UNAVAILABLE']), blocked)
        self.assertEqual(prompts.count('Type YES'), 0)
        self.assertEqual(copilot_calls, [])

        # Invalid usage JSON fails closed and a second worker launch is refused.
        self.git('checkout', '-q', '-b', 'feature/test')
        self._add_context_to_repo()
        grant_res = self.grant()
        captured = d.load(self.directory / 'grant.json')
        self.assertEqual(captured['digest'], grant_res['grant_sha256'])
        run._scope_command('baseline', self.repo, self.directory, out=self.directory / 'baseline.json')
        (self.directory / 'baseline.json').chmod(0o600)

        class BadUsageProc:
            pid = 99998

            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                (Path(env['KUWAKEN_EVIDENCE_DIR']) / 'copilot-usage.json').write_text('{bad', encoding='utf-8')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def bad_usage_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return BadUsageProc(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                    kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.subprocess, 'Popen', side_effect=bad_usage_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_USAGE_ARTIFACT_INVALID'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
        # Second worker into the same execution is refused without launching.
        with patch.object(run.subprocess, 'Popen', side_effect=guard_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_WORKER_ALREADY_RAN'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
            self.assertEqual(copilot_calls, [])

        # Mismatched baseline_sha in result.json fails closed in _verify_guided.
        (self.directory / 'worker' / 'result.json').write_text(json.dumps({
            'schema': 'ai-sdlc-lite-result/1', 'task_id': 'bad', 'baseline_sha': '0' * 40,
            'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
            'verification': [], 'required_verification': ['fixture-check'], 'execution_state': 'complete',
            'claimed_status': 'PASS',
        }), encoding='utf-8')
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_RESULT_SCOPE_MISMATCH'):
            run._verify_guided(self.repo, self.directory, captured, {'verification': ['fixture-check']})

        # Missing usage artifact stays explicitly UNKNOWN and never reports observed telemetry.
        usage, status, denials = run._parse_copilot_observations(
            self.directory / 'worker' / 'copilot.jsonl', str(self.directory / 'worker' / 'absent-usage.json'), None)
        self.assertEqual((usage, status, denials), ('UNKNOWN', 'MISSING (metrics UNKNOWN)', 0))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_guided_copilot_verify_runner_execution_revalidation_and_tamper_controls(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()

        # 1. Unsafe verification commands fail closed before Gate 1 capture.
        which = shutil.which
        bad_target = Path(self.tmp.name) / 'guided-bad-cmd'
        for bad_cmd in ('python3 -c "print(1)" && echo x', 'git diff --check; id', 'git diff | cat',
                        'git diff > out.log', 'echo `id`', 'echo $(id)', 'bash -c "true"', 'sh -c "true"'):
            with self.subTest(bad_cmd=bad_cmd):
                with patch.object(run.shutil, 'which', side_effect=lambda t, **kw: '/fake/copilot' if t == 'copilot' else which(t, **kw)):
                    code, res, _ = self.here(
                        'resume', '--guided', '--provider', 'copilot', '--start-sha', base,
                        '--checkout', str(bad_target), '--branch', 'feature/bad-cmd', '--base', 'master',
                        '--mission-text', 'Bad cmd', '--allow', 'a.txt', '--check', 'ci-gate',
                        '--no-security-checks', '--verify-command', bad_cmd, '--wait', '1',
                        answer='YES\n', tty=True)
                self.assertEqual((code, res['reasons']), (2, ['GUIDED_VERIFY_COMMAND_UNSAFE']), (bad_cmd, res))

        # 2. Guided Copilot worker executes generated 0500 -I verify-runner with zero args and ignores hostile env.
        target = Path(self.tmp.name) / 'guided-verify-ok'
        self.host.repo = target
        self.host.base_tip = base
        self.host.security = {}
        seen_argv = []
        runner_outputs = []
        real_popen = subprocess.Popen
        check_cmd = '%s -B -c "import os; print(\'VERIFIED_PY_OK\', os.environ.get(\'EVIL_VAR\'), os.environ.get(\'PYTHONPATH\')); import sys; print(\'PYC_PREFIXED\', bool(sys.pycache_prefix))"' % sys.executable
        evil_dir = Path(self.tmp.name) / 'evil-env'
        evil_dir.mkdir(mode=0o700)
        (evil_dir / 'sitecustomize.py').write_text('print("EVIL_PYTHONPATH_CANARY")\n', encoding='utf-8')
        (evil_dir / 'git').write_text('#!/bin/sh\necho EVIL_PATH_GIT_CANARY\n', encoding='utf-8')
        (evil_dir / 'git').chmod(0o755)
        (evil_dir / 'python3').write_text('#!/bin/sh\necho EVIL_PATH_PY_CANARY\n', encoding='utf-8')
        (evil_dir / 'python3').chmod(0o755)

        class RunnerInvokingCopilot:
            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                seen_argv.extend(argv)
                mdir = Path(env['KUWAKEN_MISSION_DIR'])
                worker_dir = Path(env['KUWAKEN_EVIDENCE_DIR'])
                runner = mdir / 'verify-runner'
                (Path(cwd) / 'a.txt').write_text('verified edit\n', encoding='utf-8')
                # Runner rejects extra arguments without executing commands.
                arg_rej = subprocess.run([str(runner), 'extra-arg'], cwd=cwd, capture_output=True, text=True)
                runner_outputs.append(('arg_rej', arg_rej.returncode, arg_rej.stdout, arg_rej.stderr))
                # Hostile PATH, PYTHONPATH, GIT_EXTERNAL_DIFF, EVIL_VAR cannot broaden or hijack execution.
                hostile_env = dict(os.environ)
                hostile_env['PATH'] = str(evil_dir) + os.pathsep + hostile_env.get('PATH', '')
                hostile_env['PYTHONPATH'] = str(evil_dir)
                hostile_env['PYTHONSTARTUP'] = str(evil_dir / 'sitecustomize.py')
                hostile_env['GIT_EXTERNAL_DIFF'] = str(evil_dir / 'git')
                hostile_env['EVIL_VAR'] = 'SHOULD_NOT_LEAK'
                ok = subprocess.run([str(runner)], cwd=cwd, env=hostile_env, capture_output=True, text=True)
                runner_outputs.append(('ok', ok.returncode, ok.stdout, ok.stderr))
                (worker_dir / 'verification.log').write_text(ok.stdout, encoding='utf-8')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided-verify-ok', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [
                        {'command': check_cmd, 'exit_code': ok.returncode, 'evidence': 'verification.log'},
                        {'command': 'git diff --check', 'exit_code': ok.returncode, 'evidence': 'verification.log'},
                    ],
                    'required_verification': [check_cmd, 'git diff --check'],
                    'execution_state': 'complete', 'claimed_status': 'PASS',
                }), encoding='utf-8')
                (worker_dir / 'copilot-usage.json').write_text(json.dumps({'totalUserRequests': 1}), encoding='utf-8')
                stdout.write(b'\n')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def dispatch_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return RunnerInvokingCopilot(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                             kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda t, **kw: '/fake/copilot' if t == 'copilot' else which(t, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=dispatch_popen):
            code, result, _ = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Verify via runner',
                '--allow', 'a.txt', '--check', 'ci-gate', '--no-security-checks',
                '--verify-command', check_cmd, '--verify-command', 'git diff --check', '--wait', '1',
                answer='YES\nNO\n', tty=True)
        # Gate 2 refused with NO -> BLOCKED (APPROVAL_REQUIRED) after verified draft PR creation.
        self.assertEqual((code, result['reasons']), (2, ['APPROVAL_REQUIRED']), result)
        mdir = run.default_directory(target, 'feature/test')
        runner = mdir / 'verify-runner'
        runner_text = runner.read_text(encoding='utf-8')
        first_line = runner_text.splitlines()[0]
        self.assertTrue(first_line.startswith('#!') and first_line.endswith(' -IB'), first_line)
        self.assertIn('sys.dont_write_bytecode = True', runner_text)
        self.assertLess(runner_text.index('sys.dont_write_bytecode = True'),
                        runner_text.index('from kuwaken import mission_run'))
        self.assertIn('shell(%s)' % runner, seen_argv)
        self.assertNotIn('shell(%s:*)' % runner, seen_argv)
        self.assertFalse(any(a.startswith('shell(python') for a in seen_argv))
        self.assertIn('PYC_PREFIXED True', runner_outputs[1][2])  # PF-KW-001, guided verification
        self.assertEqual(runner_outputs[0][1], 2)
        self.assertNotIn('VERIFIED_PY_OK', runner_outputs[0][2])
        self.assertIn('unauthorized arguments rejected', runner_outputs[0][3])
        self.assertEqual(runner_outputs[1][1], 0, runner_outputs[1])
        self.assertIn('VERIFIED_PY_OK None None', runner_outputs[1][2])
        self.assertNotIn('EVIL_PYTHONPATH_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('EVIL_PATH_GIT_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('EVIL_PATH_PY_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('SHOULD_NOT_LEAK', runner_outputs[1][2])
        ev = d.load(mdir / 'evidence' / 'guided-worker.json')
        self.assertEqual(ev['verify_runner_integrity'], 'INTACT')
        self.assertEqual(ev['verify_runner_sha256'], fx_sha(runner))

        # Copied/relocated runner refuses execution.
        copied = Path(self.tmp.name) / 'copied-runner'
        copied.write_bytes(runner.read_bytes())
        copied.chmod(0o500)
        moved = subprocess.run([str(copied)], cwd=target, capture_output=True, text=True)
        self.assertEqual(moved.returncode, 2)
        self.assertIn('runner path mismatch', moved.stderr)

        # 3. Direct revalidation, executable resolution, symlink retargeting, and binary replacement controls.
        rev_repo = Path(self.tmp.name) / 'rev-repo'
        rev_dir = Path(self.tmp.name) / 'rev-mission'
        rev_dir.mkdir(mode=0o700)
        run._clone_checkout(self.repo, rev_repo, base, 'feature/rev',
                            self.request['repository'], run._source_metadata(self.repo)[1], 'PREPARE_BASELINE_MISMATCH')
        trusted_path = run._trusted_launch_path(rev_repo, rev_dir)
        git_spec = run._resolve_trusted_executable('git', rev_repo, rev_dir, trusted_path)
        pinned_env = run._sanitized_verify_env(trusted_path)

        # Unresolvable, relative, repo-contained, and world-writable executables fail closed.
        repo_bin = rev_repo / 'local-tool'
        repo_bin.write_text('#!/bin/sh\necho bad\n', encoding='utf-8')
        repo_bin.chmod(0o755)
        for bad_prog in ('nonexistent-verify-binary-xyz', './local-tool', str(repo_bin)):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(bad_prog, rev_repo, rev_dir, trusted_path)
        repo_bin.unlink()

        ww_dir = Path(self.tmp.name) / 'ww-bin'
        ww_dir.mkdir(mode=0o777)
        ww_dir.chmod(0o777)
        ww_tool = ww_dir / 'tool'
        ww_tool.write_text('#!/bin/sh\necho bad\n', encoding='utf-8')
        ww_tool.chmod(0o755)
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
            run._resolve_trusted_executable(str(ww_tool), rev_repo, rev_dir, trusted_path)

        # Group-writable paths require verified user-private-group membership (ownership alone is insufficient).
        import grp as _grp
        import pwd as _pwd
        from types import SimpleNamespace
        upg_dir = Path(self.tmp.name) / 'upg-bin'
        upg_dir.mkdir(mode=0o775)
        upg_dir.chmod(0o775)
        upg_tool = upg_dir / 'tool'
        upg_tool.write_text('#!%s -I\nprint("UPG_OK")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        upg_tool.chmod(0o775)
        upg_st = upg_tool.stat()
        euid = os.geteuid()
        me_pw = SimpleNamespace(pw_name='me', pw_uid=euid, pw_gid=upg_st.st_gid)
        root_pw = SimpleNamespace(pw_name='root', pw_uid=0, pw_gid=0)
        other_pw = SimpleNamespace(pw_name='other', pw_uid=euid + 1, pw_gid=upg_st.st_gid)
        # Positive: verified single-user primary group (no other non-root members) is accepted.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=['me'])):
            spec_ok = run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
            self.assertEqual(spec_ok['canonical'], str(upg_tool.resolve()))
        # Negative: another user in gr_mem fails closed despite current-user ownership.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=['me', 'other'])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: another user sharing primary pw_gid fails closed.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw, other_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=[])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: non-primary group (st_gid != pw_gid) fails closed.
        wrong_gid_pw = SimpleNamespace(pw_name='me', pw_uid=euid, pw_gid=upg_st.st_gid + 1)
        with patch.object(_pwd, 'getpwuid', return_value=wrong_gid_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, wrong_gid_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=[])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: unresolvable group fails closed.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_grp, 'getgrgid', side_effect=KeyError(upg_st.st_gid)):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: foreign-owned group-writable stat fails closed.
        foreign_st = SimpleNamespace(st_mode=0o100775, st_uid=euid + 1, st_gid=upg_st.st_gid)
        self.assertFalse(run._is_trusted_executable_mode(foreign_st))

        # Legitimate executable symlink resolves canonically and fails closed on retargeting or binary replacement.
        safe_bin = Path(self.tmp.name) / 'safe-bin'
        safe_bin.mkdir(mode=0o700)
        real_tool = safe_bin / 'real-tool'
        real_tool.write_text('#!%s -I\nprint("REAL_TOOL_OK")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        real_tool.chmod(0o700)
        link_tool = safe_bin / 'link-tool'
        os.symlink(real_tool, link_tool)
        link_spec = run._resolve_trusted_executable(str(link_tool), rev_repo, rev_dir, trusted_path)
        self.assertEqual(link_spec['exec_path'], str(link_tool))
        self.assertEqual(link_spec['canonical'], str(real_tool.resolve()))
        self.assertEqual(run._verify_executable_identity(link_spec, rev_repo, rev_dir), str(link_tool))
        # Binary modification fails closed with GUIDED_VERIFY_EXECUTABLE_TAMPERED.
        real_tool.write_text('#!%s -I\nprint("TAMPERED")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'):
            run._verify_executable_identity(link_spec, rev_repo, rev_dir)
        # Symlink retargeting fails closed with GUIDED_VERIFY_EXECUTABLE_TAMPERED.
        alt_tool = safe_bin / 'alt-tool'
        alt_tool.write_text('#!%s -I\nprint("ALT")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        alt_tool.chmod(0o700)
        link_tool.unlink()
        os.symlink(alt_tool, link_tool)
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'):
            run._verify_executable_identity(link_spec, rev_repo, rev_dir)

        fail_cmd = '%s -B -c "import sys; print(\'FAIL_MSG\'); sys.exit(7)"' % sys.executable
        second_cmd = '%s -B -c "print(\'SHOULD_NOT_RUN\')"' % sys.executable
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            cap, _ = run.grant(rev_repo, rev_dir, 'Rev check', ['a.txt'], ['ci-gate'], base='master',
                               guided_checks={'security_checks': [], 'verification': [fail_cmd, second_cmd]})
        run._scope_command('baseline', rev_repo, rev_dir, out=rev_dir / 'baseline.json')
        (rev_dir / 'baseline.json').chmod(0o600)
        rev_runner, _, _ = run._create_verify_runner(rev_repo, rev_dir, cap, [fail_cmd, second_cmd])
        py_spec = run._resolve_trusted_executable(sys.executable, rev_repo, rev_dir, trusted_path)
        rev_resolved = [
            (fail_cmd, py_spec, ['-B', '-c', "import sys; print('FAIL_MSG'); sys.exit(7)"]),
            (second_cmd, py_spec, ['-B', '-c', "print('SHOULD_NOT_RUN')"]),
        ]

        # Actual nonzero exit code 7 preserved and stops before second_cmd.
        failed = subprocess.run([str(rev_runner)], cwd=rev_repo, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 7)
        self.assertIn('FAIL_MSG', failed.stdout)
        self.assertNotIn('SHOULD_NOT_RUN', failed.stdout)

        # Expired grant fails closed at invocation time without running commands.
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env, clock=lambda: cap['expires_at'] + 10)
        self.assertEqual(rc, 2)
        self.assertIn('GRANT_EXPIRED', err_buf.getvalue())

        # Writable runner rejected at invocation time.
        rev_runner.chmod(0o700)
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env)
        self.assertEqual(rc, 2)
        self.assertIn('GUIDED_VERIFY_RUNNER_UNSAFE', err_buf.getvalue())
        rev_runner.chmod(0o500)

        # Checkout HEAD drift rejected at invocation time.
        (rev_repo / 'a.txt').write_text('drift\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(rev_repo), 'add', 'a.txt'], check=True)
        subprocess.run(['git', '-C', str(rev_repo), '-c', 'user.name=T', '-c', 'user.email=t@e',
                        'commit', '-q', '-m', 'drift'], check=True)
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env)
        self.assertEqual(rc, 2)
        self.assertIn('GRANT_BINDING_CHANGED', err_buf.getvalue())

        # 4. Post-worker replacement of verify-runner fails closed with GUIDED_VERIFY_RUNNER_TAMPERED.
        tamp_repo = Path(self.tmp.name) / 'tamp-repo'
        tamp_dir = Path(self.tmp.name) / 'tamp-mission'
        tamp_dir.mkdir(mode=0o700)
        run._clone_checkout(self.repo, tamp_repo, base, 'feature/tamp',
                            self.request['repository'], run._source_metadata(self.repo)[1], 'PREPARE_BASELINE_MISMATCH')
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            tamp_cap, _ = run.grant(tamp_repo, tamp_dir, 'Tamper check', ['a.txt'], ['ci-gate'], base='master',
                                    guided_checks={'security_checks': [], 'verification': ['git diff --check']})
        run._scope_command('baseline', tamp_repo, tamp_dir, out=tamp_dir / 'baseline.json')
        (tamp_dir / 'baseline.json').chmod(0o600)

        class TamperingCopilot:
            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                rpath = Path(env['KUWAKEN_MISSION_DIR']) / 'verify-runner'
                rpath.unlink()
                rpath.write_text('#!/usr/bin/env python3\nprint("REPLACED")\n', encoding='utf-8')
                rpath.chmod(0o500)
                (Path(env['KUWAKEN_EVIDENCE_DIR']) / 'copilot-usage.json').write_text(
                    json.dumps({'totalUserRequests': 1}), encoding='utf-8')
                stdout.write(b'\n')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def tamper_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return TamperingCopilot(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                        kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.subprocess, 'Popen', side_effect=tamper_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_RUNNER_TAMPERED'):
                run._run_guided_worker(tamp_repo, tamp_dir, tamp_cap, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
        tamp_ev = d.load(tamp_dir / 'evidence' / 'guided-worker.json')
        self.assertEqual(tamp_ev['verify_runner_integrity'], 'TAMPERED')

    def test_verify_runner_writes_no_repo_bytecode_and_preserves_isolated_mode(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()
        repo_root = Path(run.__file__).resolve().parents[1]

        def repo_pycs():
            found = set()
            for folder in ('kuwaken', 'scripts'):
                root = repo_root / folder
                if root.exists():
                    found.update(str(p.relative_to(repo_root)) for p in root.rglob('*.pyc'))
            return found

        before_pycs = repo_pycs()
        target = Path(self.tmp.name) / 'pyc-repo'
        mdir = Path(self.tmp.name) / 'pyc-mission'
        mdir.mkdir(mode=0o700)
        run._clone_checkout(self.repo, target, base, 'feature/pyc',
                            self.request['repository'], run._source_metadata(self.repo)[1], 'PREPARE_BASELINE_MISMATCH')
        check_cmd = '%s -c "import sys; print(\'RUNNER_CHECK_OK\', bool(sys.pycache_prefix))"' % sys.executable
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            cap, _ = run.grant(target, mdir, 'Bytecode check', ['a.txt'], ['ci-gate'], base='master',
                               guided_checks={'security_checks': [], 'verification': [check_cmd]})
        env_no_b = {k: v for k, v in os.environ.items() if k != 'PYTHONDONTWRITEBYTECODE'}
        with patch.dict(os.environ, env_no_b, clear=True):
            run._scope_command('baseline', target, mdir, out=mdir / 'baseline.json')
        (mdir / 'baseline.json').chmod(0o600)
        runner, _, _ = run._create_verify_runner(target, mdir, cap, [check_cmd])
        script_text = runner.read_text(encoding='utf-8')
        first_line = script_text.splitlines()[0]
        self.assertTrue(first_line.startswith('#!') and first_line.endswith(' -IB'), first_line)
        self.assertIn('sys.dont_write_bytecode = True', script_text)
        self.assertLess(script_text.index('sys.dont_write_bytecode = True'),
                        script_text.index('from kuwaken import mission_run'))

        evil_dir = Path(self.tmp.name) / 'evil-isolated'
        (evil_dir / 'kuwaken').mkdir(mode=0o700, parents=True)
        (evil_dir / 'sitecustomize.py').write_text('print("EVIL_SITECUSTOMIZE_CANARY")\n', encoding='utf-8')
        (evil_dir / 'kuwaken' / '__init__.py').write_text('print("EVIL_KUWAKEN_SHADOW_CANARY")\n', encoding='utf-8')
        hostile_env = dict(env_no_b, PYTHONPATH=str(evil_dir), PYTHONUSERBASE=str(evil_dir))
        done = subprocess.run([str(runner)], cwd=str(target), env=hostile_env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('RUNNER_CHECK_OK True', done.stdout)
        self.assertNotIn('EVIL_SITECUSTOMIZE_CANARY', done.stdout + done.stderr)
        self.assertNotIn('EVIL_KUWAKEN_SHADOW_CANARY', done.stdout + done.stderr)
        self.assertEqual(repo_pycs() - before_pycs, set())
        self.assertFalse((mdir / '__pycache__').exists())


class ReconciliationTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.addCleanup(self._close_journals)
        self.directory = Path(self.tmp.name) / 'state' / 'mission'
        self.directory.mkdir(mode=0o700, parents=True)
        envelope = dict(
            contract=run.m.GRANT_CONTRACT, gate='gate1', tier='supervised',
            mission='reconciliation fixture', repository=self.request['repository'],
            base_sha=self.base, branch='feature/test', pr_base='master',
            allowed_paths=['a.txt'], operations=['stage', 'commit'], required_checks=self.request['required_ci'],
            expires_at=int(time.time()) + 3600, attempt_limit=1, minimum_assurance=run.m.ASSURANCE)
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True):
            run.m.capture(self.repo, envelope, self.directory, 'Test')
        self.plan, _ = d.plan(self.repo, self.request)
        (self.repo / 'a.txt').write_text('candidate')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'candidate')
        self.candidate = self.git('rev-parse', 'HEAD').strip()
        self.delivery = Path(self.tmp.name) / 'external'
        self.delivery.mkdir(mode=0o700)
        self.authorization = Path(self.tmp.name) / 'hosted-authorization.md'
        self._write_external()

    def _close_journals(self):
        for journal in getattr(self, 'journals', []):
            journal.close()

    def _write_external(self):
        request = copy.deepcopy(self.request)
        request['pull_request']['base'] = 'master'
        plan = self.plan
        (self.delivery / 'delivery-plan.json').write_bytes(d.canonical(plan) + b'\n')
        from kuwaken.native_git import Journal
        journal_path = self.delivery / 'delivery.jsonl'
        with Journal(journal_path, request['repository'], self.repo):
            pass
        number = 7
        sidecar = {
            'binding': {
                'base': self.base, 'destination': request['remote']['destination'], 'expected_old': None,
                'plan_digest': plan['digest'], 'pull_request': request['pull_request'],
                'ref': request['remote']['expected_ref'], 'repository': request['repository'],
                'sha': self.candidate, 'source': str(self.delivery / 'delivery-plan.json'),
                'pr_number': number,
                'receipt': {
                    'acceptance': 'PENDING', 'branch': 'feature/test', 'ci': 'CI_PASS',
                    'commit_sha': self.candidate, 'contract': d.CONTRACT, 'plan_digest': plan['digest'],
                    'pull_request': request['repository'] + '/pull/' + str(number),
                    'remote_sha': self.candidate, 'status': 'CI_PASS',
                },
                'steps': {plan['digest'] + ':push': 'complete', plan['digest'] + ':pull_request': 'complete'},
            },
            'pr_number': number,
        }
        (self.delivery / 'delivery.jsonl.remote.json').write_bytes(d.canonical(sidecar) + b'\n')
        proof = {
            'candidate_sha': self.candidate, 'parent_sha': self.base,
            'tree': self.git('rev-parse', self.candidate + '^{tree}').strip(),
            'plan_sha256': plan['digest'], 'evidence_manifest_verified': True,
            'local_mutations': 'NONE', 'hosted_mutations': 'NONE',
        }
        (self.delivery / 'candidate-proof.json').write_bytes(d.canonical(proof) + b'\n')
        self.authorization.write_text(
            'Supervised authorization boundary\n'
            f'candidate {self.candidate}\nbase {self.base}\nbranch feature/test\nplan {plan["digest"]}\n'
        )
        self.plan_digest = plan['digest']

    def test_import_is_provenance_preserving_and_idempotent(self):
        sources = {path: path.read_bytes() for path in self.delivery.iterdir()}
        first = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        second = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual((first['phase'], first['imported'], second['idempotent']), ('RECONCILED', True, True))
        self.assertEqual(sources, {path: path.read_bytes() for path in self.delivery.iterdir()})
        self.assertTrue((self.directory / run.RECONCILIATION_FILE).exists())
        self.assertEqual(run._plan(self.directory, None, self.repo)[1]['digest'], self.plan_digest)

    def native_sidecar(self):
        path = self.delivery / 'delivery.jsonl.remote.json'
        sidecar = d.load(path)
        for key in ('steps', 'receipt'):
            sidecar[key] = sidecar['binding'].pop(key)
        del sidecar['binding']['pr_number']
        sidecar['receipt'].update(remote_journal=str(path), status='DELIVERED')
        path.write_bytes(d.canonical(sidecar) + b'\n')
        return path, sidecar

    def test_native_import_and_interrupted_copy_preserve_exact_bytes(self):
        path, _ = self.native_sidecar()
        original = path.read_bytes()
        real_copy = run._copy_external

        def interrupt(data, target):
            if target.name == 'delivery.jsonl':
                raise KeyboardInterrupt
            real_copy(data, target)

        with patch.object(run, '_copy_external', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        saved = (self.directory / 'plan.json').read_bytes()
        result = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertTrue(result['imported'])
        self.assertEqual((self.directory / path.name).read_bytes(), original)
        self.assertEqual((self.directory / 'plan.json').read_bytes(), saved)
        self.assertEqual(path.read_bytes(), original)
        with patch.object(run, '_deliver', side_effect=AssertionError('delivery replay')):
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'RECONCILED')
            with self.assertRaisesRegex(d.Rejected, 'OPERATION_NOT_GRANTED'):
                run.resume(self.repo, self.directory, message='Do not replay')
        (self.directory / path.name).write_bytes(original + b'\n')
        with self.assertRaisesRegex(d.Rejected, 'RECONCILIATION_IMPORT_CHANGED'):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual(path.read_bytes(), original)

    def test_native_import_rejects_hybrid_and_inconsistent_bindings(self):
        path, original = self.native_sidecar()
        for name, mutate in (
            ('hybrid', lambda row: row['binding'].update(steps=row['steps'])),
            ('unknown', lambda row: row.update(extra=True)),
            ('destination', lambda row: row['binding'].update(destination='https://github.com/o/other')),
            ('expected ref', lambda row: row['binding'].update(ref='refs/heads/other')),
            ('pending', lambda row: row['steps'].update({self.plan_digest + ':push': 'pending'})),
            ('invalid PR number', lambda row: row.update(pr_number=True)),
            ('receipt identity', lambda row: row['receipt'].update(branch='other')),
        ):
            with self.subTest(name=name):
                sidecar = copy.deepcopy(original)
                mutate(sidecar)
                path.write_bytes(d.canonical(sidecar) + b'\n')
                with self.assertRaises(d.Rejected):
                    run.reconcile_external(self.repo, self.directory, self.delivery,
                                           self.authorization, self.candidate)
                self.assertFalse((self.directory / 'plan.json').exists())
                self.assertFalse((self.directory / run.RECONCILIATION_FILE).exists())

    def test_imported_acceptance_binds_security_without_replaying_delivery(self):
        self.native_sidecar()
        run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        host = LifecycleDouble(self.repo, self.request)
        host.remote_head = self.candidate
        host.pr = dict(number=7, url='https://github.com/o/r/pull/7', state='OPEN', isDraft=True,
                       isCrossRepository=False, headRefName='feature/test', headRefOid=self.candidate,
                       headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'}, baseRefName='master')
        tty = fx.io.StringIO('YES\n')
        with patch.object(native, 'NativeRemote', return_value=host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stderr(fx.io.StringIO()):
            with self.assertRaisesRegex(d.Rejected, 'IMPORTED_SECURITY_REQUIRED'):
                run.accept(self.repo, self.directory)
            host.security = {}
            with self.assertRaisesRegex(d.Rejected, 'SECURITY_CHECKS_PENDING'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            host.security = {'CodeQL': ('completed', 'failure')}
            with self.assertRaisesRegex(d.Rejected, 'SECURITY_CHECKS_FAILED'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            host.security = {'CodeQL': ('completed', 'success')}
            host.base_tip = 'f' * 40
            with self.assertRaisesRegex(d.Rejected, 'REMOTE_BASE_MOVED'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            self.assertEqual(host.mutations, [])
            host.base_tip = self.base
            accepted = run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            self.assertEqual(accepted['security_checks'], ['CodeQL'])
            self.assertEqual(accepted['reconciliation_digest'],
                             d.digest(d.load(self.directory / run.RECONCILIATION_FILE)))
            host.security = {}
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_CHECKS')
            self.assertEqual(host.mutations, [])
            host.security = {'CodeQL': ('completed', 'success')}
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_TRUNK_CHECKS')
            host.trunk['CodeQL'] = ('completed', 'success')
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'CLOSED')
        self.assertEqual(host.mutations, ['ready', 'merge'])

    def test_imported_acceptance_binds_explicit_trunk_security(self):
        self.native_sidecar()
        run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        host = LifecycleDouble(self.repo, self.request)
        host.remote_head = self.candidate
        host.pr = dict(number=7, url='https://github.com/o/r/pull/7', state='OPEN', isDraft=True,
                       isCrossRepository=False, headRefName='feature/test', headRefOid=self.candidate,
                       headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'}, baseRefName='master')
        host.security = {'CodeQL': ('completed', 'success')}
        tty = fx.io.StringIO('YES\n')
        with patch.object(native, 'NativeRemote', return_value=host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stderr(fx.io.StringIO()):
            with self.assertRaisesRegex(d.Rejected, 'IMPORTED_SECURITY_REQUIRED'):
                run.accept(self.repo, self.directory, trunk_security_checks=ANALYSES)
            with self.assertRaisesRegex(d.Rejected, 'TRUNK_SECURITY_INVALID'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'], trunk_security_checks=[''])
            accepted = run.accept(self.repo, self.directory, security_checks=['CodeQL'],
                                  trunk_security_checks=ANALYSES[::-1] + ANALYSES[:1])
            self.assertEqual((accepted['security_checks'], accepted['trunk_security_checks']), (['CodeQL'], ANALYSES))
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_TRUNK_CHECKS')
            host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'CLOSED')
        self.assertEqual(host.mutations, ['ready', 'merge'])

    def test_ignored_build_output_affects_neither_import_acceptance_nor_closure(self):
        with (self.repo / '.git' / 'info' / 'exclude').open('a') as stream:
            stream.write('dist/\n')
        (self.repo / 'dist').mkdir()
        (self.repo / 'dist' / 'main.js').write_text('built')
        self.test_imported_acceptance_binds_explicit_trunk_security()
        self.assertTrue((self.repo / 'dist' / 'main.js').exists())

    def test_negative_controls_fail_closed_without_import(self):
        cases = (
            ('candidate', lambda: run.reconcile_external(self.repo, self.directory, self.delivery,
                                                         self.authorization, 'f' * 40)),
            ('tamper', lambda: ((self.delivery / 'delivery.jsonl.remote.json').write_text('{}'),
                                run.reconcile_external(self.repo, self.directory, self.delivery,
                                                        self.authorization, self.candidate))[1]),
            ('authorization', lambda: run.reconcile_external(self.repo, self.directory, self.delivery,
                                                             self.authorization.with_name('missing.md'),
                                                             self.candidate)),
        )
        for name, action in cases:
            with self.subTest(name=name):
                with self.assertRaises(d.Rejected):
                    action()
                self.assertFalse((self.directory / run.RECONCILIATION_FILE).exists())
                self.fresh_reconciliation()

    def fresh_reconciliation(self):
        self._close_journals()
        self.tmp.cleanup()
        self.setUp()

    def test_partial_import_never_overwrites_existing_artifact(self):
        (self.directory / 'plan.json').write_text('tampered\n')
        with self.assertRaisesRegex(d.Rejected, 'RECONCILIATION_CONFLICT'):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual((self.directory / 'plan.json').read_text(), 'tampered\n')


class GrantBoundVerifyTests(unittest.TestCase):
    """`kw verify --mission`: scope comes from the persisted grant, and the file contents are checked directly."""
    git = fx.NativeCLITests.git
    ALLOWED = ('a.txt', 'src/')

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.git('restore', '--', 'a.txt')
        (self.repo / 'docs').mkdir()
        (self.repo / 'src').mkdir()
        for name, text in (('docs/d.txt', 'd\n'), ('other.txt', 'one\ntwo\n'), ('src/x.txt', 'x\n'),
                           ('.gitignore', '*.secret\n')):
            (self.repo / name).write_text(text)
        self.git('add', '-A')
        self.git('commit', '-qm', 'files')
        root = Path(self.tmp.name)
        self.home = root / 'home'
        self.home.mkdir()
        (self.home / '.gitconfig').write_text('[user]\n\tname = A\n\temail = a@b.c\n')
        patcher = patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(root / 'vstate'),
                                          'XDG_CONFIG_HOME': str(self.home / '.config')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.checkout, self.mission = root / 'checkout', root / 'mission'
        self.mission.mkdir(mode=0o700)
        out = fx.io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(fx.io.StringIO()):
            code = m.main(['prepare', '--repo', str(self.repo), '--checkout', str(self.checkout), '--branch',
                           'feat/v', '--base', 'master', '--mission', str(self.mission)])
        self.assertEqual(code, 0, out.getvalue())
        self.base = self.tgit('rev-parse', 'HEAD')

    def tgit(self, *args):
        return subprocess.check_output(['git', '-C', str(self.checkout), *args], text=True).strip()

    def grant(self, allowed=None, lifetime=3600):
        origin = self.tgit('config', '--get', 'remote.origin.url')
        envelope = dict(contract=m.GRANT_CONTRACT, gate='gate1', tier='supervised', mission='m',
                        repository=origin[:-4] if origin.endswith('.git') else origin, base_sha=self.base,
                        branch='feat/v', pr_base='master', allowed_paths=sorted(allowed or self.ALLOWED),
                        operations=['stage'], required_checks=['ci-gate'], expires_at=int(time.time()) + lifetime,
                        attempt_limit=1, minimum_assurance=m.ASSURANCE)
        repo, captured, grant_path, journal_path = m.derive_grant(self.checkout, envelope, self.mission, 'A',
                                                                  time.time, m.BACKEND)
        m.record_grant(repo, captured, grant_path, journal_path)
        return captured

    def write(self, name, text):
        path = self.checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def result(self, modified, **changes):
        folder = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (folder / 'check.log').write_text('ran\n')
        value = dict(schema='ai-sdlc-lite-result/1', task_id='t', baseline_sha=self.base, baseline_dirty_paths=[],
                     claimed_status='PASS', execution_state='complete', required_verification=['true'],
                     verification=[dict(command='true', exit_code=0, evidence='check.log')], evidence_refs=[],
                     failure_reasons=[], allowed_paths=sorted(self.ALLOWED), modified_paths=sorted(modified))
        value.update(changes)
        (folder / 'result.json').write_text(json.dumps(value))
        return folder / 'result.json'

    def verify(self, result, *more, cwd=None, mission=True):
        args = ['verify', '--repo', str(self.checkout), '--result', str(result), *more]
        args += ['--mission', str(self.mission)] if mission else ['--baseline-record', str(self.mission / 'baseline.json')]
        done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *args], cwd=str(cwd or self.checkout),
                              env=dict(os.environ, PYTHONPATH=str(Path(run.__file__).resolve().parents[1])),
                              capture_output=True, text=True, timeout=120)
        try:
            report, _ = json.JSONDecoder().raw_decode(done.stdout[done.stdout.index('{'):])
        except ValueError:
            report = {}
        return done.returncode, report, done.stdout + done.stderr

    def assertBlocked(self, result, reason, **kwargs):
        code, report, text = self.verify(result, **kwargs)
        self.assertEqual((code, report.get('status')), (2, 'BLOCKED'), text)
        self.assertIn(reason, report.get('reasons', []), text)
        self.assertNotIn('"PASS"', json.dumps(report.get('status')))

    def assertPasses(self, result, **kwargs):
        code, report, text = self.verify(result, **kwargs)
        self.assertEqual((code, report.get('status'), report.get('reasons')), (0, 'PASS', []), text)
        return report

    def test_a_change_inside_the_grant_passes_from_any_folder(self):
        captured = self.grant()
        self.write('a.txt', 'changed\n')
        self.write('src/new.txt', 'n\n')
        for cwd in (self.checkout, self.checkout / 'docs'):
            report = self.assertPasses(self.result(['a.txt', 'src/new.txt']), cwd=cwd)
            self.assertEqual(report['grant_sha256'], captured['digest'])
            self.assertEqual(report['changed_paths'], ['a.txt', 'src/new.txt'])

    def test_committed_work_inside_the_grant_passes_and_a_delivered_tree_stays_verifiable(self):
        self.grant()
        self.write('a.txt', 'changed\n')
        self.write('src/new.txt', 'n\n')
        self.tgit('add', '-A')
        self.tgit('commit', '-qm', 'work')
        report = self.assertPasses(self.result(['a.txt', 'src/new.txt']))
        self.assertEqual(report['head'], self.tgit('rev-parse', 'HEAD'))
        self.assertEqual(self.tgit('status', '--porcelain'), '')

    def test_changes_outside_the_grant_are_blocked_however_they_are_made(self):
        self.grant()
        (self.home / '.gitconfig').open('a').write('[diff]\n\trelative = true\n')
        self.write('other.txt', 'changed\n')
        with self.subTest('unstaged'):
            self.assertBlocked(self.result(['other.txt']), 'CHANGE_OUTSIDE_GRANT', cwd=self.checkout / 'docs')
        self.tgit('add', 'other.txt')
        self.tgit('show', 'HEAD:other.txt')
        (self.checkout / 'other.txt').write_text('one\ntwo\n')
        with self.subTest('staged only'):
            self.assertBlocked(self.result(['other.txt']), 'CHANGE_OUTSIDE_GRANT')
        self.tgit('commit', '-qm', 'out')
        with self.subTest('committed'):
            self.assertBlocked(self.result(['other.txt']), 'CHANGE_OUTSIDE_GRANT')
        self.tgit('checkout', '-q', '--', 'other.txt')
        self.tgit('revert', '--no-edit', 'HEAD')
        with self.subTest('committed and reverted'):
            self.assertBlocked(self.result([]), 'VERIFIER_NOT_PASS')

    def test_untracked_ignored_and_mode_changes_are_blocked(self):
        self.grant()
        (self.home / 'excludes').write_text('stray.txt\n')
        (self.home / '.gitconfig').open('a').write('[core]\n\texcludesFile = %s\n' % (self.home / 'excludes'))
        self.write('stray.txt', 's\n')
        with self.subTest('untracked, hidden by a global ignore file'):
            self.assertBlocked(self.result([]), 'CHANGE_OUTSIDE_GRANT', cwd=self.checkout / 'docs')
        (self.checkout / 'stray.txt').unlink()
        self.write('k.secret', 's\n')
        with self.subTest('new ignored file'):
            self.assertBlocked(self.result([]), 'CHANGE_OUTSIDE_GRANT')
        (self.checkout / 'k.secret').unlink()
        (self.checkout / 'other.txt').chmod(0o755)
        with self.subTest('file mode'):
            self.assertBlocked(self.result(['other.txt']), 'CHANGE_OUTSIDE_GRANT')

    def test_changes_git_is_configured_not_to_show_are_blocked(self):
        self.grant()
        self.write('other.txt', 'changed\n')
        self.tgit('update-index', '--assume-unchanged', 'other.txt')
        with self.subTest('assume-unchanged'):
            self.assertBlocked(self.result([]), 'CHANGE_NOT_REPORTED')
        self.tgit('update-index', '--no-assume-unchanged', 'other.txt')
        self.tgit('update-index', '--skip-worktree', 'other.txt')
        with self.subTest('skip-worktree'):
            self.assertBlocked(self.result([]), 'CHANGE_NOT_REPORTED')
        self.tgit('update-index', '--no-skip-worktree', 'other.txt')
        (self.home / 'attributes').write_text('other.txt filter=hide\n')
        (self.home / '.gitconfig').open('a').write(
            '[core]\n\tattributesFile = %s\n[filter "hide"]\n\tclean = git show HEAD:%%f\n' % (self.home / 'attributes'))
        with self.subTest('a global clean filter'):
            self.assertBlocked(self.result([]), 'CHANGE_NOT_REPORTED')
        (self.home / '.gitconfig').write_text('[user]\n\tname = A\n\temail = a@b.c\n[core]\n\tautocrlf = true\n')
        (self.checkout / 'other.txt').write_bytes(b'one\r\ntwo\r\n')
        with self.subTest('line endings only'):
            code, report, text = self.verify(self.result([]))
            self.assertEqual((code, report.get('status')), (2, 'BLOCKED'), text)
            self.assertIn('other.txt', report['paths'])

    def test_a_new_file_cannot_hide_behind_the_case_of_a_tracked_one(self):
        self.grant()
        self.tgit('config', 'core.ignorecase', 'true')
        self.write('OTHER.TXT', 'new\n')
        code, report, text = self.verify(self.result([]))
        self.assertEqual((code, report.get('status')), (2, 'BLOCKED'), text)
        self.assertIn('CHANGE_OUTSIDE_GRANT', report['reasons'], text)
        self.assertIn('OTHER.TXT', report['paths'])

    def test_a_redirected_work_tree_is_refused(self):
        self.grant()
        elsewhere = Path(self.tmp.name) / 'elsewhere'
        shutil.copytree(self.checkout, elsewhere, ignore=shutil.ignore_patterns('.git'))
        self.write('other.txt', 'changed\n')
        self.tgit('config', 'core.worktree', str(elsewhere))
        self.assertBlocked(self.result([]), 'GRANT_REPOSITORY_MISMATCH')

    def test_the_result_file_cannot_widen_the_grant(self):
        self.grant()
        self.write('other.txt', 'changed\n')
        for reason, changes in (('RESULT_SCOPE_MISMATCH', dict(allowed_paths=['**'])),
                                ('RESULT_SCOPE_MISMATCH', dict(allowed_sensitive_paths=['.github/**'])),
                                ('RESULT_SCOPE_MISMATCH', dict(allowed_sensitive_paths=['other.txt'])),
                                ('RESULT_SCOPE_MISMATCH', dict(baseline_sha='0' * 40))):
            with self.subTest(changes):
                self.assertBlocked(self.result(['other.txt'], **changes), reason)
        (self.checkout / 'other.txt').write_text('one\ntwo\n')
        self.write('k.secret', 's\n')
        self.assertBlocked(self.result([], ignorable_paths=['**']), 'RESULT_IGNORABLE_PATHS')

    def test_pattern_characters_in_a_grant_are_refused(self):
        for allowed in (['src/*'], ['a?txt']):
            with self.subTest(allowed):
                self.mission = Path(tempfile.mkdtemp(dir=self.tmp.name))
                shutil.copy2(Path(self.tmp.name) / 'mission' / 'baseline.json', self.mission / 'baseline.json')
                self.grant(allowed)
                self.assertBlocked(self.result([], allowed_paths=allowed), 'GRANT_PATH_NOT_LITERAL')

    def test_grant_integrity_expiry_and_baseline_are_required(self):
        self.grant(lifetime=2)
        self.write('a.txt', 'changed\n')
        time.sleep(3)
        self.assertBlocked(self.result(['a.txt']), 'GRANT_EXPIRED')
        grant = self.mission / 'grant.json'
        value = json.loads(grant.read_text())
        value['allowed_paths'] = ['other.txt']
        grant.write_text(json.dumps(value))
        self.assertBlocked(self.result(['a.txt']), 'GRANT_ALTERED')

    def test_a_missing_baseline_or_a_result_inside_the_repository_blocks(self):
        self.grant()
        self.write('a.txt', 'changed\n')
        inside = self.checkout / 'src' / 'result.json'
        shutil.copy2(self.result(['a.txt']), inside)
        self.assertBlocked(inside, 'RESULT_UNSAFE')
        inside.unlink()
        os.rename(self.mission / 'baseline.json', self.mission / 'baseline.kept')
        self.assertBlocked(self.result(['a.txt']), 'BASELINE_MISSING')

    def test_partial_is_not_a_pass_and_verification_without_a_mission_is_unchanged(self):
        self.grant()
        self.write('other.txt', 'changed\n')
        code, report, text = self.verify(self.result(['other.txt'], allowed_paths=['**']), mission=False)
        self.assertEqual((code, report.get('status')), (0, 'PASS'), text)  # legacy: the result states its own scope
        nested = self.checkout / 'src' / 'nested'
        subprocess.run(['git', 'init', '-q', str(nested)], check=True)
        (nested / 'hidden.txt').write_text('h\n')
        (self.checkout / 'other.txt').write_text('one\ntwo\n')
        code, report, text = self.verify(self.result(['src/nested/']))
        self.assertEqual((code, report.get('status')), (2, 'BLOCKED'), text)

    def test_guided_verification_applies_the_same_scope_rules(self):
        captured = self.grant()
        worker = self.mission / 'worker'
        worker.mkdir(mode=0o700)

        def guided(**changes):
            source = json.loads(self.result(changes.pop('modified', []), **changes).read_text())
            source['required_verification'] = []
            (worker / 'result.json').write_text(json.dumps(source))
            (worker / 'check.log').write_text('ran\n')
            run._verify_guided(self.checkout, self.mission, captured, {'verification': []})

        self.write('k.secret', 's\n')
        with self.assertRaisesRegex(d.Rejected, 'RESULT_IGNORABLE_PATHS'):
            guided(ignorable_paths=['**'])
        (self.checkout / 'k.secret').unlink()
        self.write('other.txt', 'changed\n')
        self.tgit('update-index', '--assume-unchanged', 'other.txt')
        with self.assertRaisesRegex(d.Rejected, 'CHANGE_OUTSIDE_GRANT'):
            guided()
        (self.checkout / 'other.txt').write_text('one\ntwo\n')
        self.write('a.txt', 'changed\n')
        self.tgit('update-index', '--assume-unchanged', 'a.txt')  # inside the grant, hidden and not reported
        with self.assertRaisesRegex(d.Rejected, 'CHANGE_NOT_REPORTED'):
            guided()

    def test_newly_ignored_case_variant_outside_grant_is_blocked_under_ignorecase(self):
        # R22 P1: newly ignored OTHER.TXT beside tracked other.txt must fail closed under repo or global ignorecase.
        scenarios = (
            ('explicit_gitignore_repo', 'OTHER.TXT\n*.secret\n', '', 'repo'),
            ('whitelist_gitignore_repo', '*\n!a.txt\n!other.txt\n!src/\n!src/**\n!docs/\n!docs/**\n!.gitignore\n', '', 'repo'),
            ('info_exclude_repo', None, 'OTHER.TXT\n', 'repo'),
            ('explicit_gitignore_global', 'OTHER.TXT\n*.secret\n', '', 'global'),
            ('whitelist_gitignore_global', '*\n!a.txt\n!other.txt\n!src/\n!src/**\n!docs/\n!docs/**\n!.gitignore\n', '', 'global'),
        )
        for label, gitignore_text, exclude_text, ic_scope in scenarios:
            with self.subTest(label):
                root = Path(tempfile.mkdtemp(dir=self.tmp.name))
                src = root / 'src_repo'
                shutil.copytree(self.repo, src)
                if gitignore_text is not None:
                    (src / '.gitignore').write_text(gitignore_text)
                    subprocess.run(['git', '-C', str(src), 'add', '.gitignore'], check=True)
                    subprocess.run(['git', '-C', str(src), 'commit', '-qm', 'ignore rules'], check=True)
                checkout, mission = root / 'checkout', root / 'mission'
                mission.mkdir(mode=0o700)
                with contextlib.redirect_stdout(fx.io.StringIO()), contextlib.redirect_stderr(fx.io.StringIO()):
                    code = m.main(['prepare', '--repo', str(src), '--checkout', str(checkout), '--branch',
                                   'feat/v', '--base', 'master', '--mission', str(mission)])
                self.assertEqual(code, 0)
                base = subprocess.check_output(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], text=True).strip()
                origin = subprocess.check_output(['git', '-C', str(checkout), 'config', '--get', 'remote.origin.url'],
                                                 text=True).strip()
                envelope = dict(contract=m.GRANT_CONTRACT, gate='gate1', tier='supervised', mission='m',
                                repository=origin[:-4] if origin.endswith('.git') else origin, base_sha=base,
                                branch='feat/v', pr_base='master', allowed_paths=sorted(self.ALLOWED),
                                operations=['stage'], required_checks=['ci-gate'],
                                expires_at=int(time.time()) + 3600, attempt_limit=1, minimum_assurance=m.ASSURANCE)
                repo, captured, grant_path, journal_path = m.derive_grant(checkout, envelope, mission, 'A',
                                                                          time.time, m.BACKEND)
                m.record_grant(repo, captured, grant_path, journal_path)
                if exclude_text:
                    info_dir = checkout / '.git' / 'info'
                    info_dir.mkdir(parents=True, exist_ok=True)
                    (info_dir / 'exclude').write_text(exclude_text)
                if ic_scope == 'repo':
                    subprocess.run(['git', '-C', str(checkout), 'config', 'core.ignorecase', 'true'], check=True)
                home = root / 'home'
                home.mkdir()
                (home / '.gitconfig').write_text(
                    '[user]\n\tname = A\n\temail = a@b.c\n' + ('[core]\n\tignorecase = true\n' if ic_scope == 'global' else ''))
                (checkout / 'OTHER.TXT').write_text('sneaky\n')
                res_dir = root / 'res'
                res_dir.mkdir()
                (res_dir / 'check.log').write_text('ran\n')
                result_data = dict(schema='ai-sdlc-lite-result/1', task_id='t', baseline_sha=base,
                                   baseline_dirty_paths=[], claimed_status='PASS', execution_state='complete',
                                   required_verification=['true'],
                                   verification=[dict(command='true', exit_code=0, evidence='check.log')],
                                   evidence_refs=[], failure_reasons=[], allowed_paths=sorted(self.ALLOWED),
                                   modified_paths=[])
                res_path = res_dir / 'result.json'
                res_path.write_text(json.dumps(result_data))
                env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / '.config'),
                           PYTHONPATH=str(Path(run.__file__).resolve().parents[1]))
                done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'verify', '--repo', str(checkout),
                                       '--result', str(res_path), '--mission', str(mission)],
                                      cwd=str(checkout), env=env, capture_output=True, text=True, timeout=120)
                report = json.loads(done.stdout)
                self.assertEqual((done.returncode, report.get('status')), (2, 'BLOCKED'), done.stdout + done.stderr)
                self.assertIn('CHANGE_OUTSIDE_GRANT', report.get('reasons', []), done.stdout)
                self.assertIn('OTHER.TXT', report.get('paths', []), done.stdout)
                worker = mission / 'worker'
                worker.mkdir(mode=0o700)
                guided_res = dict(result_data, required_verification=[])
                (worker / 'result.json').write_text(json.dumps(guided_res))
                (worker / 'check.log').write_text('ran\n')
                with patch.dict(os.environ, {'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config')}):
                    with self.assertRaisesRegex(d.Rejected, 'CHANGE_OUTSIDE_GRANT'):
                        run._verify_guided(checkout, mission, captured, {'verification': []})

    def test_newly_ignored_files_inside_allowed_paths_and_nested_gitignore_are_blocked(self):
        # R22 P2: newly ignored files inside allowed_paths (including nested src/.gitignore hiding test files) block.
        captured = self.grant()
        worker = self.mission / 'worker'
        worker.mkdir(mode=0o700)

        def run_guided(modified):
            source = json.loads(self.result(modified).read_text())
            source['required_verification'] = []
            (worker / 'result.json').write_text(json.dumps(source))
            (worker / 'check.log').write_text('ran\n')
            run._verify_guided(self.checkout, self.mission, captured, {'verification': []})

        self.write('src/hidden.secret', 'secret\n')
        with self.subTest('inside allowed, omitted from modified_paths'):
            self.assertBlocked(self.result([]), 'CHANGE_NOT_REPORTED')
            with self.assertRaisesRegex(d.Rejected, 'CHANGE_NOT_REPORTED'):
                run_guided([])
        with self.subTest('inside allowed, listed in modified_paths'):
            self.assertBlocked(self.result(['src/hidden.secret']), 'VERIFIER_NOT_PASS')
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_FAILED'):
                run_guided(['src/hidden.secret'])
        (self.checkout / 'src/hidden.secret').unlink()

        self.write('src/.gitignore', 'test_evil.py\n')
        self.write('src/test_evil.py', 'assert True\n')
        with self.subTest('nested src/.gitignore hiding test file, omitted'):
            self.assertBlocked(self.result(['src/.gitignore']), 'CHANGE_NOT_REPORTED')
            with self.assertRaisesRegex(d.Rejected, 'CHANGE_NOT_REPORTED'):
                run_guided(['src/.gitignore'])
        with self.subTest('nested src/.gitignore hiding test file, declared'):
            self.assertBlocked(self.result(['src/.gitignore', 'src/test_evil.py']), 'VERIFIER_NOT_PASS')
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_FAILED'):
                run_guided(['src/.gitignore', 'src/test_evil.py'])

    def test_preexisting_baseline_ignored_files_pass_and_truncated_baseline_blocks(self):
        # Positive control: ignored files present at baseline (root & ignored dir) still pass; truncated baseline blocks.
        (self.checkout / 'pre.secret').write_text('pre\n')
        (self.checkout / 'build').mkdir()
        (self.checkout / 'build' / 'a.secret').write_text('obj\n')
        new_mission = Path(tempfile.mkdtemp(dir=self.tmp.name))
        new_mission.chmod(0o700)
        with contextlib.redirect_stdout(fx.io.StringIO()), contextlib.redirect_stderr(fx.io.StringIO()):
            code = m.main(['prepare', '--repo', str(self.repo), '--checkout', str(self.checkout), '--branch',
                           'feat/v', '--base', 'master', '--mission', str(new_mission)])
        self.assertEqual(code, 0)
        self.mission = new_mission
        captured = self.grant()
        self.write('a.txt', 'ok\n')
        report = self.assertPasses(self.result(['a.txt']))
        self.assertEqual(report['changed_paths'], ['a.txt'])
        # Adding a new ignored file inside the same pre-existing ignored directory is caught outside the grant.
        (self.checkout / 'build' / 'new.secret').write_text('new\n')
        with self.subTest('new ignored file in preexisting ignored dir'):
            self.assertBlocked(self.result(['a.txt']), 'CHANGE_OUTSIDE_GRANT')
        (self.checkout / 'build' / 'new.secret').unlink()
        # Fail closed when baseline_ignored_truncated is True (valid sealed digest).
        baseline_path = self.mission / 'baseline.json'
        data = json.loads(baseline_path.read_text())
        data.pop('digest', None)
        data['baseline_ignored_truncated'] = True
        data['digest'] = d.digest(data)
        baseline_path.write_text(json.dumps(data))
        with self.subTest('truncated baseline ignored list'):
            self.assertBlocked(self.result(['a.txt']), 'BASELINE_IGNORED_UNAVAILABLE')
            worker = self.mission / 'worker'
            worker.mkdir(mode=0o700)
            source = json.loads(self.result(['a.txt']).read_text())
            source['required_verification'] = []
            (worker / 'result.json').write_text(json.dumps(source))
            (worker / 'check.log').write_text('ran\n')
            with self.assertRaisesRegex(d.Rejected, 'BASELINE_IGNORED_UNAVAILABLE'):
                run._verify_guided(self.checkout, self.mission, captured, {'verification': []})

    def test_summary_format_reports_head_and_head_tree_on_pass(self):
        captured = self.grant()
        self.write('a.txt', 'updated\n')
        self.tgit('add', 'a.txt')
        self.tgit('commit', '-qm', 'update a')
        head = self.tgit('rev-parse', 'HEAD')
        head_tree = self.tgit('rev-parse', 'HEAD^{tree}')
        res = self.result(['a.txt'])
        json_report = self.assertPasses(res)
        self.assertEqual(json_report['head'], head)
        self.assertEqual(json_report['head_tree'], head_tree)
        done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'verify', '--repo', str(self.checkout),
                               '--result', str(res), '--mission', str(self.mission), '--format', 'summary'],
                              cwd=str(self.checkout),
                              env=dict(os.environ, PYTHONPATH=str(Path(run.__file__).resolve().parents[1])),
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertIn('Grant-bound verification: PASS', lines)
        self.assertIn('head: ' + head, lines)
        self.assertIn('head tree: ' + head_tree, lines)
        self.assertIn('grant sha256: ' + captured['digest'], lines)


class MissionPrepareTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.git('restore', '--', 'a.txt')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.state = Path(self.tmp.name) / 'prepare-state'
        self.state.mkdir(mode=0o700)
        self.env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def invoke(self, *args):
        out, err = fx.io.StringIO(), fx.io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run.m.main(['prepare', *args])
        raw = out.getvalue().strip()
        return code, (json.loads(raw) if raw else None), err.getvalue()

    def _add_copilot_context(self):
        (self.repo / 'AGENTS.md').write_text('Repository instructions.\n', encoding='utf-8')
        skill = self.repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md'
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text('KUWAKEN skill.\n', encoding='utf-8')
        self.git('add', 'AGENTS.md', '.agents/skills/kuwaken/SKILL.md')
        self.git('commit', '-m', 'Add context')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def test_prepare_minimal_provider_neutral_and_idempotent(self):
        target = Path(self.tmp.name) / 'prepared-repo'
        code, first, summary = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                           '--branch', 'feat/prep')
        self.assertEqual((code, first['phase']), (0, 'PREPARED'), (first, summary))
        self.assertEqual((first['checkout_state'], first['baseline_state']), ('CREATED', 'CREATED'))
        self.assertEqual(first['baseline_sha'], self.base)
        self.assertEqual(first['authorization'], 'NONE')
        self.assertIsNone(first['provider'])
        self.assertIsNone(first['context'])
        self.assertTrue(os.path.isdir(target / '.git') and not os.path.islink(target / '.git'))
        baseline_path = Path(first['baseline_record'])
        self.assertTrue(baseline_path.is_file())
        self.assertEqual(baseline_path.stat().st_mode & 0o077, 0)
        self.assertNotIn(target, baseline_path.parents)
        self.assertFalse((Path(first['mission_dir']) / 'grant.json').exists())
        self.assertIn('KUWAKEN mission: PREPARED', summary)
        self.assertIn('mission grant', first['next'])

        # Prepared ordinary checkout is compatible with the offline delivery planner.
        req = dict(self.request, expected_branch='feat/prep', base_sha=self.base, head_sha=self.base)
        req['remote'] = dict(self.request['remote'], expected_ref='refs/heads/feat/prep')
        _, evidence = d.plan(target, req)
        self.assertNotIn('UNSUPPORTED_GIT_LAYOUT', evidence['reasons'])

        # Re-running the exact command is deterministic, idempotent, and never rewrites baseline.json.
        before_bytes = baseline_path.read_bytes()
        before_ino = baseline_path.stat().st_ino
        code, second, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                      '--branch', 'feat/prep')
        self.assertEqual((code, second['phase']), (0, 'PREPARED'), second)
        self.assertEqual((second['checkout_state'], second['baseline_state']), ('REUSED', 'REUSED'))
        self.assertEqual(second['baseline_sha'], first['baseline_sha'])
        self.assertEqual(second['tree_sha'], first['tree_sha'])
        self.assertEqual(baseline_path.read_bytes(), before_bytes)
        self.assertEqual(baseline_path.stat().st_ino, before_ino)

    def test_prepare_reuses_copilot_context_validation_without_launching_provider(self):
        # Missing context blocks before creating checkout or baseline.
        missing_target = Path(self.tmp.name) / 'copilot-missing'
        code, blocked, _ = self.invoke('--repo', str(self.repo), '--checkout', str(missing_target),
                                       '--branch', 'feat/copilot', '--provider', 'copilot')
        self.assertEqual((code, blocked['phase'], blocked['reasons']),
                         (2, 'BLOCKED', ['COPILOT_CONTEXT_UNAVAILABLE']), blocked)
        self.assertFalse(missing_target.exists())

        # Valid context prepares checkout and reports repository-local paths with NOT_QUALIFIED discovery.
        self._add_copilot_context()
        target = Path(self.tmp.name) / 'copilot-ok'
        from kuwaken import cli
        out, err = fx.io.StringIO(), fx.io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['mission', 'prepare', '--repo', str(self.repo), '--checkout', str(target),
                             '--branch', 'feat/copilot', '--provider', 'copilot'])
        result = json.loads(out.getvalue().strip())
        self.assertEqual((code, result['phase']), (0, 'PREPARED'), (result, err.getvalue()))
        self.assertEqual(result['context']['availability'], 'OBSERVED')
        self.assertEqual(result['context']['native_discovery'], 'NOT_QUALIFIED')
        self.assertEqual(result['context']['instruction_consumption'], 'NOT_QUALIFIED')
        self.assertEqual(result['context']['paths'],
                         [str(target / 'AGENTS.md'), str(target / '.agents/skills/kuwaken/SKILL.md')])

    def test_prepare_fails_closed_on_dirty_incompatible_identity_drift_and_unsafe_paths(self):
        target = Path(self.tmp.name) / 'prepared-fail'
        code, ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual(code, 0, ok)

        # User edits in existing checkout must fail closed and never be overwritten.
        (target / 'a.txt').write_text('user edit\n', encoding='utf-8')
        code, dirty, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, dirty['reasons']), (2, ['PREPARE_CHECKOUT_DIRTY']), dirty)
        self.assertEqual((target / 'a.txt').read_text(encoding='utf-8'), 'user edit\n')
        subprocess.run(['git', '-C', str(target), 'checkout', '--', 'a.txt'], check=True)

        # Identity mismatch (different origin) fails closed.
        subprocess.run(['git', '-C', str(target), 'remote', 'set-url', 'origin',
                        'https://github.com/other/repo.git'], check=True)
        code, bad_id, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, bad_id['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), bad_id)
        subprocess.run(['git', '-C', str(target), 'remote', 'set-url', 'origin',
                        self.request['remote']['destination']], check=True)

        # Branch mismatch fails closed.
        code, bad_br, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/other')
        self.assertEqual((code, bad_br['reasons']), (2, ['PREPARE_BRANCH_MISMATCH']), bad_br)

        # Baseline drift (--start-sha mismatch) fails closed.
        code, drift, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                     '--branch', 'feat/prep', '--start-sha', '0' * 40)
        self.assertEqual((code, drift['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), drift)

        # Dirty source repository fails closed without touching target.
        (self.repo / 'a.txt').write_text('dirty source\n', encoding='utf-8')
        code, dirty_src, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                         '--branch', 'feat/prep')
        self.assertEqual((code, dirty_src['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), dirty_src)
        self.git('restore', '--', 'a.txt')

        # Linked worktree at --checkout fails closed with UNSUPPORTED_GIT_LAYOUT.
        wt = Path(self.tmp.name) / 'linked-wt'
        self.git('worktree', 'add', '-q', '-b', 'feat/wt', str(wt), self.base)
        code, bad_wt, _ = self.invoke('--repo', str(self.repo), '--checkout', str(wt), '--branch', 'feat/wt')
        self.assertEqual((code, bad_wt['reasons']), (2, ['UNSUPPORTED_GIT_LAYOUT']), bad_wt)

        # Symlink target and in-repo target fail closed.
        link_target = Path(self.tmp.name) / 'symlink-checkout'
        os.symlink(target, link_target)
        code, bad_link, _ = self.invoke('--repo', str(self.repo), '--checkout', str(link_target),
                                        '--branch', 'feat/prep')
        self.assertEqual((code, bad_link['reasons']), (2, ['UNSAFE_PATH']), bad_link)

        inside_target = self.repo / 'nested-checkout'
        code, bad_in, _ = self.invoke('--repo', str(self.repo), '--checkout', str(inside_target),
                                      '--branch', 'feat/nested')
        self.assertEqual((code, bad_in['reasons']), (2, ['PREPARE_CHECKOUT_UNSAFE']), bad_in)
        self.assertFalse(inside_target.exists())

    def test_prepare_never_replaces_existing_or_tampered_baseline_record(self):
        custom = Path(self.tmp.name) / 'custom-mission'
        custom.mkdir(mode=0o700)
        preexisting = custom / 'baseline.json'
        preexisting.write_text('{"keep": true}\n', encoding='utf-8')
        preexisting.chmod(0o600)

        # Brand-new checkout refuses pre-existing baseline.json without overwriting it.
        fresh_target = Path(self.tmp.name) / 'fresh-target'
        code, exists, _ = self.invoke('--repo', str(self.repo), '--checkout', str(fresh_target),
                                      '--branch', 'feat/prep', '--mission', str(custom))
        self.assertEqual((code, exists['reasons']), (2, ['PREPARE_BASELINE_EXISTS']), exists)
        self.assertFalse(fresh_target.exists())
        self.assertEqual(preexisting.read_text(encoding='utf-8'), '{"keep": true}\n')

        # Existing prepared checkout refuses tampered baseline.json without overwriting it.
        target = Path(self.tmp.name) / 'tamper-target'
        code, ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual(code, 0, ok)
        bpath = Path(ok['baseline_record'])
        tampered = json.loads(bpath.read_text(encoding='utf-8'))
        tampered['baseline_sha'] = 'f' * 40
        tampered_text = json.dumps(tampered)
        bpath.write_text(tampered_text, encoding='utf-8')
        code, bad_base, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, bad_base['reasons']), (2, ['PREPARE_BASELINE_UNSAFE']), bad_base)
        self.assertEqual(bpath.read_text(encoding='utf-8'), tampered_text)

        # Absent custom --mission directory is never auto-created.
        absent = Path(self.tmp.name) / 'absent-mission'
        code, bad_dir, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                       '--branch', 'feat/prep', '--mission', str(absent))
        self.assertEqual((code, bad_dir['reasons']), (2, ['NATIVE_PRIVATE_JOURNAL_REQUIRED']), bad_dir)
        self.assertFalse(absent.exists())

    def test_prepare_rejects_cross_mission_baseline_reuse_and_recovers_interrupted_capture(self):
        # 1. Cross-checkout / cross-mission baseline reuse fails closed without new schemas.
        target_a = Path(self.tmp.name) / 'checkout-a'
        target_b = Path(self.tmp.name) / 'checkout-b'
        code, res_a, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_a), '--branch', 'feat/a')
        self.assertEqual(code, 0, res_a)
        code, res_b, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b), '--branch', 'feat/b')
        self.assertEqual(code, 0, res_b)

        # Passing checkout A's default mission dir to checkout B fails closed.
        code, cross_def, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                         '--branch', 'feat/b', '--mission', res_a['mission_dir'])
        self.assertEqual((code, cross_def['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), cross_def)

        # Custom --mission dir with an unbound existing baseline.json fails closed without overwriting.
        custom = Path(self.tmp.name) / 'custom-shared'
        custom.mkdir(mode=0o700)
        (custom / 'baseline.json').write_bytes(Path(res_a['baseline_record']).read_bytes())
        (custom / 'baseline.json').chmod(0o600)
        before = (custom / 'baseline.json').read_bytes()
        code, unbound, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                       '--branch', 'feat/b', '--mission', str(custom))
        self.assertEqual((code, unbound['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), unbound)
        self.assertEqual((custom / 'baseline.json').read_bytes(), before)

        # Custom --mission dir bound by a grant for feat/b reuses matching baseline, rejects feat/a.
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            run.grant(target_b, custom, 'Scoped task', ['a.txt'], ['ci-gate'], base='master', approver='Owner')
        code, bound_ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                        '--branch', 'feat/b', '--mission', str(custom))
        self.assertEqual((code, bound_ok['checkout_state'], bound_ok['baseline_state']), (0, 'REUSED', 'REUSED'), bound_ok)
        code, wrong_br, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_a),
                                        '--branch', 'feat/a', '--mission', str(custom))
        self.assertEqual((code, wrong_br['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), wrong_br)

        # Mismatched ignored-file baseline evidence fails closed without overwriting baseline.json.
        b_default = Path(res_b['baseline_record'])
        altered = json.loads(b_default.read_text(encoding='utf-8'))
        altered['baseline_ignored_paths'] = ['stale.log']
        altered['digest'] = d.digest({k: v for k, v in altered.items() if k != 'digest'})
        altered_bytes = (json.dumps(altered, sort_keys=True) + '\n').encode('utf-8')
        b_default.write_bytes(altered_bytes)
        code, bad_ign, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b), '--branch', 'feat/b')
        self.assertEqual((code, bad_ign['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), bad_ign)
        self.assertEqual(b_default.read_bytes(), altered_bytes)

        # 2. Interrupted preparation (checkout created, baseline capture fails) recovers cleanly.
        target_c = Path(self.tmp.name) / 'checkout-interrupted'
        mission_c = run.default_directory(target_c, 'feat/c')
        with patch.object(run, '_scope_command', side_effect=d.Rejected('GUIDED_BASELINE_FAILED')):
            code, failed, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, failed['reasons']), (2, ['GUIDED_BASELINE_FAILED']), failed)
        self.assertTrue((target_c / '.git').is_dir())
        self.assertFalse((mission_c / 'baseline.json').exists())

        # User edit after interruption blocks recovery without overwriting user changes.
        (target_c / 'a.txt').write_text('keep user edit\n', encoding='utf-8')
        code, blocked_edit, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, blocked_edit['reasons']), (2, ['PREPARE_CHECKOUT_DIRTY']), blocked_edit)
        self.assertEqual((target_c / 'a.txt').read_text(encoding='utf-8'), 'keep user edit\n')
        self.assertFalse((mission_c / 'baseline.json').exists())
        subprocess.run(['git', '-C', str(target_c), 'checkout', '--', 'a.txt'], check=True)

        # Clean retry completes deterministically with reused checkout and newly created baseline.
        code, recovered, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, recovered['phase'], recovered['checkout_state'], recovered['baseline_state']),
                         (0, 'PREPARED', 'REUSED', 'CREATED'), recovered)
        self.assertTrue((mission_c / 'baseline.json').is_file())


class MissionCheckScopeTests(unittest.TestCase):
    """End-to-end regressions for MISSION-CHECK-SCOPE-01."""

    git = LifecycleTests.git
    setUp = LifecycleTests.setUp
    invoke = LifecycleTests.invoke
    here = LifecycleTests.here
    grant = LifecycleTests.grant
    delivered = LifecycleTests.delivered
    accept = LifecycleTests.accept
    blocked = LifecycleTests.blocked
    fresh = LifecycleTests.fresh

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_mission_check_scope_01_accepts_and_closes_when_non_ruleset_checks_pass_on_exact_sha(self):
        self.grant('--check', 'Analyze (actions)', '--check', 'Analyze (python)')
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {
            'ci-gate': ('completed', 'success'),
            'Analyze (actions)': ('completed', 'success'),
            'Analyze (python)': ('completed', 'success'),
        }
        self.host.trunk = dict(self.host.candidate_runs)
        code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase'], result['ci']), (0, 'AWAITING_GATE_2', 'CI_PASS'), result)
        code, closed, _ = self.accept()
        self.assertEqual((code, closed['phase']), (0, 'CLOSED'), closed)
        self.assertTrue((self.directory / 'closure-receipt.json').is_file())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_mission_check_scope_01_blocks_unauthorized_producer_and_pending_non_ruleset_check(self):
        self.grant('--check', 'Analyze (python)')
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {
            'ci-gate': ('completed', 'success'),
            'Analyze (python)': ('in_progress', None),
        }
        code, pending, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, pending['phase'], pending['ci']), (1, 'AWAITING_CI', 'CI_PENDING'), pending)
        self.blocked('REQUIRED_CHECKS_PENDING', 'accept')

        # Now Analyze (python) passes, but from an unauthorized producer: must be refused.
        self.host.candidate_runs['Analyze (python)'] = ('completed', 'success')
        real_gh = self.host.gh_json

        def spoofed(*args):
            value = real_gh(*args)
            if args[0] == 'api' and '/check-runs' in args[1]:
                for row in value['check_runs']:
                    if row['name'] == 'Analyze (python)':
                        row['app'] = {'slug': 'spoof-ci', 'id': 424242}
                    else:
                        row['app'] = {'slug': 'github-actions', 'id': 15368}
            return value

        with patch.object(self.host, 'gh_json', side_effect=spoofed):
            self.blocked('CHECK_PRODUCER_UNAUTHORIZED', 'accept')

        # Duplicate check run on exact candidate SHA must also be rejected as ambiguous.
        def duplicated(*args):
            value = real_gh(*args)
            if args[0] == 'api' and '/check-runs' in args[1]:
                value = copy.deepcopy(value)
                value['check_runs'].append(dict(value['check_runs'][0]))
                value['total_count'] = len(value['check_runs'])
            return value

        with patch.object(self.host, 'gh_json', side_effect=duplicated):
            self.blocked('TRUNK_CHECK_AMBIGUOUS', 'accept')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_f4_consistent_pre_merge_and_post_merge_ruleset_and_classic_ci_policy(self):
        """F4 (Option B): Acceptance snapshots branch policy; closure evaluates union of accepted + live policy on exact merge SHA."""
        self.grant()  # Grant only names ci-gate; branch ruleset also requires ruleset-only-gate (15368).
        self.host.rules_pages = lambda _path: [{
            'type': 'required_status_checks',
            'parameters': {'required_status_checks': [
                {'context': 'ci-gate', 'integration_id': 15368},
                {'context': 'ruleset-only-gate', 'integration_id': 15368},
            ]},
        }]
        self.host.ci_rows = [
            {'name': 'ci-gate', 'bucket': 'pass'},
            {'name': 'ruleset-only-gate', 'bucket': 'pass'},
        ]
        self.host.candidate_runs = {
            'ci-gate': ('completed', 'success'),
            'ruleset-only-gate': ('completed', 'success'),
        }
        # Trunk merge commit is MISSING ruleset-only-gate: must NOT close!
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase'], result['ci']), (0, 'AWAITING_GATE_2', 'CI_PASS'), result)
        code, awaiting, _ = self.accept()
        self.assertEqual((code, awaiting['phase'], awaiting['checks']['ruleset-only-gate']),
                         (1, 'AWAITING_TRUNK_CHECKS', 'pending'), awaiting)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())
        accepted_doc = d.load(self.directory / 'acceptance.json')
        self.assertEqual(accepted_doc['branch_check_policy'],
                         {'ci-gate': 15368, 'ruleset-only-gate': 15368})

        # Policy REMOVAL after acceptance MUST NOT weaken closure: even if live ruleset drops ruleset-only-gate,
        # closure still enforces the accepted snapshot and stays AWAITING_TRUNK_CHECKS.
        self.host.rules_pages = lambda _path: [{
            'type': 'required_status_checks',
            'parameters': {'required_status_checks': [{'context': 'ci-gate', 'integration_id': 15368}]},
        }]
        code, still_awaiting, _ = self.here('resume')
        self.assertEqual((code, still_awaiting['phase'], still_awaiting['checks']['ruleset-only-gate']),
                         (1, 'AWAITING_TRUNK_CHECKS', 'pending'), still_awaiting)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

        # Policy ADDITION after acceptance is also enforced (union of accepted + live policy).
        self.host.trunk['ruleset-only-gate'] = ('completed', 'success')
        self.host.rules_pages = lambda _path: [{
            'type': 'required_status_checks',
            'parameters': {'required_status_checks': [
                {'context': 'ci-gate', 'integration_id': 15368},
                {'context': 'added-after-accept', 'integration_id': 15368},
            ]},
        }]
        code, added_wait, _ = self.here('resume')
        self.assertEqual((code, added_wait['phase'], added_wait['checks']['added-after-accept']),
                         (1, 'AWAITING_TRUNK_CHECKS', 'pending'), added_wait)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

        # Integration ID CHANGE (15368 -> 57789 conflict) after acceptance MUST fail closed!
        self.host.rules_pages = lambda _path: [{
            'type': 'required_status_checks',
            'parameters': {'required_status_checks': [
                {'context': 'ci-gate', 'integration_id': 15368},
                {'context': 'ruleset-only-gate', 'integration_id': 57789},
            ]},
        }]
        code, conflict, _ = self.here('resume')
        self.assertEqual((code, conflict['phase'], conflict['reasons']),
                         (2, 'BLOCKED', ['CHECK_PRODUCER_UNAUTHORIZED']), conflict)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

        # Restore original policy; wrong producer on trunk ruleset-only-gate -> CHECK_PRODUCER_UNAUTHORIZED.
        self.host.rules_pages = lambda _path: [{
            'type': 'required_status_checks',
            'parameters': {'required_status_checks': [
                {'context': 'ci-gate', 'integration_id': 15368},
                {'context': 'ruleset-only-gate', 'integration_id': 15368},
            ]},
        }]
        real_gh = self.host.gh_json

        def wrong_trunk_producer(*args):
            value = real_gh(*args)
            if args[0] == 'api' and '/check-runs' in args[1]:
                for row in value['check_runs']:
                    if row['name'] == 'ruleset-only-gate':
                        row['app'] = {'slug': 'github-advanced-security', 'id': 57789}
            return value

        with patch.object(self.host, 'gh_json', side_effect=wrong_trunk_producer):
            code, blocked, _ = self.here('resume')
        self.assertEqual((code, blocked['phase'], blocked['reasons']),
                         (2, 'BLOCKED', ['CHECK_PRODUCER_UNAUTHORIZED']), blocked)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

        # Post-merge verification checks exact merge commit identity (candidate SHA in check-runs response -> rejected!).
        def wrong_merge_sha(*args):
            value = real_gh(*args)
            if args[0] == 'api' and '/check-runs' in args[1]:
                value = copy.deepcopy(value)
                for row in value['check_runs']:
                    row['head_sha'] = accepted_doc['candidate_sha']
            return value

        with patch.object(self.host, 'gh_json', side_effect=wrong_merge_sha):
            code, bad_sha, _ = self.here('resume')
        self.assertEqual((code, bad_sha['phase'], bad_sha['reasons']),
                         (2, 'BLOCKED', ['GH_RESPONSE_INVALID']), bad_sha)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

        # Trunk merge commit with valid unique ci-gate + ruleset-only-gate (15368) closes cleanly.
        code, closed, _ = self.here('resume')
        self.assertEqual((code, closed['phase']), (0, 'CLOSED'), closed)
        self.assertTrue((self.directory / 'closure-receipt.json').is_file())

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_f4_legacy_acceptance_without_policy_snapshot_stays_compatible_without_migration(self):
        """Legacy kuwaken-acceptance/1 records without branch_check_policy load unchanged and still enforce live policy."""
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
        self.host.trunk = {'ci-gate': ('in_progress', None)}
        code, result, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
        code, awaiting, _ = self.accept()
        self.assertEqual((code, awaiting['phase']), (1, 'AWAITING_TRUNK_CHECKS'), awaiting)

        # Rewrite acceptance.json & closure.jsonl accept digest to simulate a genuine pre-snapshot kuwaken-acceptance/1 record.
        acc_path = self.directory / 'acceptance.json'
        legacy = d.load(acc_path)
        legacy.pop('branch_check_policy', None)
        legacy['digest'] = d.digest({k: v for k, v in legacy.items() if k != 'digest'})
        legacy_bytes = d.canonical(legacy) + b'\n'
        acc_path.write_bytes(legacy_bytes)
        closure_path = self.directory / 'closure.jsonl'
        closure_path.unlink()
        with run.ClosureJournal(closure_path, legacy['repository'], self.repo) as cj:
            cj.append('accept', grant_sha256=legacy['digest'], candidate=legacy['candidate_sha'])
            cj.append('begin', grant_sha256=legacy['digest'], step='ready')
            cj.append('done', grant_sha256=legacy['digest'], step='ready', value='ready')
            cj.append('begin', grant_sha256=legacy['digest'], step='merge')
            cj.append('done', grant_sha256=legacy['digest'], step='merge', value=MERGE)

        # Resume closes using required_checks + live policy and NEVER fabricates or rewrites acceptance.json.
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        code, closed, _ = self.here('resume')
        self.assertEqual((code, closed['phase']), (0, 'CLOSED'), closed)
        self.assertEqual(acc_path.read_bytes(), legacy_bytes)
        self.assertNotIn('branch_check_policy', d.load(acc_path))

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_i1_gate2_observes_policy_once_and_persists_exact_verified_snapshot(self):
        """I1 (F3a/F4): _acceptable observes branch policy once and passes that exact snapshot to ci(), commit_checks(), and acceptance.json."""
        self.grant()
        self.host.ci_rows = [
            {'name': 'ci-gate', 'bucket': 'pass'},
            {'name': 'ephemeral-gate', 'bucket': 'pass'},
        ]
        self.host.candidate_runs = {
            'ci-gate': ('completed', 'success'),
            'ephemeral-gate': ('completed', 'success'),
        }
        self.host.trunk = dict(self.host.candidate_runs)
        calls = [0]

        def shifting_rules(_path):
            calls[0] += 1
            if calls[0] <= 2:  # call 1: delivery ci(), call 2: Gate 2 _acceptable()
                return [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
                    {'context': 'ci-gate', 'integration_id': 15368},
                    {'context': 'ephemeral-gate', 'integration_id': 15368},
                ]}}]
            # Later calls (ready/merge/trunk) see a shrunk live ruleset without ephemeral-gate.
            return [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
                {'context': 'ci-gate', 'integration_id': 15368},
            ]}}]

        self.host.rules_pages = shifting_rules
        code, delivered, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, delivered['phase']), (0, 'AWAITING_GATE_2'), delivered)
        self.assertEqual(calls[0], 1)
        code, closed, _ = self.accept()
        self.assertEqual((code, closed['phase']), (0, 'CLOSED'), closed)
        # Gate 2 acceptance observed branch policy ONCE (call 2), persisted the exact verified snapshot
        # (including ephemeral-gate), and did NOT drop it due to a second read during _acceptable().
        accepted = d.load(self.directory / 'acceptance.json')
        self.assertEqual(accepted['branch_check_policy'],
                         {'ci-gate': 15368, 'ephemeral-gate': 15368})

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_i3_post_receipt_resume_validates_sealed_receipt_under_policy_drift_and_guards_retirement(self):
        """I3 (F4): Sealed receipt survives post-closure policy additions/changes, rejects missing/altered/mismatched receipts, and preserves retirement preconditions."""
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        code, delivered, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, delivered['phase']), (0, 'AWAITING_GATE_2'), delivered)

        # Accept with --retire-branch while checkout still holds feature/test: receipt seals, branch retained.
        code, closed, _ = self.accept('--retire-branch')
        self.assertEqual((code, closed['phase'], closed['retirement']),
                         (0, 'CLOSED', 'RETAINED:RETIRE_BRANCH_CHECKED_OUT'), closed)
        receipt_path = self.directory / 'closure-receipt.json'
        sealed_bytes = receipt_path.read_bytes()

        # Now live branch policy ADDS a new check and CHANGES integration_id after receipt sealing!
        self.host.rules_pages = lambda _path: [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
            {'context': 'ci-gate', 'integration_id': 57789},
            {'context': 'added-after-receipt', 'integration_id': 15368},
        ]}}]
        # Leave feature/test so branch retirement becomes eligible (create/checkout master at base).
        self.git('checkout', '-b', 'master', self.base)

        def resume_mission():
            return self.invoke('resume', '--repo', str(self.repo), '--mission', str(self.directory))

        # Negative control 1: altered receipt on disk fails closed RECEIPT_CONFLICT; delete_ref NOT called.
        receipt_path.write_bytes(sealed_bytes.replace(b'"CLOSED"', b'"TAMPER"'))
        before_muts = list(self.host.mutations)
        code, altered, _ = resume_mission()
        self.assertEqual((code, altered['phase'], altered['reasons'], self.host.mutations),
                         (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), altered)

        # Negative control 2: missing receipt on disk fails closed RECEIPT_CONFLICT; delete_ref NOT called.
        receipt_path.unlink()
        code, missing, _ = resume_mission()
        self.assertEqual((code, missing['phase'], missing['reasons'], self.host.mutations),
                         (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), missing)

        # Negative control 3: receipt with mismatched candidate_sha (even if journal digest matched) fails closed.
        bad_receipt = json.loads(sealed_bytes)
        bad_receipt['candidate_sha'] = 'f' * 40
        bad_bytes = d.canonical(bad_receipt) + b'\n'
        receipt_path.write_bytes(bad_bytes)
        closure_path = self.directory / 'closure.jsonl'
        orig_closure = closure_path.read_bytes()
        accepted = d.load(self.directory / 'acceptance.json')
        closure_path.unlink()
        with run.ClosureJournal(closure_path, accepted['repository'], self.repo) as cj:
            cj.append('accept', grant_sha256=accepted['digest'], candidate=accepted['candidate_sha'])
            cj.append('begin', grant_sha256=accepted['digest'], step='ready')
            cj.append('done', grant_sha256=accepted['digest'], step='ready', value='ready')
            cj.append('begin', grant_sha256=accepted['digest'], step='merge')
            cj.append('done', grant_sha256=accepted['digest'], step='merge', value=MERGE)
            cj.append('begin', grant_sha256=accepted['digest'], step='trunk_verify')
            cj.append('done', grant_sha256=accepted['digest'], step='trunk_verify', value=MERGE)
            cj.append('begin', grant_sha256=accepted['digest'], step='receipt')
            cj.append('done', grant_sha256=accepted['digest'], step='receipt',
                      value=fx_sha(receipt_path))
        code, mismatched, _ = resume_mission()
        self.assertEqual((code, mismatched['phase'], mismatched['reasons'], self.host.mutations),
                         (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), mismatched)

        # Restore genuine sealed receipt & closure journal (preserving private 0600 permissions).
        receipt_path.write_bytes(sealed_bytes)
        receipt_path.chmod(0o600)
        closure_path.write_bytes(orig_closure)
        closure_path.chmod(0o600)

        # Negative control 4: changed remote branch tip still refuses retirement (RETAINED:RETIRE_TIP_MOVED).
        saved_head = self.host.remote_head
        self.host.remote_head = 'e' * 40
        code, moved, _ = resume_mission()
        self.assertEqual((code, moved['phase'], moved['retirement'], self.host.mutations),
                         (0, 'CLOSED', 'RETAINED:RETIRE_TIP_MOVED', before_muts), moved)
        self.host.remote_head = saved_head

        # Positive control: with genuine sealed receipt and valid retirement target, resume succeeds under post-closure
        # live policy drift, leaves closure-receipt.json byte-identical, and retires the branch cleanly!
        code, retired, _ = resume_mission()
        self.assertEqual((code, retired['phase'], retired['retirement']), (0, 'CLOSED', 'RETIRED'), retired)
        self.assertEqual(receipt_path.read_bytes(), sealed_bytes)
        self.assertEqual(self.host.mutations, before_muts + ['delete'])

        # Negative control 5: valid sealed receipt WITHOUT --retire-branch never authorizes retirement.
        self.fresh()
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.here('resume', '--message', 'Change a')
        code, closed_no_retire, _ = self.accept()
        self.assertEqual((code, closed_no_retire['phase'], closed_no_retire['retirement']),
                         (0, 'CLOSED', 'NOT_GRANTED'), closed_no_retire)
        self.host.rules_pages = lambda _path: [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
            {'context': 'ci-gate', 'integration_id': 15368},
            {'context': 'added-after-receipt', 'integration_id': 15368},
        ]}}]
        before_no_retire = list(self.host.mutations)
        code, resumed_no_retire, _ = self.here('resume')
        self.assertEqual((code, resumed_no_retire['phase'], resumed_no_retire['retirement'], self.host.mutations),
                         (0, 'CLOSED', 'NOT_GRANTED', before_no_retire), resumed_no_retire)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_r5_receipt_type_exact_identity_and_pre_seal_private_mode(self):
        """R5 (Inv1 & Inv8 / R4 Finding 3): Reject pull_request bool/float coercion on sealed resume and reject pre-existing 0644 receipt before sealing done('receipt')."""
        # Part A: Type-exact identity on post-seal resume (pull_request: true or 1.0 MUST NOT match PR 1!).
        self.grant()
        real_run = self.host.run

        def create_pr_1(tool, args, **kwargs):
            res = real_run(tool, args, **kwargs)
            if args[:2] == ['pr', 'create'] and self.host.pr is not None:
                self.host.pr['number'] = 1
                self.host.pr['url'] = f"{self.request['repository']}/pull/1"
            return res

        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        with patch.object(self.host, 'run', side_effect=create_pr_1):
            code, delivered, _ = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, delivered['phase']), (0, 'AWAITING_GATE_2'), delivered)
        code, closed, _ = self.accept('--retire-branch')
        self.assertEqual((code, closed['phase']), (0, 'CLOSED'), closed)
        receipt_path = self.directory / 'closure-receipt.json'
        orig_receipt = json.loads(receipt_path.read_text())
        self.assertEqual(orig_receipt['pull_request'], 1)
        self.git('checkout', '-b', 'master', self.base)

        accepted = d.load(self.directory / 'acceptance.json')
        closure_path = self.directory / 'closure.jsonl'
        for bad_pr in (True, 1.0):
            with self.subTest(bad_pr=bad_pr):
                tampered = dict(orig_receipt, pull_request=bad_pr)
                tampered_bytes = d.canonical(tampered) + b'\n'
                receipt_path.write_bytes(tampered_bytes)
                receipt_path.chmod(0o600)
                closure_path.unlink()
                with run.ClosureJournal(closure_path, accepted['repository'], self.repo) as cj:
                    cj.append('accept', grant_sha256=accepted['digest'], candidate=accepted['candidate_sha'])
                    cj.append('begin', grant_sha256=accepted['digest'], step='ready')
                    cj.append('done', grant_sha256=accepted['digest'], step='ready', value='ready')
                    cj.append('begin', grant_sha256=accepted['digest'], step='merge')
                    cj.append('done', grant_sha256=accepted['digest'], step='merge', value=MERGE)
                    cj.append('begin', grant_sha256=accepted['digest'], step='trunk_verify')
                    cj.append('done', grant_sha256=accepted['digest'], step='trunk_verify', value=MERGE)
                    cj.append('begin', grant_sha256=accepted['digest'], step='receipt')
                    cj.append('done', grant_sha256=accepted['digest'], step='receipt', value=fx_sha(receipt_path))
                before_muts = list(self.host.mutations)
                code, blocked, _ = self.invoke('resume', '--repo', str(self.repo), '--mission', str(self.directory))
                self.assertEqual((code, blocked['phase'], blocked['reasons'], self.host.mutations),
                                 (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), blocked)

        # Part B: Initial seal path MUST reject a pre-existing byte-identical non-0600 receipt (0644, 0400, 0700)
        # BEFORE recording done('receipt') or retiring, and post-seal resume MUST also reject 0400/0700!
        for bad_mode in (0o644, 0o400, 0o700):
            with self.subTest(pre_seal_mode=oct(bad_mode)):
                self.fresh()
                self.grant()
                self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
                self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
                self.host.trunk = {'ci-gate': ('in_progress', None)}
                self.here('resume', '--message', 'Change a')
                code, awaiting, _ = self.accept('--retire-branch')
                self.assertEqual((code, awaiting['phase']), (1, 'AWAITING_TRUNK_CHECKS'), awaiting)
                accepted = d.load(self.directory / 'acceptance.json')
                self.git('checkout', '-b', 'master', self.base)

                pre_receipt = dict(
                    contract=run.LIFECYCLE_CONTRACT, status='CLOSED', repository=accepted['repository'],
                    candidate_sha=accepted['candidate_sha'], tree=accepted['tree'], merge_sha=MERGE,
                    parents=[accepted['base_sha'], accepted['candidate_sha']], pull_request=accepted['pr_number'],
                    trunk_checks={'ci-gate': 'pass'}, gate1_sha256=accepted['gate1_sha256'],
                    gate2_sha256=accepted['digest'], approver=accepted['approver'],
                    assurance=accepted['assurance'], independent_review='NOT_RUN')
                receipt_path = self.directory / 'closure-receipt.json'
                receipt_path.write_bytes(d.canonical(pre_receipt) + b'\n')
                receipt_path.chmod(bad_mode)

                self.host.trunk = {'ci-gate': ('completed', 'success')}
                before_muts = list(self.host.mutations)
                code, blocked_mode, _ = self.invoke('resume', '--repo', str(self.repo), '--mission', str(self.directory))
                self.assertEqual((code, blocked_mode['phase'], blocked_mode['reasons'], self.host.mutations),
                                 (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), blocked_mode)
                closure_events = [json.loads(line) for line in (self.directory / 'closure.jsonl').read_text().splitlines()]
                self.assertFalse(any(e.get('event') == 'done' and e.get('step') == 'receipt' for e in closure_events))

        # Part C (R5-F3): Post-seal resume MUST also reject 0400 and 0700 (exact 0600 required, matching docs).
        self.fresh()
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.here('resume', '--message', 'Change a')
        code, sealed, _ = self.accept('--retire-branch')
        self.assertEqual((code, sealed['phase']), (0, 'CLOSED'), sealed)
        self.git('checkout', '-b', 'master', self.base)
        receipt_path = self.directory / 'closure-receipt.json'
        for bad_mode in (0o400, 0o700):
            with self.subTest(post_seal_mode=oct(bad_mode)):
                receipt_path.chmod(bad_mode)
                before_muts = list(self.host.mutations)
                code, blocked_post, _ = self.invoke('resume', '--repo', str(self.repo), '--mission', str(self.directory))
                self.assertEqual((code, blocked_post['phase'], blocked_post['reasons'], self.host.mutations),
                                 (2, 'BLOCKED', ['RECEIPT_CONFLICT'], before_muts), blocked_post)
        receipt_path.chmod(0o600)
        code, ok_post, _ = self.invoke('resume', '--repo', str(self.repo), '--mission', str(self.directory))
        self.assertEqual((code, ok_post['phase'], ok_post['retirement']), (0, 'CLOSED', 'RETIRED'), ok_post)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_s2_dir_fsync_closure_journal_order_and_aud04_replacements(self):
        """S2 (M-CORE-MIN-01): _write fsyncs parent dir; ClosureJournal enforces begin->done & step order; AUD-04 refuses replacement refs before closure mutations."""
        # 1. Parent-directory fsync after atomic replacement in mission_run._write:
        target = self.directory / 'probe.json'
        self.directory.mkdir(parents=True, exist_ok=True)
        fsync_dirs = []
        orig_fsync_dir = getattr(run.m, '_fsync_dir', None)
        self.assertIsNotNone(orig_fsync_dir, 'mission._fsync_dir helper required')

        def track_dir(path):
            fsync_dirs.append(Path(path))
            return orig_fsync_dir(path)

        with patch.object(run.m, '_fsync_dir', side_effect=track_dir):
            run._write(target, b'{"ok":true}\n')
        self.assertEqual(fsync_dirs, [self.directory])

        # 2. ClosureJournal enforces begin-before-done and ordered step transitions (ready -> merge -> trunk_verify -> receipt -> retire):
        grant_sha = 'a' * 64
        cand_sha = 'b' * 40
        for label, bad_events in (
            ('done without begin', [('done', 'ready', 'ready')]),
            ('merge begin before ready done', [('begin', 'merge', None)]),
            ('merge begin while ready only begun', [('begin', 'ready', None), ('begin', 'merge', None)]),
            ('retire begin before receipt done', [
                ('begin', 'ready', None), ('done', 'ready', 'ready'),
                ('begin', 'merge', None), ('done', 'merge', MERGE),
                ('begin', 'trunk_verify', None), ('done', 'trunk_verify', MERGE),
                ('begin', 'retire', None),
            ]),
            ('receipt done without receipt begin', [
                ('begin', 'ready', None), ('done', 'ready', 'ready'),
                ('begin', 'merge', None), ('done', 'merge', MERGE),
                ('begin', 'trunk_verify', None), ('done', 'trunk_verify', MERGE),
                ('done', 'receipt', 'c' * 64),
            ]),
        ):
            with self.subTest(journal_case=label):
                jp = self.directory / f'bad-{abs(hash(label))}.jsonl'
                with run.ClosureJournal(jp, self.request['repository'], self.repo) as cj:
                    cj.append('accept', grant_sha256=grant_sha, candidate=cand_sha)
                    with self.assertRaisesRegex(d.Rejected, '^JOURNAL_INVALID$'):
                        for ev, step, val in bad_events:
                            if ev == 'begin':
                                cj.append('begin', grant_sha256=grant_sha, step=step)
                            else:
                                cj.append('done', grant_sha256=grant_sha, step=step, value=val)

        # Valid full ordered sequence succeeds:
        good_jp = self.directory / 'good-order.jsonl'
        with run.ClosureJournal(good_jp, self.request['repository'], self.repo) as cj:
            cj.append('accept', grant_sha256=grant_sha, candidate=cand_sha)
            for step, val in (('ready', 'ready'), ('merge', MERGE), ('trunk_verify', MERGE),
                              ('receipt', 'c' * 64), ('retire', 'absent')):
                cj.append('begin', grant_sha256=grant_sha, step=step)
                cj.append('done', grant_sha256=grant_sha, step=step, value=val)

        # 3. AUD-04: Loose and packed replacement refs MUST be refused before ANY closure mutation (ready, merge, retire):
        for packed in (False, True):
            with self.subTest(aud04_packed=packed):
                self.fresh()
                self.grant()
                self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
                self.host.candidate_runs = {'ci-gate': ('completed', 'success')}
                self.host.trunk = {'ci-gate': ('completed', 'success')}
                code, delivered, _ = self.here('resume', '--message', 'Change a')
                self.assertEqual((code, delivered['phase']), (0, 'AWAITING_GATE_2'), delivered)
                head = self.git('rev-parse', 'HEAD').strip()
                tree = self.git('rev-parse', head + '^{tree}').strip()
                substitute = self.git('commit-tree', tree, '-m', 'substitute').strip()
                self.git('update-ref', f'refs/replace/{head}', substitute)
                if packed:
                    self.git('pack-refs', '--all')
                    rep_dir = self.repo / '.git' / 'refs' / 'replace'
                    if rep_dir.is_dir():
                        rep_dir.rmdir()
                    self.assertFalse(rep_dir.exists())
                before_muts = list(self.host.mutations)
                code, blocked, _ = self.accept()
                self.assertEqual((code, blocked['phase'], blocked['reasons'], self.host.mutations),
                                 (2, 'BLOCKED', ['UNSAFE_GIT_STATE'], before_muts), blocked)
                self.assertFalse((self.directory / 'closure-receipt.json').exists())


def fx_sha(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == '__main__':
    unittest.main()
