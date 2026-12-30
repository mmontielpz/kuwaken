"""Tests for the V2 command line (kuwaken): verifier parity, golden regression, fail-closed and no-write gates.

Everything here is deterministic and offline. The CLI is exercised in subprocesses ("python3 -B -m kuwaken") so that
real stdout, stderr and exit codes are compared with the existing verifier run directly.
"""

import ast
import hashlib
import importlib.util
import io
import json
import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / 'tests' / 'golden'
VERIFIER = ROOT / 'scripts' / 'verify_scope.py'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


base_tests = load('verify_scope_base_tests_for_cli', 'tests/test_verify_scope.py')
vs = base_tests.vs
git = base_tests.run


def normalise(value):
    if isinstance(value, dict):
        return {k: normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'\b[0-9a-f]{64}\b', '<sha256>', value)
        return re.sub(r'\b[0-9a-f]{40}\b', '<sha1>', value)
    return value


def cli_env(**extra):
    env = dict(os.environ)
    env.update({'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'})
    env.update(extra)
    return env


def run_cli(*args, cwd=None, env=None):
    done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *args], cwd=cwd, env=env or cli_env(),
                          capture_output=True)
    return done.returncode, done.stdout, done.stderr


def run_direct(*args, cwd=None):
    done = subprocess.run([sys.executable, '-B', str(VERIFIER), *args], cwd=cwd, env=cli_env(), capture_output=True)
    return done.returncode, done.stdout, done.stderr


def tree_digest(root):
    """Hash every file (path, size, content) and every directory name below root; detects any write or creation."""
    digest = hashlib.sha256()
    for current, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(dirs):
            digest.update(('D:' + os.path.relpath(os.path.join(current, name), root) + '\n').encode())
        for name in sorted(files):
            path = os.path.join(current, name)
            rel = os.path.relpath(path, root)
            if os.path.islink(path):
                digest.update(('L:' + rel + '>' + os.readlink(path) + '\n').encode())
                continue
            with open(path, 'rb') as handle:
                data = handle.read()
            digest.update(('F:' + rel + ':' + str(len(data)) + ':').encode() + hashlib.sha256(data).digest())
    return digest.hexdigest()


class CliParity(base_tests.Fixture):
    def write_result(self, data):
        path = self.meta / 'result.json'
        path.write_text(json.dumps(data))
        return path

    def both(self, *args, cwd=None):
        direct = run_direct(*args, cwd=cwd)
        via = run_cli(*args, cwd=cwd)
        self.assertEqual(via, direct, 'CLI output or exit code differs from the verifier run directly')
        return via

    def verify_args(self, data):
        args = ('verify', '--repo', str(self.repo), '--result', str(self.write_result(data)))
        if data.get('baseline_dirty_paths') == []:
            args += ('--baseline-record', str(self.operator_record(data)))
        return args

    def test_pass_parity_exit_0(self):
        self.write('src/app.py', 'x = 2\n')
        code, out, _ = self.both(*self.verify_args(self.contract()))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['status'], 'PASS')

    def test_partial_parity_exit_1(self):
        self.write('src/app.py', 'x = 2\n')
        failing = [{'command': 'pytest', 'exit_code': 1, 'evidence': 'out.txt'}]
        code, out, _ = self.both(*self.verify_args(self.contract(verification=failing)))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['status'], 'PARTIAL')

    def test_blocked_parity_exit_2(self):
        self.write('src/app.py', 'x = 2\n')
        self.write('docs/a.md', 'changed\n')
        code, out, _ = self.both(*self.verify_args(self.contract(modified_paths=['src/app.py', 'docs/a.md'])))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)['status'], 'BLOCKED')

    def test_malformed_contract_and_missing_file_parity(self):
        code, _, _ = self.both(*self.verify_args({'schema': 'wrong/1'}))
        self.assertEqual(code, 2)
        code, _, _ = self.both('verify', '--repo', str(self.repo), '--result', str(self.meta / 'absent.json'))
        self.assertEqual(code, 2)

    def test_argument_errors_keep_stderr_and_exit_code(self):
        code, out, err = self.both('verify')
        self.assertEqual(code, 2)
        self.assertTrue(err)
        self.assertEqual(out, b'')

    def test_codes_parity_and_registry_shape(self):
        code, out, _ = self.both('codes')
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out))

    def test_baseline_parity_on_stdout_and_out_file(self):
        self.both('baseline', '--repo', str(self.repo))
        first, second = self.meta / 'cli.json', self.meta / 'direct.json'
        self.assertEqual(run_cli('baseline', '--repo', str(self.repo), '--out', str(first))[0], 0)
        self.assertEqual(run_direct('baseline', '--repo', str(self.repo), '--out', str(second))[0], 0)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        # an existing output file is refused, exactly like the verifier
        again = run_cli('baseline', '--repo', str(self.repo), '--out', str(first))
        self.assertEqual(again, run_direct('baseline', '--repo', str(self.repo), '--out', str(first)))
        self.assertEqual(again[0], 2)

    def test_seal_parity_uses_the_callers_working_directory(self):
        first, second = self.meta / 'm1.json', self.meta / 'm2.json'
        self.assertEqual(run_cli('seal', '--out', str(first), 'out.txt', cwd=self.meta)[0], 0)
        self.assertEqual(run_direct('seal', '--out', str(second), 'out.txt', cwd=self.meta)[0], 0)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(run_cli('seal', '--out', str(self.meta / 'm3.json'), 'nope.txt', cwd=self.meta)[0], 2)

    def test_golden_reports_through_the_cli(self):
        def report_of(args):
            code, out, _ = run_cli(*args)
            return code, normalise(json.loads(out))

        def golden(name):
            return json.loads((GOLDEN / f'{name}.json').read_text())

        self.write('src/app.py', 'x = 2\n')
        code, report = report_of(self.verify_args(self.contract()))
        self.assertEqual((code, report), (0, golden('pass')))
        failing = [{'command': 'pytest', 'exit_code': 1, 'evidence': 'out.txt'}]
        code, report = report_of(self.verify_args(self.contract(verification=failing)))
        self.assertEqual((code, report), (1, golden('partial_failed_check_false_pass')))
        code, report = report_of(self.verify_args({'schema': 'wrong/1'}))
        self.assertEqual((code, report), (2, golden('blocked_malformed_contract')))
        self.write('docs/a.md', 'x\n')
        self.write('restricted/k.txt', 'x\n')
        self.write('AGENTS.md', 'x\n')
        self.write('tests/test_app.py', 'x\n')
        (self.repo / 'src/link.py').symlink_to('app.py')
        paths = ['src/app.py', 'docs/a.md', 'restricted/k.txt', 'AGENTS.md', 'tests/test_app.py']
        code, report = report_of(self.verify_args(self.contract(modified_paths=paths)))
        self.assertEqual((code, report), (2, golden('blocked_scope_violations')))


class CliPaths(unittest.TestCase):
    def test_runs_from_outside_the_repository_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            for args in (('codes',), ('status',)):
                from_root = run_cli(*args, cwd=ROOT)
                elsewhere = run_cli(*args, cwd=tmp)
                self.assertEqual(elsewhere, from_root, args)
                self.assertEqual(elsewhere[0], 0, args)
            code, output, err = run_cli('doctor', cwd=tmp)
            self.assertEqual((code, err), (0, b''))
            self.assertIn(b'skill inventory: NONE in the current directory', output)
            vcode, vout, verr = run_cli('doctor', '--verbose', cwd=tmp)
            self.assertEqual((vcode, verr), (0, b''))
            self.assertIn(f'framework root: INFO ({ROOT})'.encode(), vout)
            self.assertEqual(run_cli('codes', cwd=tmp), run_direct('codes', cwd=tmp))

    def test_missing_verifier_fails_closed_even_if_cwd_has_one(self):
        # a copy of the package whose parent has no scripts/verify_scope.py; the cwd holds a decoy verifier that
        # would print DECOY if the CLI resolved the verifier from the working directory instead of the module
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as decoy:
            shutil.copytree(ROOT / 'kuwaken', Path(tmp) / 'kuwaken', ignore=shutil.ignore_patterns('__pycache__'))
            (Path(decoy) / 'scripts').mkdir()
            (Path(decoy) / 'scripts' / 'verify_scope.py').write_text('print("DECOY")\n')
            code, out, err = run_cli('codes', cwd=decoy, env=cli_env(PYTHONPATH=tmp))
        self.assertEqual((code, out), (2, b''))
        self.assertIn(b'BLOCKED', err)
        self.assertIn(b'verifier', err)

    def test_in_process_missing_or_symlinked_verifier_is_blocked(self):
        from kuwaken import cli
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'absent.py'
            link = Path(tmp) / 'link.py'
            try:
                link.symlink_to(VERIFIER)
            except (OSError, NotImplementedError):
                link = None
            for target in (missing, link):
                if target is None:
                    continue
                err = io.StringIO()
                with mock.patch.object(cli, 'VERIFIER', target), mock.patch.object(sys, 'stderr', err):
                    self.assertEqual(cli.main(['codes']), 2)
                self.assertIn('BLOCKED', err.getvalue())

    def test_signal_or_start_failure_is_blocked(self):
        from kuwaken import cli
        err = io.StringIO()
        with mock.patch.object(cli.subprocess, 'run', side_effect=OSError('x')), mock.patch.object(sys, 'stderr', err):
            self.assertEqual(cli.main(['codes']), 2)
        done = subprocess.CompletedProcess([], -9)
        with mock.patch.object(cli.subprocess, 'run', return_value=done), mock.patch.object(sys, 'stderr', err):
            self.assertEqual(cli.main(['codes']), 2)

    def test_usage_and_unknown_commands(self):
        self.assertEqual(run_cli()[0], 2)
        self.assertEqual(run_cli('--help')[0], 0)
        code, out, err = run_cli('frobnicate')
        self.assertEqual((code, out), (2, b''))
        self.assertIn(b'unknown command', err)
        self.assertEqual(run_cli('doctor', 'extra')[0], 2)
        self.assertEqual(run_cli('status', '--bogus')[0], 2)


class CliDoctorAndStatus(base_tests.Fixture):
    def test_doctor_reports_unknowns_and_claims_no_enforcement(self):
        code, out, _ = run_cli('doctor')
        text = out.decode()
        self.assertEqual(code, 0)
        self.assertIn('RESULT: READY', text)
        self.assertGreaterEqual(text.count(': UNKNOWN'), 5)
        self.assertIn('sandbox and permissions: UNKNOWN', text)
        self.assertIn('enforces nothing', text)
        self.assertNotRegex(text, r'sandbox[^\n]*: OK')

    def test_doctor_preflight_reports_separate_facts_and_classifications(self):
        code, out, err = run_cli('doctor', 'preflight')
        text = out.decode()
        self.assertEqual(code, 0)
        self.assertEqual(err, b'')
        self.assertRegex(text, re.compile(r'^fact\.interpreter=(?:[A-Za-z0-9_.-]+ [0-9.]+|UNKNOWN)$', re.M))
        self.assertIn('fact.permission_context=UNKNOWN', text)
        self.assertIn('classification.enforcement=UNKNOWN', text)
        self.assertIn('classification.shell.semantic_equivalence=', text)
        self.assertIn('note=disposable fixture results apply only to this fixture', text)
        self.assertIn('fact.provider.copilot.version=', text)

    def test_doctor_preflight_rejects_unbounded_arguments(self):
        self.assertEqual(run_cli('doctor', 'preflight', '--json')[0], 2)

    def test_doctor_repo_reads_target_skills_without_writing(self):
        self.write('.agents/skills/kuwaken/SKILL.md', 'fixture skill\n')
        cwd = self.meta / 'empty'
        cwd.mkdir()
        link = self.meta / 'target'
        link.symlink_to(self.repo, target_is_directory=True)
        before = tree_digest(cwd), tree_digest(self.repo)

        code, out, err = run_cli('doctor', '--repo', '../target', cwd=cwd)
        self.assertEqual((code, err), (0, b''))
        self.assertIn(b'skill project-agents kuwaken: PRESENT', out)
        self.assertRegex(out, rb'provider codex: [^\n]+ project_skill=PRESENT\b')

        code, out, err = run_cli('doctor', '--repo', str(cwd), cwd=self.repo)
        self.assertEqual((code, err), (0, b''))
        self.assertIn(b'skill inventory: NONE in the specified repository\n', out)
        self.assertRegex(out, rb'provider codex: [^\n]+ project_skill=NOT_SEEN\b')

        code, out, err = run_cli('doctor', cwd=cwd)
        self.assertEqual((code, err), (0, b''))
        self.assertIn(b'skill inventory: NONE in the current directory\n', out)
        self.assertRegex(out, rb'provider codex: [^\n]+ project_skill=NOT_SEEN\b')
        code, out, err = run_cli('doctor', cwd=self.repo)
        self.assertEqual((code, err), (0, b''))
        self.assertIn(b'skill project-agents kuwaken: PRESENT', out)
        self.assertEqual((tree_digest(cwd), tree_digest(self.repo)), before)

    def test_doctor_repo_rejects_invalid_paths(self):
        missing = self.meta / 'missing\x1b\npath'
        broken = self.meta / 'broken'
        broken.symlink_to(missing)
        loop = self.meta / 'loop'
        loop.symlink_to(loop.name)
        for path in (str(missing), str(self.meta / 'out.txt'), str(broken), str(loop), ''):
            with self.subTest(path=path):
                code, out, err = run_cli('doctor', '--repo', path)
                self.assertEqual(code, 2)
                self.assertNotIn(b'RESULT: READY', out)
                self.assertIn(b'directory', err)
                self.assertNotRegex(err.rstrip(b'\n'), rb'[^\x20-\x7e]')

        # Subprocess argv cannot carry NUL, so exercise the Python entry point directly.
        from kuwaken import cli
        with mock.patch('sys.stdout', new_callable=io.StringIO) as out, \
             mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(['doctor', '--repo', 'bad\x00path']), 2)
        self.assertNotIn('RESULT: READY', out.getvalue())
        self.assertIn('directory', err.getvalue())
        self.assertNotIn('\x00', err.getvalue())

    def test_doctor_rejects_malformed_arguments_with_usage(self):
        for args in (('--repo',), ('--repo', 'a', 'b'), ('extra',), ('--bogus',)):
            with self.subTest(args=args):
                code, out, err = run_cli('doctor', *args)
                self.assertEqual(code, 2)
                self.assertNotIn(b'RESULT: READY', out)
                self.assertIn(b'usage:', err)

    def test_doctor_without_git_is_blocked(self):
        with tempfile.TemporaryDirectory() as empty:
            code, out, _ = run_cli('doctor', env=cli_env(PATH=empty))
        self.assertEqual(code, 2)
        self.assertIn('git: FAIL', out.decode())
        self.assertIn('RESULT: BLOCKED', out.decode())

    def test_doctor_and_status_write_nothing(self):
        before = tree_digest(ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            empty_before = tree_digest(tmp)
            for args in (('doctor',), ('doctor', 'preflight'), ('status',), ('status', '--repo', str(self.repo))):
                run_cli(*args, cwd=tmp)
            self.assertEqual(tree_digest(tmp), empty_before)
        before_repo = tree_digest(self.repo)
        run_cli('status', '--repo', str(self.repo))
        self.assertEqual(tree_digest(self.repo), before_repo)
        self.assertEqual(tree_digest(ROOT), before)

    def test_status_reads_head_without_git(self):
        with tempfile.TemporaryDirectory() as empty:  # no git on PATH: proves Git is not invoked
            code, out, _ = run_cli('status', '--repo', str(self.repo), env=cli_env(PATH=empty))
        text = out.decode()
        self.assertEqual(code, 0)
        self.assertIn(f'head: {self.base}', text)
        self.assertRegex(text, r'branch: (master|main)')
        self.assertIn('working tree state: UNKNOWN', text)
        self.assertIn('active task: NOT INITIALIZED', text)

    def test_status_packed_refs_detached_and_worktree(self):
        git(self.repo, 'pack-refs', '--all')
        text = run_cli('status', '--repo', str(self.repo))[1].decode()
        self.assertIn(f'head: {self.base}', text)
        git(self.repo, 'checkout', '-q', '--detach')
        text = run_cli('status', '--repo', str(self.repo))[1].decode()
        self.assertIn('branch: (detached)', text)
        self.assertIn(f'head: {self.base}', text)
        linked = self.repo.parent / 'linked'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'side', str(linked))
        text = run_cli('status', '--repo', str(linked))[1].decode()
        self.assertIn('branch: side', text)
        self.assertIn(f'head: {self.base}', text)

    def test_status_not_a_repository_is_unknown_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run_cli('status', '--repo', tmp)
        self.assertEqual(code, 0)
        self.assertIn('git: UNKNOWN', out.decode())

    def test_status_task_context_pointer_and_symlink_refusal(self):
        folder = self.repo / '.ai-sdlc-lite'
        folder.mkdir()
        (folder / 'task-context.json').write_text(json.dumps(
            {'contract': 'tasks/T/TASK.md', 'checklist': 'tasks/T/CHECKLIST.md', 'result': 'tasks/T/RESULT.md'}))
        text = run_cli('status', '--repo', str(self.repo))[1].decode()
        self.assertIn('active task contract: tasks/T/TASK.md', text)
        self.assertIn('task approval: UNVERIFIED', text)
        (folder / 'task-context.json').write_text('[1]')
        self.assertIn('not a JSON object', run_cli('status', '--repo', str(self.repo))[1].decode())
        (folder / 'task-context.json').unlink()
        (folder / 'target.json').write_text('{}')
        try:
            (folder / 'task-context.json').symlink_to('target.json')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertIn('symlink; not read', run_cli('status', '--repo', str(self.repo))[1].decode())


CANARY = 'CANARY-SECRET-7f3a91'


class CliGitMetadata(base_tests.Fixture):
    """Repository Git metadata is untrusted: crafted HEAD, refs, pointer files and commondir must never make
    `status` read or print anything outside the validated Git directory. Synthetic fixtures, harmless canaries."""

    def setUp(self):
        super().setUp()
        self.sandbox = self.meta / 'sandbox'
        self.sandbox.mkdir()
        # canaries at every location a traversal could plausibly reach
        self.canary_files = []
        for place in (self.sandbox, self.sandbox / 'evil', self.sandbox / 'evil' / '.git',
                      self.sandbox / 'evil' / '.git' / 'refs', self.sandbox / 'outside'):
            place.mkdir(parents=True, exist_ok=True)
            for name in ('canary.txt', 'HEAD', 'packed-refs', 'main'):
                path = place / name
                if not path.exists():
                    path.write_text(f'{CANARY} more words\n')
                    self.canary_files.append(path)
        self.evil = self.sandbox / 'evil'
        (self.evil / '.git' / 'objects').mkdir(exist_ok=True)  # structurally a Git directory; HEAD is set per test

    def status(self, repo, **env):
        return run_cli('status', '--repo', str(repo), env=cli_env(**env) if env else None)

    def assert_contained(self, repo, expect=None, **env):
        before = tree_digest(self.sandbox)
        code, out, err = self.status(repo, **env)
        self.assertEqual(code, 0, err)
        text = (out + err).decode()
        self.assertNotIn(CANARY, text, 'file contents leaked')
        self.assertNotIn('more words', text)
        self.assertEqual(tree_digest(self.sandbox), before, 'status wrote something')
        for needle in expect or ():
            self.assertIn(needle, text)
        return text

    def head(self, text, ref_file_text=None):
        (self.evil / '.git' / 'HEAD').write_text(text)

    def test_the_original_traversal_exploit_is_contained(self):
        self.head('ref: ../../canary.txt\n')
        text = self.assert_contained(self.evil, expect=['branch: UNKNOWN', 'head: UNKNOWN'])
        self.assertNotIn('canary.txt', text)

    def test_unsafe_symbolic_refs_are_rejected(self):
        bad = ['../../canary.txt', '/etc/passwd', '/tmp/x', 'refs/../../../canary.txt', 'refs/heads/../../../canary.txt',
               'refs//heads/main', 'refs/heads/', 'refs/heads/./main', 'refs/heads/.hidden', 'refs\\heads\\main',
               'refs/heads/a b', 'refs/heads/a:b', 'refs/heads/a*b', 'refs/heads/a?b', 'refs/heads/a[b', 'refs/heads/a^b',
               'refs/heads/a~1', 'refs/heads/main.lock', 'refs/heads/a@{1}', 'heads/main', 'main', 'refs', 'refs/',
               'refs/heads/\x01evil', 'refs/heads/' + 'a' * 300, 'C:\\canary.txt', '~/canary.txt', '$HOME/x']
        for ref in bad:
            with self.subTest(ref=ref):
                self.head(f'ref: {ref}\n')
                text = self.assert_contained(self.evil, expect=['branch: UNKNOWN', 'head: UNKNOWN'])
                self.assertNotIn('canary', text.lower())

    def test_malformed_head_contents_are_unknown(self):
        for content in ('', '\n', 'ref:', 'ref: ', 'ref:\n', f'{CANARY}\n', f'ref {CANARY}\n', 'garbage here\n',
                        'ref: refs/heads/main extra\n', 'ref: refs/heads/ma\x00in\n', '\x00\x01\x02', '"quoted"',
                        'gitdir: ../canary.txt\n'):
            with self.subTest(content=content):
                self.head(content)
                self.assert_contained(self.evil, expect=['branch: UNKNOWN', 'head: UNKNOWN'])

    def test_non_hex_and_wrong_length_object_ids_are_unknown(self):
        refs = self.evil / '.git' / 'refs' / 'heads'
        refs.mkdir(parents=True)
        self.head('ref: refs/heads/main\n')
        for content in ('z' * 40, 'g' * 64, 'A' * 40, 'a' * 39, 'a' * 41, 'a' * 63, 'a' * 65, ('a' * 40) + ' ' + CANARY,
                        CANARY, 'ref: refs/heads/other', '../../canary.txt', ''):
            with self.subTest(content=content):
                (refs / 'main').write_text(content + '\n')
                self.assert_contained(self.evil, expect=['branch: main', 'head: UNKNOWN'])
        for content in ('z' * 40, 'a' * 39, ('a' * 40) + 'x'):
            with self.subTest(detached=content):
                self.head(content + '\n')
                self.assert_contained(self.evil, expect=['branch: UNKNOWN', 'head: UNKNOWN'])
        (refs / 'main').unlink()
        (self.evil / '.git' / 'packed-refs').write_text(f'# pack-refs\n{"z" * 40} refs/heads/main\n')
        self.head('ref: refs/heads/main\n')
        self.assert_contained(self.evil, expect=['head: UNKNOWN'])
        (self.evil / '.git' / 'packed-refs').write_text(f'{CANARY} refs/heads/main\n{"a" * 40} refs/heads/main extra\n')
        self.assert_contained(self.evil, expect=['head: UNKNOWN'])

    def test_valid_detached_head_and_loose_and_packed_refs_still_work(self):
        good, other = 'a' * 40, 'b' * 64
        self.head(good + '\n')
        self.assert_contained(self.evil, expect=['branch: (detached)', f'head: {good}'])
        self.head(other + '\n')
        self.assert_contained(self.evil, expect=['branch: (detached)', f'head: {other}'])
        self.head('ref: refs/heads/feature/x-1\n')
        loose = self.evil / '.git' / 'refs' / 'heads' / 'feature'
        loose.mkdir(parents=True)
        (loose / 'x-1').write_text(good + '\n')
        self.assert_contained(self.evil, expect=['branch: feature/x-1', f'head: {good}'])
        (loose / 'x-1').unlink()
        (self.evil / '.git' / 'packed-refs').write_text(f'# pack-refs with: peeled\n{other} refs/heads/feature/x-1\n^{good}\n')
        self.assert_contained(self.evil, expect=['branch: feature/x-1', f'head: {other}'])

    def test_symlink_escapes_are_not_followed(self):
        canary = self.sandbox / 'outside' / 'canary.txt'
        git_dir = self.evil / '.git'
        (git_dir / 'refs' / 'heads').mkdir(parents=True)
        # final component symlink
        self.head('ref: refs/heads/main\n')
        link = git_dir / 'refs' / 'heads' / 'main'
        try:
            link.symlink_to(canary)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assert_contained(self.evil, expect=['head: UNKNOWN'])
        link.unlink()
        # intermediate directory symlink
        (git_dir / 'refs' / 'heads').rmdir()
        (git_dir / 'refs' / 'heads').symlink_to(self.sandbox / 'outside', target_is_directory=True)
        (self.sandbox / 'outside' / 'main').write_text(f'{CANARY}\n')
        self.assert_contained(self.evil, expect=['head: UNKNOWN'])
        (git_dir / 'refs' / 'heads').unlink()
        # HEAD itself a symlink
        (git_dir / 'HEAD').unlink()
        (git_dir / 'HEAD').symlink_to(canary)
        self.assert_contained(self.evil, expect=['git: UNKNOWN'])
        (git_dir / 'HEAD').unlink()
        (git_dir / 'HEAD').write_text('ref: refs/heads/main\n')
        # packed-refs symlink
        (git_dir / 'packed-refs').unlink()
        (git_dir / 'packed-refs').symlink_to(canary)
        self.assert_contained(self.evil, expect=['head: UNKNOWN'])

    def test_symlinked_git_directory_and_task_context_are_refused(self):
        real = self.sandbox / 'realgit'
        real.mkdir()
        (real / 'HEAD').write_text('ref: refs/heads/main\n')
        (real / 'objects').mkdir()
        repo = self.sandbox / 'viasymlink'
        repo.mkdir()
        try:
            (repo / '.git').symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assert_contained(repo, expect=['git: UNKNOWN'])
        folder = self.evil / '.ai-sdlc-lite'
        folder.mkdir()
        (folder / 'task-context.json').symlink_to(self.sandbox / 'outside' / 'canary.txt')
        self.assert_contained(self.evil, expect=['symlink; not read'])

    def test_malicious_git_pointer_files_are_rejected(self):
        repo = self.sandbox / 'pointer'
        repo.mkdir()
        target_dir = self.sandbox / 'outside'
        (target_dir / 'HEAD').write_text('ref: refs/heads/main\n')  # a HEAD, but not a Git directory (no objects/)
        for content in ('gitdir: ../outside\n', f'gitdir: {target_dir}\n', 'gitdir: /\n', 'gitdir: /etc\n',
                        f'gitdir: {self.sandbox}/outside/canary.txt\n', 'gitdir:\n', 'gitdir: \n', 'garbage\n',
                        f'{CANARY}\n', 'gitdir: ../outside\x00x\n', 'gitdir: ../out\x1bside\n', '\x00\x00', ''):
            with self.subTest(content=content):
                (repo / '.git').write_text(content)
                self.assert_contained(repo, expect=['git: UNKNOWN'])

    def test_legitimate_git_pointer_separate_git_dir_works(self):
        outside = self.sandbox / 'separate-git'
        repo = self.sandbox / 'work'
        git(self.sandbox, 'init', '-q', '--separate-git-dir', str(outside), str(repo))
        git(repo, '-c', 'maintenance.autoDetach=false', 'commit', '-q', '--allow-empty', '-m', 'c')  # maintenance finishes before the first digest
        oid = git(repo, 'rev-parse', 'HEAD')
        self.assertTrue((repo / '.git').is_file())
        self.assert_contained(repo, expect=[f'head: {oid}'])

    def test_malicious_commondir_is_rejected(self):
        main = self.sandbox / 'mainrepo'
        git(self.sandbox, 'init', '-q', str(main))
        git(main, '-c', 'maintenance.autoDetach=false', 'commit', '-q', '--allow-empty', '-m', 'c')  # maintenance finishes before the first digest
        linked = self.sandbox / 'linked'
        git(main, 'worktree', 'add', '-q', '-b', 'side', str(linked))
        entry = main / '.git' / 'worktrees' / 'linked'
        victim = self.sandbox / 'outside'
        (victim / 'objects').mkdir(exist_ok=True)
        (victim / 'refs' / 'heads').mkdir(parents=True, exist_ok=True)
        (victim / 'refs' / 'heads' / 'side').write_text(f'{CANARY}\n')
        (victim / 'packed-refs').write_text(f'{CANARY} refs/heads/side\n')
        original = (entry / 'commondir').read_text()
        for content in ('../../../outside\n', f'{victim}\n', '/\n', '..\n', '.\n', '../..//x\n', f'{CANARY}\n', ''):
            with self.subTest(commondir=content):
                (entry / 'commondir').write_text(content)
                self.assert_contained(linked, expect=['git: UNKNOWN'])
        (entry / 'commondir').write_text(original)
        # a back-link that does not name this worktree is also refused
        original_back = (entry / 'gitdir').read_text()
        (entry / 'gitdir').write_text(str(victim / '.git') + '\n')
        self.assert_contained(linked, expect=['git: UNKNOWN'])
        (entry / 'gitdir').write_text(original_back)
        # and the untouched layout works
        self.assert_contained(linked, expect=['branch: side', 'head: ' + git(main, 'rev-parse', 'HEAD')])

    def test_commondir_in_a_plain_git_directory_is_refused(self):
        self.head('ref: refs/heads/main\n')
        (self.evil / '.git' / 'commondir').write_text('../../outside\n')
        self.assert_contained(self.evil, expect=['git: UNKNOWN'])

    def test_valid_repository_outside_the_framework_checkout_and_linked_worktree(self):
        repo = self.sandbox / 'real'
        git(self.sandbox, 'init', '-q', str(repo))
        git(repo, '-c', 'maintenance.autoDetach=false', 'commit', '-q', '--allow-empty', '-m', 'c')  # maintenance finishes before the first digest
        oid = git(repo, 'rev-parse', 'HEAD')
        self.assertFalse(str(repo).startswith(str(ROOT)))
        self.assert_contained(repo, expect=[f'head: {oid}', 'working tree state: UNKNOWN'])
        git(repo, 'pack-refs', '--all')
        self.assert_contained(repo, expect=[f'head: {oid}'])
        git(repo, 'worktree', 'add', '-q', '-b', 'wt', str(self.sandbox / 'wt'))
        self.assert_contained(self.sandbox / 'wt', expect=['branch: wt', f'head: {oid}'])
        git(repo, 'checkout', '-q', '--detach')
        self.assert_contained(repo, expect=['branch: (detached)', f'head: {oid}'])

    def test_untrusted_task_context_values_are_not_echoed_unsafely(self):
        folder = self.evil / '.ai-sdlc-lite'
        folder.mkdir()
        (self.evil / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        record = {'contract': '../../canary.txt', 'checklist': '/etc/passwd', 'result': 'a/\x1b[31mred'}
        (folder / 'task-context.json').write_text(json.dumps(record))
        text = self.assert_contained(self.evil)
        self.assertNotIn('\x1b', text)
        self.assertNotIn('/etc/passwd', text)
        self.assertEqual(text.count('active task contract: UNKNOWN'), 1)
        self.assertIn('active task checklist: UNKNOWN', text)
        self.assertIn('active task result: UNKNOWN', text)

    def test_status_executes_no_repository_defined_program(self):
        marker = self.sandbox / 'EXECUTED'
        script = self.sandbox / 'hook.sh'
        script.write_text(f'#!/bin/sh\ntouch {marker}\n')
        script.chmod(0o755)
        repo = self.sandbox / 'hostile'
        git(self.sandbox, 'init', '-q', str(repo))
        git(repo, '-c', 'maintenance.autoDetach=false', 'commit', '-q', '--allow-empty', '-m', 'c')  # maintenance finishes before the first digest
        config = repo / '.git' / 'config'
        config.write_text(config.read_text() + f'[core]\n\tfsmonitor = {script}\n\thooksPath = {self.sandbox}\n')
        hooks = repo / '.git' / 'hooks'
        hooks.mkdir(exist_ok=True)
        (hooks / 'reference-transaction').write_text(f'#!/bin/sh\ntouch {marker}\n')
        (hooks / 'reference-transaction').chmod(0o755)
        with tempfile.TemporaryDirectory() as empty:  # no git on PATH at all
            self.assert_contained(repo, expect=['head: '], PATH=empty)
        self.assertFalse(marker.exists(), 'a repository-defined program ran')

    def test_validators_unit_table(self):
        from kuwaken import cli
        self.assertTrue(cli._oid_ok('0' * 40) and cli._oid_ok('f' * 64))
        for bad in ('', 'F' * 40, 'f' * 41, 'g' * 40, None, 5, ' ' + 'a' * 39, 'a' * 39 + '\n'):
            self.assertFalse(cli._oid_ok(bad), repr(bad))
        for good in ('refs/heads/main', 'refs/heads/feature/x-1', 'refs/tags/v1.0', 'refs/remotes/origin/main'):
            self.assertTrue(cli._ref_ok(good), good)
        for bad in ('', None, 'refs', '/refs/heads/x', 'refs/heads/../x', 'refs/heads//x', 'refs/heads/x/'):
            self.assertFalse(cli._ref_ok(bad), repr(bad))
        self.assertIsNone(cli._read_regular(self.sandbox, '..', 'x'))
        self.assertIsNone(cli._read_regular(self.sandbox, 'a/b'))
        self.assertIsNone(cli._read_regular(self.sandbox, 'evil'))  # a directory, not a regular file
        self.assertIsNone(cli._read_regular(self.sandbox))


UNSAFE_CHARS = {
    'U+009B C1 CSI': '\u009b', 'U+0085 NEL': '\u0085', 'U+2028 line separator': '\u2028',
    'U+2029 paragraph separator': '\u2029', 'U+202E right-to-left override': '\u202e', 'U+200B zero-width space': '\u200b',
    'U+001B ESC': '\x1b', 'U+0007 BEL': '\x07', 'U+007F DEL': '\x7f', 'U+200F RLM': '\u200f', 'U+2066 LRI': '\u2066',
    'U+FEFF BOM': '\ufeff', 'U+E0041 tag letter': '\U000e0041', 'U+E000 private use': '\ue000', 'U+FFFD replacement': '\ufffd',
    'U+00A0 no-break space': '\u00a0', 'U+2002 en space': '\u2002', 'U+2003 em space': '\u2003', 'U+202F narrow nbsp': '\u202f',
    'U+205F medium math space': '\u205f', 'U+3000 ideographic space': '\u3000', 'U+1680 ogham space': '\u1680',
    'U+180E mongolian vowel separator': '\u180e', 'U+2060 word joiner': '\u2060', 'U+00AD soft hyphen': '\u00ad',
}
SAFE_BRANCHES = ('feature/\u00fcn\u00efcode', 'rama/\u65e5\u672c\u8a9e', '\u0432\u0435\u0442\u043a\u0430', 'caf\u00e9', 'cafe\u0301',
                 'x-\U0001f642', 'fix/\u0627\u062e\u062a\u0628\u0627\u0631')


class CliUnicodeDisplay(base_tests.Fixture):
    """Branch names, task pointers and paths come from untrusted repositories: unsafe text must never reach the
    terminal (stdout or stderr); ordinary Unicode must keep working."""

    def setUp(self):
        super().setUp()
        self.target = self.meta / 'target'
        (self.target / '.git' / 'objects').mkdir(parents=True)
        (self.target / '.git' / 'refs' / 'heads').mkdir(parents=True)

    def run_status(self, repo=None, **env):
        code, out, err = run_cli('status', '--repo', str(repo or self.target), env=cli_env(**env))
        self.assertEqual((code, err), (0, b''))
        return out.decode('utf-8', errors='strict')

    def set_head(self, ref):
        (self.target / '.git' / 'HEAD').write_bytes(f'ref: {ref}\n'.encode('utf-8', errors='surrogatepass'))

    def set_context(self, **values):
        folder = self.target / '.ai-sdlc-lite'
        folder.mkdir(exist_ok=True)
        record = {'contract': 'tasks/T/TASK.md', 'checklist': 'tasks/T/CHECKLIST.md', 'result': 'tasks/T/RESULT.md'}
        record.update(values)
        (folder / 'task-context.json').write_text(json.dumps(record))

    def run_status_inprocess(self, repo=None):
        import contextlib, io
        from kuwaken import cli as cli_mod
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(['status', '--repo', str(repo or self.target)])
        self.assertEqual((code, err.getvalue()), (0, ''))
        text = out.getvalue()
        text.encode('utf-8', errors='strict')
        return text

    def test_unsafe_characters_in_branch_names_are_never_printed(self):
        self.set_head('refs/heads/main')
        first = True
        for label, char in UNSAFE_CHARS.items():
            for template in ('refs/heads/a{c}b', 'refs/heads/{c}lead', 'refs/heads/trail{c}', 'refs/heads/dir/{c}/leaf'):
                with self.subTest(char=label, template=template):
                    self.set_head(template.format(c=char))
                    text = self.run_status() if first else self.run_status_inprocess()
                    first = False
                    self.assertNotIn(char, text)
                    self.assertIn('branch: UNKNOWN', text)
                    self.assertIn('head: UNKNOWN', text)

    def test_unsafe_characters_in_task_context_are_never_printed(self):
        self.set_head('refs/heads/main')
        first = True
        for label, char in UNSAFE_CHARS.items():
            for key in ('contract', 'checklist', 'result'):
                with self.subTest(char=label, key=key):
                    self.set_context(**{key: f'tasks/a{char}b.md'})
                    text = self.run_status() if first else self.run_status_inprocess()
                    first = False
                    self.assertNotIn(char, text)
                    self.assertIn(f'active task {key}: UNKNOWN', text)

    def test_lone_surrogates_are_rejected_in_context_and_branch(self):
        self.set_head('refs/heads/main')
        (self.target / '.ai-sdlc-lite').mkdir()
        # JSON text with an escaped lone surrogate, which Python decodes to a str that cannot be encoded
        (self.target / '.ai-sdlc-lite' / 'task-context.json').write_text(
            '{"contract": "tasks/a\\ud800b.md", "checklist": "\\udc80", "result": "ok/RESULT.md"}')
        text = self.run_status()
        self.assertIn('active task contract: UNKNOWN', text)
        self.assertIn('active task checklist: UNKNOWN', text)
        self.assertIn('active task result: ok/RESULT.md', text)
        # the invalid UTF-8 encoding of a surrogate inside HEAD
        (self.target / '.git' / 'HEAD').write_bytes(b'ref: refs/heads/a\xed\xa0\x80b\n')
        text = self.run_status()
        self.assertIn('branch: UNKNOWN', text)
        self.assertNotIn('\ufffd', text)
        # in-process: a str holding a surrogate is unsafe, and printing never raises
        from kuwaken import cli
        self.assertFalse(cli._display_safe('a\ud800b'))
        self.assertFalse(cli._ref_ok('refs/heads/a\ud800b'))
        self.assertIsNone(cli._safe_pointer('tasks/\ud800'))

    def test_ordinary_unicode_branch_names_still_work(self):
        for name in SAFE_BRANCHES:
            with self.subTest(branch=name):
                self.set_head(f'refs/heads/{name}')
                self.assertIn(f'branch: {name}\n', self.run_status())

    def test_ordinary_unicode_and_spaces_in_task_pointers_still_work(self):
        self.set_head('refs/heads/main')
        for value in ('tasks/\u65e5\u672c\u8a9e/TASK.md', 'tasks/my docs/TASK.md', 'tasks/caf\u00e9/\u00fc.md', 'a\U0001f642/b.md'):
            with self.subTest(value=value):
                self.set_context(contract=value)
                self.assertIn(f'active task contract: {value}\n', self.run_status())
        for value in (' tasks/x.md', 'tasks/x.md ', '  ', 'tasks//x.md', './x.md'):
            with self.subTest(rejected=value):
                self.set_context(contract=value)
                self.assertIn('active task contract: UNKNOWN', self.run_status())

    def test_unsafe_repository_path_is_escaped_not_printed(self):
        base = self.meta / 'paths'
        base.mkdir()
        for label, char in (('ESC', '\x1b'), ('RLO', '\u202e'), ('CSI', '\u009b'), ('NEL', '\u0085')):
            with self.subTest(char=label):
                repo = base / f'r{char}x'
                try:
                    (repo / '.git' / 'objects').mkdir(parents=True)
                except (OSError, ValueError):
                    self.skipTest('filesystem rejects the name')
                (repo / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
                text = self.run_status(repo)
                self.assertNotIn(char, text)
                self.assertIn('repository: ', text)
                self.assertIn('branch: main', text)

    def test_unencodable_output_is_escaped_without_a_traceback(self):
        self.set_head('refs/heads/feature/\u00fcn\u00ef')
        code, out, err = run_cli('status', '--repo', str(self.target), env=cli_env(PYTHONIOENCODING='ascii'))
        self.assertEqual((code, err), (0, b''))
        self.assertIn(b'branch: feature/\\xfcn\\xef', out)

    def test_unicode_separators_do_not_alter_how_metadata_is_parsed(self):
        oid = 'a' * 40
        self.set_head('refs/heads/main')
        packed = self.target / '.git' / 'packed-refs'
        for sep in ('\u00a0', '\u3000', '\u2003', '\t', '  '):
            with self.subTest(separator=repr(sep)):
                packed.write_text(f'{oid}{sep}refs/heads/main\n')
                self.assertIn('head: UNKNOWN', self.run_status())
        packed.write_text(f'{oid} refs/heads/main\n')
        self.assertIn(f'head: {oid}', self.run_status())
        for tail in ('\u2028', '\u2029', '\u0085', '\u3000', '\u205f'):
            with self.subTest(tail=repr(tail)):
                self.set_head(f'refs/heads/main{tail}')
                text = self.run_status()
                self.assertIn('branch: UNKNOWN', text)
                self.assertNotIn(tail, text)

    def test_display_rules_unit_table(self):
        from kuwaken import cli
        for label, char in UNSAFE_CHARS.items():
            self.assertFalse(cli._display_safe(f'a{char}b'), label)
            self.assertFalse(cli._ref_ok(f'refs/heads/a{char}b'), label)
            self.assertIsNone(cli._safe_pointer(f'a{char}b'), label)
        for name in SAFE_BRANCHES:
            self.assertTrue(cli._display_safe(name), name)
            self.assertTrue(cli._ref_ok('refs/heads/' + name), name)
        self.assertTrue(cli._display_safe('plain text with spaces'))
        self.assertFalse(cli._display_safe(None))


class PreflightRemediation(unittest.TestCase):
    """Deterministic, offline coverage of the bounded preflight helpers (no provider or model is run)."""

    def setUp(self):
        from kuwaken import preflight
        self.pf = preflight

    def python_run(self, code, **kw):
        return self.pf._bounded_run([sys.executable, '-c', code], **kw)

    def test_missing_and_invalid_executables_are_unknown(self):
        self.assertIsNone(self.pf._validated_executable('kuwaken-no-such-executable'))
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'plain').write_text('x')
            (Path(directory) / 'plain').chmod(0o644)
            (Path(directory) / 'adir').mkdir()
            with mock.patch.dict(os.environ, {'PATH': directory}):
                self.assertIsNone(self.pf._validated_executable('plain'))
                self.assertIsNone(self.pf._validated_executable('adir'))
        self.assertEqual(self.pf._bounded_run(['/nonexistent/kuwaken'])[0], 'ERROR')

    def test_bounded_run_timeout_nonzero_and_output_limit(self):
        self.assertEqual(self.python_run('import time; time.sleep(30)', timeout=0.3)[0], 'TIMEOUT')
        self.assertEqual(self.python_run('raise SystemExit(3)')[0], 'NONZERO')
        status, out, err = self.python_run('import sys; sys.stdout.write("x" * 5000000)', limit=100)
        self.assertEqual(status, 'OUTPUT_LIMIT')
        self.assertLessEqual(len(out), 101)
        self.assertEqual(self.python_run('import sys; sys.stderr.write("y" * 5000000)', limit=100)[0], 'OUTPUT_LIMIT')
        self.assertEqual(self.python_run('print("ok")')[:2], ('OK', b'ok' + os.linesep.encode()))

    def test_version_probe_encoding_and_control_characters(self):
        path = Path('/bin/true')
        with mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'\xff\xfe', b'')):
            self.assertEqual(self.pf._version_probe(path), ('ENCODING', None))
        with mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'\x1b]0;pwn\x07tool 1.2.3\n', b'')):
            self.assertEqual(self.pf._version_probe(path), ('OK', '1.2.3'))
        with mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'\x1b[31mno number\n', b'')):
            self.assertEqual(self.pf._version_probe(path), ('NO_VERSION', None))
        self.assertEqual(self.pf._version_number('GNU bash, version 5.3.20(1)-release'), '5.3.20')
        for failure in ('TIMEOUT', 'NONZERO', 'OUTPUT_LIMIT', 'ERROR'):
            with mock.patch.object(self.pf, '_bounded_run', return_value=(failure, b'', b'')):
                self.assertEqual(self.pf._version_probe(path), (failure, None))

    def test_shell_semantic_equivalence_is_validated_and_normalized(self):
        with tempfile.TemporaryDirectory() as fixture:
            def sample(directory):
                return f'fixture=capability-preflight\n{directory}\nquoted=a  b\noperation=print-and-cwd\n'

            good = sample(fixture)
            link = Path(fixture).parent / ('kuwaken-link-' + os.path.basename(fixture))
            link.symlink_to(fixture)
            try:
                logical = sample(link)
                bash = self.pf._normalize_fixture(good, fixture)
                fish = self.pf._normalize_fixture(logical, fixture)
            finally:
                link.unlink()
            self.assertEqual(self.pf._classify_equivalence(bash, fish), 'PASS')
            for bad in ('', '\n', 'garbage\n', good + 'extra\n', None, 'fixture=other\nx\nquoted=a  b\noperation=print-and-cwd\n',
                        'fixture=capability-preflight\nx\nquoted=ab\noperation=print-and-cwd\n'):
                self.assertIsNone(self.pf._normalize_fixture(bad, fixture))
            self.assertEqual(self.pf._classify_equivalence(None, None), 'UNKNOWN')
            with tempfile.TemporaryDirectory() as elsewhere:
                wrong = self.pf._normalize_fixture(sample(elsewhere), fixture)
            self.assertEqual(self.pf._classify_equivalence(bash, wrong), 'MISMATCH')
            self.assertEqual(self.pf._classify_equivalence(wrong, wrong), 'UNKNOWN')

    def test_identical_malformed_shell_output_never_passes(self):
        def fake(name, path, cwd):
            return 'OK', ''

        with mock.patch.object(self.pf, '_validated_executable', return_value=Path('/bin/true')), \
                mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'v 1.0\n', b'')), \
                mock.patch.object(self.pf, '_shell_fixture', side_effect=fake):
            text = '\n'.join(self.pf.run())
        self.assertIn('classification.shell.semantic_equivalence=UNKNOWN', text)
        self.assertIn('fact.shell.bash.fixture_output=MALFORMED_OR_UNAVAILABLE', text)

    def test_provider_identity_match_mismatch_unknown_and_agy_discovery(self):
        self.assertEqual(self.pf._version_number('GitHub Copilot CLI 1.0.120.'), '1.0.120')
        self.assertIsNone(self.pf._version_number('no version here'))
        self.assertEqual(self.pf._classify_identity('1.0.120', '1.0.120'), 'MATCH')
        self.assertEqual(self.pf._classify_identity('1.0.120', '1.0.119'), 'MISMATCH')
        self.assertEqual(self.pf._classify_identity('1.0.120', None), 'UNKNOWN')
        self.assertEqual(self.pf._classify_identity(None, '1.0.119'), 'UNKNOWN')
        self.assertEqual(self.pf.parse_arguments(['--declared', 'agy=1.5.22']), ({'agy': '1.5.22'}, []))
        self.assertEqual(self.pf.parse_arguments(['--path', '.git']), ({}, ['.git']))
        for bad in (['--declared'], ['--declared', 'agy'], ['--declared', 'agy=x'], ['--declared', 'nope=1.0'],
                    ['--declared', 'agy=1.0', '--declared', 'agy=1.1'], ['--json'], ['--path'], ['--path', ''],
                    sum((['--path', str(n)] for n in range(5)), [])):
            self.assertIsNone(self.pf.parse_arguments(bad))
        with mock.patch.object(self.pf, '_validated_executable', return_value=None):
            text = '\n'.join(self.pf.run({'copilot': '1.0.119'}))
        self.assertIn('fact.provider.agy.executable=UNKNOWN', text)
        self.assertIn('fact.provider.copilot.session_declared_version=1.0.119', text)
        self.assertIn('classification.provider.copilot.identity=UNKNOWN', text)
        with mock.patch.object(self.pf, '_validated_executable', return_value=Path('/bin/true')), \
                mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'copilot 1.0.120\n', b'')), \
                mock.patch.object(self.pf, '_shell_fixture', return_value=('OK', '')):
            text = '\n'.join(self.pf.run({'copilot': '1.0.119'}))
        self.assertIn('classification.provider.copilot.identity=MISMATCH', text)
        self.assertIn('classification.provider.agy.identity=UNKNOWN', text)

    def test_temporary_fixture_failure_is_controlled(self):
        with mock.patch.object(self.pf, '_validated_executable', return_value=Path('/bin/true')), \
                mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'v 1.0\n', b'')), \
                mock.patch.object(self.pf.tempfile, 'TemporaryDirectory', side_effect=OSError('denied')):
            text = '\n'.join(self.pf.run())
        self.assertIn('fact.fixture=UNAVAILABLE', text)
        self.assertIn('classification.shell.semantic_equivalence=UNKNOWN', text)
        self.assertIn('classification.prerequisite.implementation=UNKNOWN', text)

    def test_prerequisites_are_stage_specific(self):
        ready = self.pf._prerequisites(True, True, True)
        self.assertEqual(ready, {'implementation': 'READY', 'acceptance': 'UNKNOWN', 'delivery': 'UNKNOWN'})
        self.assertEqual(self.pf._prerequisites(False, True, True)['implementation'], 'BLOCKED')
        self.assertEqual(self.pf._prerequisites(True, False, True)['implementation'], 'BLOCKED')
        self.assertEqual(self.pf._prerequisites(True, True, False)['implementation'], 'UNKNOWN')
        self.assertEqual(self.pf._prerequisites(True, True, True)['delivery'], 'UNKNOWN')

    def test_cli_preflight_arguments_secrets_and_default_doctor(self):
        code, out, _ = run_cli('doctor', 'preflight', '--declared', 'copilot=1.0.119',
                               env=cli_env(GH_TOKEN='kuwaken-secret-token-value'))
        text = out.decode()
        self.assertEqual(code, 0)
        self.assertNotIn('kuwaken-secret-token-value', text)
        self.assertIn('fact.provider.copilot.session_declared_version=1.0.119', text)
        self.assertEqual(run_cli('doctor', 'preflight', '--declared', 'bogus=1.0')[0], 2)
        self.assertEqual(run_cli('doctor', 'preflight', 'extra')[0], 2)
        default = run_cli('doctor')[1].decode()
        self.assertIn('RESULT: READY', default)
        self.assertNotIn('fact.', default)

    @staticmethod
    def process_alive(pid):
        try:
            with open('/proc/%d/stat' % pid) as handle:
                return handle.read().rsplit(')', 1)[1].split()[0] != 'Z'
        except FileNotFoundError:
            return False
        except OSError:
            pass
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def test_descendant_holding_pipes_is_bounded_and_cleaned_up(self):
        sleeper = 'import time; time.sleep(60)'
        code = ('import subprocess, sys; p = subprocess.Popen([sys.executable, "-c", %r]); '
                'print(p.pid, flush=True)' % sleeper)
        bystander = subprocess.Popen([sys.executable, '-c', sleeper])
        try:
            started = time.monotonic()
            status, out, _ = self.python_run(code, timeout=1)
            self.assertEqual(status, 'TIMEOUT')
            self.assertLess(time.monotonic() - started, 5)
            descendant = int(out.split()[0])
            deadline = time.monotonic() + 3
            while self.process_alive(descendant) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(self.process_alive(descendant))
            self.assertIsNone(bystander.poll())
        finally:
            bystander.kill()
            bystander.wait()

    def test_provider_probe_hides_environment_and_arbitrary_output(self):
        secret = 'SYNTHETIC-NOT-A-REAL-CREDENTIAL-12345'
        script = ('#!/bin/sh\nif [ -n "$SYNTHETIC_TOKEN" ]; then echo "codex 1.1.1 $SYNTHETIC_TOKEN"; '
                  'else echo "codex 2.2.2 token=sk-synthetic-0000 $HOME"; fi\necho "$SYNTHETIC_TOKEN" >&2\n')
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / 'codex'
            fake.write_text(script)
            fake.chmod(0o755)
            with mock.patch.dict(os.environ, {'SYNTHETIC_TOKEN': secret}), \
                    mock.patch.object(self.pf, '_validated_executable', return_value=fake):
                lines = self.pf._provider_lines({}, directory)
        text = '\n'.join(lines)
        self.assertIn('fact.provider.codex.version=2.2.2', text)
        for forbidden in (secret, 'sk-synthetic', 'token='):
            self.assertNotIn(forbidden, text)

    def test_missing_fish_does_not_make_implementation_unready(self):
        def only_bash(name):
            return None if name == 'fish' else Path('/bin/true')

        with mock.patch.object(self.pf, '_validated_executable', side_effect=only_bash), \
                mock.patch.object(self.pf, '_bounded_run', return_value=('OK', b'v 1.0\n', b'')):
            text = '\n'.join(self.pf.run())
        self.assertIn('fact.shell.fish=UNKNOWN', text)
        self.assertIn('classification.shell.semantic_equivalence=UNKNOWN', text)
        self.assertIn('classification.prerequisite.implementation=READY', text)

    def test_capability_states_and_negative_control_rules(self):
        self.assertEqual(self.pf.STATES, ('OBSERVED', 'POLICY_ONLY', 'TECHNICALLY_ENFORCED', 'UNKNOWN',
                                          'NOT_SUPPORTED'))
        with self.assertRaises(ValueError):
            self.pf._state('ENFORCED')
        classify = self.pf._classify_restriction
        self.assertEqual(classify('ALLOWED', False, False), 'POLICY_ONLY')
        self.assertEqual(classify('DENIED:EACCES', True, True), 'TECHNICALLY_ENFORCED')
        self.assertEqual(classify('DENIED:EACCES', False, True), 'UNKNOWN')
        self.assertEqual(classify('ALLOWED', False, True), 'UNKNOWN')
        self.assertEqual(classify('ERROR:ENOENT', True, True), 'UNKNOWN')
        self.assertTrue(self.pf._control_established('ALLOWED', 'DENIED:EACCES'))
        self.assertFalse(self.pf._control_established('DENIED:EACCES', 'DENIED:EACCES'))
        self.assertFalse(self.pf._control_established('ALLOWED', 'ALLOWED'))

    def test_fixture_git_probes_name_the_boundary_and_stay_inside_the_fixture(self):
        git = self.pf._validated_executable('git')
        with tempfile.TemporaryDirectory() as root:
            probes = self.pf._filesystem_probes(root, git)
            lines = self.pf._filesystem_lines(probes)
            self.assertNotIn('.kuwaken-probe', os.listdir(os.path.join(root, 'locked', '.git')))
            self.assertNotIn('.kuwaken-probe', os.listdir(os.path.join(root, 'open')))
            self.assertEqual(self.pf._create_probe(root, str(ROOT / '.git')), 'ERROR:OUTSIDE_FIXTURE')
            self.assertEqual(self.pf._create_probe(root, root), 'ERROR:OUTSIDE_FIXTURE')
        text = '\n'.join(lines)
        self.assertEqual(probes['open']['git'], 'ALLOWED')
        self.assertIn('fixture_git_write_restriction.open=POLICY_ONLY', text)
        self.assertEqual(probes['locked']['git_mode'], '0500')
        self.assertEqual(probes['locked']['worktree'], 'ALLOWED')
        if os.geteuid() == 0:
            self.assertIn('fixture.negative_control=NOT_ESTABLISHED', text)
            self.assertIn('fixture_git_write_restriction.locked=UNKNOWN', text)
            self.assertIn('failing_boundary=NONE_OBSERVED', text)
        else:
            self.assertIn('fact.fixture.locked.git.operation.create_file=DENIED:EACCES', text)
            self.assertIn('fixture.negative_control=ESTABLISHED', text)
            self.assertIn('fixture_git_write_restriction.locked=TECHNICALLY_ENFORCED', text)
            self.assertIn('failing_boundary=resource=git_metadata operation=create_file '
                          'boundary=permission-denied errno=EACCES', text)

    def test_every_enforcement_label_is_valid_and_fixture_bounded(self):
        text = '\n'.join(self.pf.run(paths=[str(ROOT / '.git'), '/nonexistent/kuwaken', 'a\x1b[31mb']))
        for line in text.splitlines():
            if line.startswith(('classification.capability.', 'classification.path.')):
                self.assertIn(line.split('=', 1)[1], self.pf.STATES)
        if 'TECHNICALLY_ENFORCED' in text:
            self.assertIn('fact.fixture.negative_control=ESTABLISHED', text)
            self.assertNotIn('classification.path.1.write_restriction=TECHNICALLY_ENFORCED', text)
        self.assertIn('classification.enforcement=UNKNOWN', text)
        self.assertIn('production enforcement is not established', text)
        self.assertNotRegex(text, r'[^\x20-\x7e\n]')
        self.assertIn('fact.path.2.exists=NO_OR_UNKNOWN', text)

    def test_operator_paths_are_checked_without_mutation_or_enforcement_claims(self):
        with tempfile.TemporaryDirectory() as root:
            locked = Path(root) / 'locked'
            locked.mkdir()
            writable = '\n'.join(self.pf._path_lines(1, root))
            locked.chmod(0o500)
            try:
                restricted = '\n'.join(self.pf._path_lines(2, str(locked)))
            finally:
                locked.chmod(0o700)
            self.assertEqual(os.listdir(str(locked)), [])
        self.assertIn('classification.path.1.write_restriction=POLICY_ONLY', writable)
        self.assertNotIn('TECHNICALLY_ENFORCED', restricted)
        if os.geteuid() != 0:
            self.assertIn('fact.path.2.access.write=NO', restricted)
            self.assertIn('classification.path.2.write_restriction=UNKNOWN', restricted)

    def test_preflight_output_is_identical_under_available_shells(self):
        shells = [path for path in (shutil.which('bash'), shutil.which('fish')) if path]
        self.assertTrue(shells, 'at least one of bash or fish must be present')
        command = '%s -B -m kuwaken doctor preflight --declared agy=1.5.22' % sys.executable
        # An empty home: the user's shell configuration must not put installed providers back on PATH.
        with tempfile.TemporaryDirectory() as home:
            env = dict(cli_env(), HOME=home, XDG_CONFIG_HOME=home, XDG_DATA_HOME=home)
            outputs = [subprocess.run([shell, '-c', command], env=env, capture_output=True).stdout
                       for shell in shells]
        for output in outputs:
            self.assertEqual(output, outputs[0])
            self.assertIn(b'classification.shell.semantic_equivalence=', output)


class DeliveryCliRouting(unittest.TestCase):
    def test_delivery_help_is_read_only_and_bypasses_delivery(self):
        from kuwaken import cli

        with tempfile.TemporaryDirectory() as cwd:
            before = tree_digest(cwd), tree_digest(ROOT)
            for flag in ('--help', '-h'):
                with self.subTest(flag=flag):
                    code, out, err = run_cli('delivery', flag, cwd=cwd)
                    self.assertEqual((code, err), (0, b''))
                    self.assertTrue(out.startswith(b'usage:'))
                    for term in (b'plan', b'verify', b'report', b'execute', b'recover',
                                 b'--repo', b'--input', b'--journal', b'--attempt', b'--native',
                                 b'--author-name', b'--author-email', b'--repository', b'--branch',
                                 b'--mission', b'--candidate', b'docs/DELIVERY_CONTRACT.md'):
                        self.assertIn(term, out)
                    with mock.patch.dict(sys.modules, {'kuwaken.delivery': None}), \
                         mock.patch('sys.stdout', new_callable=io.StringIO) as help_out, \
                         mock.patch('sys.stderr', new_callable=io.StringIO) as help_err, \
                         mock.patch.object(cli.subprocess, 'run', side_effect=AssertionError('subprocess')):
                        self.assertEqual(cli.main(['delivery', flag]), 0)
                    self.assertEqual((help_out.getvalue().encode(), help_err.getvalue()), (out, ''))
            self.assertEqual((tree_digest(cwd), tree_digest(ROOT)), before)

    def test_delivery_routes_without_verifier_or_git(self):
        from kuwaken import cli, delivery
        from unittest.mock import patch
        with patch.object(delivery, 'main', return_value=3) as handler, \
             patch.object(cli, '_passthrough', side_effect=AssertionError('verifier')), \
             patch.object(cli.subprocess, 'run', side_effect=AssertionError('subprocess')):
            self.assertEqual(cli.main(['delivery', 'report', '--repo', '/repo', '--input', '/plan']), 3)
            handler.assert_called_once_with(['report', '--repo', '/repo', '--input', '/plan'])


class SingleCliEntryPoint(unittest.TestCase):
    def test_only_kw_is_declared(self):
        text = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        scripts = text.split('[project.scripts]\n', 1)[1].split('\n[', 1)[0].split()
        self.assertEqual(scripts, ['kw', '=', '"kuwaken.cli:main"'])

    def test_help_names_only_kw(self):
        for args in (('--help',), ('delivery', '--help'), ('claude', '--help'), ('agy', '--help'), ('codex', '--help'),
                     ('copilot', '--help'), ('mission', '--help'), ('init', '--help'), ('measure', '--help'),
                     ('result-template', '--help'), ('adapter', '--help')):
            code, out, err = run_cli(*args)
            text = (out + err).decode()
            self.assertIn('kw ', text, args)
            self.assertNotRegex(text, r'(?<!-m )(?<![\w./-])(kuwaken|forgi|ai-sdlc) [a-z-]', args)


class LauncherResolution(unittest.TestCase):
    """The launcher is <prefix>/bin/kw of the running installation; argv[0] and PATH are never consulted."""
    BODY = 'import sys\nfrom kuwaken.cli import main\nsys.exit(main())\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.layout(self.base / 'venv')

    def layout(self, prefix):
        self.prefix = prefix
        self.package = prefix / 'lib/python3/site-packages/kuwaken/cli.py'
        self.package.parent.mkdir(parents=True)
        self.package.write_text('')
        (prefix / 'bin').mkdir()
        for name in ('python', 'python3'):
            (prefix / 'bin' / name).symlink_to(sys.executable)
        self.SCRIPT = '#!%s/bin/python\n%s' % (prefix, self.BODY)
        self.script = prefix / 'bin/kw'
        self.script.write_text(self.SCRIPT)
        self.script.chmod(0o755)
        info = self.package.parents[1] / 'kuwaken-2.0.0a1.dist-info'
        info.mkdir()
        (info / 'METADATA').write_text('Metadata-Version: 2.1\nName: kuwaken\nVersion: 2.0.0a1\n')
        self.info = info
        self.record()

    def record(self, algorithm='sha256'):
        """What an installer records for the script as it is now."""
        digest = base64.urlsafe_b64encode(hashlib.sha256(self.script.read_bytes()).digest()).decode().rstrip('=')
        name = os.path.relpath(self.script, self.info.parent)
        (self.info / 'RECORD').write_text('%s,%s=%s,%d\n' % (name, algorithm, digest, self.script.stat().st_size))

    def install(self, text):
        self.script.write_text(text)
        self.script.chmod(0o755)
        self.record()

    def refused_because(self, words):
        path, reason = self.resolve()
        self.assertIsNone(path)
        self.assertIn(words, reason)

    def resolve(self, **changes):
        from kuwaken import cli
        arguments = dict(prefix=str(self.prefix), base_prefix='/usr', executable=str(self.prefix / 'bin/python'),
                         package=str(self.package))
        arguments.update(changes)
        return cli._resolve_launcher(**arguments)

    def rejected(self, **changes):
        path, reason = self.resolve(**changes)
        self.assertIsNone(path)
        self.assertTrue(reason)

    def test_accepts_the_console_script_of_the_running_installation(self):
        self.assertEqual(self.resolve(), (str(self.script), None))

    def test_invocation_name_and_path_shadowing_change_nothing(self):
        shadow = self.base / 'shadow'
        shadow.mkdir()
        for name in ('kw', 'kuwaken'):
            (shadow / name).write_text(self.SCRIPT)
            (shadow / name).chmod(0o755)
        alias = self.base / 'k'
        alias.symlink_to(self.script)
        chain = self.base / 'k2'
        chain.symlink_to(alias)
        for invoked in (str(self.script), str(alias), str(chain), 'kw', '/x/customkuwaken/__main__.py', str(shadow / 'kw')):
            with mock.patch.object(sys, 'argv', [invoked]), mock.patch.dict(os.environ, {'PATH': str(shadow)}):
                self.assertEqual(self.resolve(), (str(self.script), None), invoked)

    def test_requires_the_script_to_run_this_installations_interpreter(self):
        other = self.base / 'other' / 'bin'
        other.mkdir(parents=True)
        (other / 'python').symlink_to(sys.executable)  # the same Python file, another installation
        inside = self.prefix / 'bin'
        for interpreter in ('#!%s/missing' % inside, '#!/missing/python', '#!%s/python' % other,
                            '#!/usr/bin/env python3', '#!python', '#!%s/python -s' % inside,
                            "#!/bin/sh\n'''exec' %s/python \"$0\" \"$@\"\n' '''" % other,
                            "#!/bin/sh\n'''exec' %s/python\n' '''" % inside):
            with self.subTest(interpreter):
                self.install('%s\n%s' % (interpreter, self.BODY))
                self.rejected()

    def test_accepts_the_interpreter_forms_installers_write(self):
        linked = self.base / 'linked'
        linked.symlink_to(self.prefix)
        spaced = self.base / 'with space'
        for interpreter in ('#!%s/bin/python3' % self.prefix, '#!%s/bin/python' % linked,
                            "#!/bin/sh\n'''exec' '%s/bin/python' \"$0\" \"$@\"\n' '''" % self.prefix):
            with self.subTest(interpreter):
                self.install('%s\n%s' % (interpreter, self.BODY))
                self.assertEqual(self.resolve(), (str(self.script), None))
        self.layout(spaced)
        self.install('#!/bin/sh\n\'\'\'exec\' "%s/bin/python" "$0" "$@"\n\' \'\'\'\n%s' % (spaced, self.BODY))
        self.assertEqual(self.resolve(), (str(self.script), None))

    def test_the_script_must_be_the_one_the_installer_recorded(self):
        self.assertEqual(self.resolve(), (str(self.script), None))
        self.script.write_text(self.SCRIPT + 'print("changed")\n')  # same header, another body
        self.refused_because('differs from the script the installer recorded')
        self.install(self.SCRIPT)
        (self.info / 'RECORD').write_text(os.path.relpath(self.script, self.info.parent) + ',,\n')
        self.refused_because('unsupported layout')
        self.record('md5')
        self.refused_because('unsupported layout')
        shutil.rmtree(self.info)
        self.refused_because('unsupported layout')

    def test_only_headers_that_mean_the_interpreter_literally_are_accepted(self):
        cases = {'a b': ('"', True), 'd$KW x': ('"', False), 'd$KW y': ("'", True), "it's x": ('"', True),
                 'tick`x y': ('"', False), 'b\\s x': ('"', False), 'b\\s y': ("'", False), 'q\'\'\'q x': ('"', False),
                 '(p)q': ('', False), '(p)r x': ('"', True), 'plain': ('', True)}
        for name, (quote, accepted) in cases.items():
            with self.subTest(name=name, quote=quote):
                self.layout(self.base / name)
                word = str(self.prefix / 'bin/python')
                if quote == "'":
                    word = word.replace("'", "'\"'\"'")
                self.install("#!/bin/sh\n'''exec' %s%s%s \"$0\" \"$@\"\n' '''\n%s" % (quote, word, quote, self.BODY))
                if accepted:
                    self.assertEqual(self.resolve(), (str(self.script), None))
                else:
                    self.refused_because('unsupported launcher form')
        self.layout(self.base / 'sp ace')
        self.install('#!%s/bin/python\n%s' % (self.prefix, self.BODY))  # the kernel would split at the space
        self.refused_because('unsupported launcher form')
        self.layout(self.base / ('l' * 120))
        self.install('#!%s/bin/python\n%s' % (self.prefix, self.BODY))  # longer than the portable `#!` limit
        self.refused_because('unsupported launcher form')

    def test_rejects_unsupported_layouts(self):
        self.rejected(base_prefix=str(self.prefix))
        self.rejected(executable='venv/bin/python')
        self.rejected(executable='')
        self.rejected(package=str(ROOT / 'kuwaken' / 'cli.py'))

    def test_rejects_missing_linked_or_cyclic_launcher(self):
        self.script.unlink()
        self.rejected()
        for target in (self.base / 'absent', self.script):
            self.script.symlink_to(target)
            self.rejected()
            self.script.unlink()
        real = self.base / 'real-kw'
        real.write_text(self.SCRIPT)
        real.chmod(0o755)
        self.script.symlink_to(real)
        self.rejected()

    def test_rejects_unsafe_or_unexpected_launcher(self):
        for mode in (0o775, 0o757, 0o644):
            self.script.chmod(mode)
            self.rejected()
        self.script.chmod(0o755)
        for body in ('#!/bin/sh\necho other\n', 'from kuwaken.cli import main\n', '\x7fELF\x00'):
            self.script.write_text(body)
            self.rejected()
        self.script.write_text(self.SCRIPT)
        with mock.patch.object(os, 'geteuid', return_value=os.geteuid() + 1):
            if self.script.stat().st_uid != 0:
                self.rejected()

    def test_rejects_prefixes_that_cannot_be_printed_or_put_on_path(self):
        for name in ('tab\there', 'a' + os.pathsep + 'b', 'esc\x1b'):
            self.layout(self.base / name)
            self.rejected()

    def test_rejects_a_launcher_this_user_cannot_execute(self):
        with mock.patch.object(os, 'access', return_value=False):
            self.rejected()

    def test_execute_permission_is_the_effective_one_for_this_user(self):  # R2-03
        self.script.chmod(0o655)  # our own file: the owner class has no execute bit, so we cannot run it
        if os.geteuid() != 0:
            self.assertFalse(os.access(self.script, os.X_OK))
            self.rejected()
        real = os.lstat(self.script)
        root_owned = os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, 0, 0, real.st_size,
                                     0, 0, 0))
        original = os.lstat
        fake = lambda path, *a, **k: root_owned if str(path) == str(self.script) else original(path, *a, **k)
        with mock.patch.object(os, 'lstat', side_effect=fake):
            for allowed, expected in ((True, (str(self.script), None)), (False, None)):
                with mock.patch.object(os, 'access', return_value=allowed):
                    if expected:
                        self.assertEqual(self.resolve(), expected)
                    else:
                        self.rejected()

    def test_rejects_unassigned_characters_in_the_path(self):
        self.layout(self.base / 'u\u0378')
        self.rejected()

    def test_source_checkout_identifies_nothing(self):
        from kuwaken import cli
        self.assertIsNone(cli._resolve_kuwaken_bin())


class CliSourceGuards(unittest.TestCase):
    FILES = ('__init__.py', '__main__.py', 'cli.py', 'initializer.py')
    STDLIB = {'hashlib', 'json', 'os', 'stat', 'subprocess', 'sys', 'pathlib', 'shutil', 'unicodedata',
              '__future__', 'kuwaken', 'contextlib', 'importlib', 'base64', 're', 'shlex'}

    def trees(self, **kwargs):
        for name in self.FILES:
            path = ROOT / 'kuwaken' / name
            yield name, ast.parse(path.read_text(encoding='utf-8'), filename=str(path), **kwargs)

    def test_python_39_syntax(self):
        for _, tree in self.trees(feature_version=(3, 9)):
            self.assertIsNotNone(tree)

    def test_standard_library_only_and_no_network_modules(self):
        for name, tree in self.trees():
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name.split('.')[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [(node.module or '').split('.')[0]]
                for module in modules:
                    self.assertIn(module, self.STDLIB, f'{name} imports {module}')
        text = (ROOT / 'kuwaken' / 'cli.py').read_text(encoding='utf-8')
        for banned in ('socket', 'urllib', 'http', 'ssl'):
            self.assertNotRegex(text, rf'^\s*(import|from)\s+{banned}\b', banned)

    def test_verifier_is_invoked_with_current_interpreter_and_bytecode_off(self):
        text = (ROOT / 'kuwaken' / 'cli.py').read_text(encoding='utf-8')
        self.assertIn("[sys.executable, '-B', str(VERIFIER), command, *rest]", text)

    def test_verifier_logic_is_not_duplicated(self):
        text = (ROOT / 'kuwaken' / 'cli.py').read_text(encoding='utf-8')
        for marker in ('ai-sdlc-lite-result/1', 'out_of_scope_modification', 'allowed_paths'):
            self.assertNotIn(marker, text)

    def test_agy_help_and_auto_probe_strip_credentials(self):
        from kuwaken import cli
        code, out, err = run_cli('agy', '--help')
        self.assertEqual(code, 0, err.decode())
        self.assertIn('[--auto]', out.decode())
        self.assertNotIn('--scoped-tools', out.decode())
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / 'agy'
            seen_env = Path(tmp) / 'env.json'
            probe.write_text(
                '#!%s -B\nimport json, os, pathlib, sys\n'
                'pathlib.Path(%r).write_text(json.dumps({k: os.environ.get(k) for k in '
                '("GEMINI_API_KEY", "GOOGLE_API_KEY", "GH_TOKEN", "GITHUB_TOKEN")}))\n'
                'target = sys.stderr if os.environ.get("PROBE_STDERR") else sys.stdout\n'
                'target.write(os.environ["PROBE_HELP"])\n'
                'sys.exit(int(os.environ.get("PROBE_RC", "0")))\n'
                % (sys.executable, str(seen_env)),
                encoding='utf-8')
            probe.chmod(0o755)
            good_help = (
                'Usage of agy:\n'
                '  --mode                          Set execution mode (accept-edits, auto, plan)\n'
                '  --model                         Model for the current CLI session\n'
            )
            for use_stderr in ('', '1'):
                with self.subTest(stderr=bool(use_stderr)), mock.patch.dict(
                        os.environ, {'GEMINI_API_KEY': 'S1', 'GOOGLE_API_KEY': 'S2', 'GH_TOKEN': 'S3',
                                     'GITHUB_TOKEN': 'S4', 'PROBE_HELP': good_help, 'PROBE_RC': '0',
                                     'PROBE_STDERR': use_stderr}):
                    self.assertTrue(cli._supports_auto(str(probe), 'agy'))
                    self.assertEqual(json.loads(seen_env.read_text()),
                                     {'GEMINI_API_KEY': None, 'GOOGLE_API_KEY': None, 'GH_TOKEN': None, 'GITHUB_TOKEN': None})
            # OE-R01: fail-closed negative cases for --model, --mode-* prefixes, unrelated auto prose, and ambiguity.
            negatives = {
                'no auto in choices': '  --mode   Set execution mode (accept-edits, plan)\n',
                'model only': '  --model  Select model (auto, fast)\n',
                'model before mode without auto': (
                    '  --model  Select model (auto, fast)\n'
                    '  --mode   Set execution mode (accept-edits, plan)\n'
                ),
                'mode-prefixed option': '  --mode-preset  Preset (auto, manual)\n  --mode-auto  Enable auto\n',
                'unrelated auto prose': (
                    '  --mode   Set execution mode (accept-edits, plan); auto-selects default\n'
                ),
                'auto substring in choice': '  --mode   Set execution mode (accept-edits, auto-approve, plan)\n',
                'prose parenthetical': '  --mode   Set execution mode (automatically chosen)\n',
                'duplicate mode options': (
                    '  --mode   Set execution mode (accept-edits, auto, plan)\n'
                    '  --mode   Legacy mode (accept-edits, plan)\n'
                ),
                'multiple choice lists': (
                    '  --mode   Set execution mode (accept-edits, plan) or (auto, manual)\n'
                ),
                'empty help': '',
            }
            for label, text in negatives.items():
                with self.subTest(label), mock.patch.dict(os.environ, {'PROBE_HELP': text, 'PROBE_RC': '0'}):
                    self.assertFalse(cli._supports_auto(str(probe), 'agy'), label)
            with mock.patch.dict(os.environ, {'PROBE_HELP': good_help, 'PROBE_RC': '1'}):
                self.assertFalse(cli._supports_auto(str(probe), 'agy'))


if __name__ == '__main__':
    unittest.main()
