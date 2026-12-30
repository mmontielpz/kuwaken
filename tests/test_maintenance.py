"""The restrictions for GHSA-5hj5-xmjj-r779 and GHSA-4p2r-qg5r-v8h6. No real provider or network is reachable here."""
import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kuwaken import cli, delivery, delivery_native, safety, worker


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue() + err.getvalue()


class Refusals(unittest.TestCase):
    def test_every_command_route_refuses(self):
        for argv, reason in (
                (['worker', 'exec', '--anything'], safety.HEADLESS),
                (['mission', 'resume', '--guided'], safety.HEADLESS),
                (['mission', 'resume'], safety.DELIVERY),
                (['mission', 'accept'], safety.DELIVERY),
                (['mission', 'reconcile'], safety.DELIVERY),
                (['doctor', 'preflight', '--delivery', 'o/r', '--evidence', '/nonexistent'], safety.DELIVERY)):
            with self.subTest(argv=argv), mock.patch.object(subprocess, 'Popen') as started:
                code, text = call(argv)
                self.assertEqual(code, 2, text)
                self.assertIn(reason, text)
                started.assert_not_called()

    def test_codex_implement_refuses_before_any_codex_process(self):
        profile = {'mode': 'implement'}
        with mock.patch.object(cli, '_require_launcher_now'), mock.patch.object(cli, '_session_env', return_value={}), \
                mock.patch.dict(os.environ, {'KUWAKEN_SESSION': ''}), \
                mock.patch.object(subprocess, 'Popen') as popen, mock.patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(delivery.Rejected, safety.CODEX_IMPLEMENT):
                cli._native_invocation('codex', '/nonexistent/codex', ROOT, profile, '/nonexistent/kw')
            popen.assert_not_called()
            run.assert_not_called()

    def test_module_entry_point_refuses_worker(self):
        done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'worker', 'exec'], cwd=ROOT,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn(safety.HEADLESS, done.stderr)

    def test_the_worker_module_refuses_when_called_directly(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(worker.main(['exec']), 2)
        self.assertIn(safety.HEADLESS, err.getvalue())

    def test_no_github_cli_call_or_git_network_operation_starts(self):
        remote = object.__new__(delivery_native.NativeRemote)
        remote.gh, remote.git, remote.env = '/usr/bin/gh', '/usr/bin/git', {}
        with mock.patch.object(subprocess, 'run') as started:
            for operation in (lambda: remote.run(remote.gh, ['auth', 'status']),
                              lambda: remote.gh_json('repo', 'view'),
                              lambda: remote.git_transport('ls-remote', '--', 'x', 'y')):
                with self.assertRaisesRegex(delivery.Rejected, safety.DELIVERY):
                    operation()
            started.assert_not_called()


class CheckoutPath(unittest.TestCase):
    def test_relative_and_in_checkout_entries_are_dropped(self):
        with tempfile.TemporaryDirectory() as root:
            repo, outside = pathlib.Path(root, 'repo'), pathlib.Path(root, 'outside')
            for folder in (repo / '.git', repo / 'bin', repo / 'sub', outside):
                folder.mkdir(parents=True)
            (outside / 'link').symlink_to(repo / 'bin')
            entries = ['', '.', 'bin', str(repo / 'bin'), str(outside / 'link'), str(outside), '/usr/bin']
            for argv in (['doctor', '--repo', str(repo / 'sub')], ['doctor', '--repo=' + str(repo)]):
                with self.subTest(argv=argv), mock.patch.dict(os.environ, {'PATH': os.pathsep.join(entries)}):
                    self.assertEqual(safety.restrict_path(argv), 5)
                    self.assertEqual(os.environ['PATH'], os.pathsep.join((str(outside), '/usr/bin')))

    def test_path_is_never_left_empty_or_unset(self):
        for value in ('.', None):
            with self.subTest(value=value), mock.patch.dict(os.environ, {}):
                os.environ.pop('PATH', None)
                if value is not None:
                    os.environ['PATH'] = value
                safety.restrict_path([])
                self.assertEqual(os.environ['PATH'], os.pathsep.join(('/usr/bin', '/bin')))

    def test_a_planted_git_is_not_executed(self):
        with tempfile.TemporaryDirectory() as root:
            repo = pathlib.Path(root, 'repo')
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            marker = pathlib.Path(root, 'ran')
            planted = repo / 'git'
            planted.write_text('#!/bin/sh\necho ran >> %s\n' % marker)
            planted.chmod(0o755)
            env = dict(os.environ, PATH=os.pathsep.join(('.', str(repo), os.environ['PATH'])),
                       PYTHONPATH=str(ROOT))
            for command in (['doctor'], ['mission', 'status'], ['baseline', '--repo', str(repo)]):
                subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *command], cwd=repo, env=env,
                               capture_output=True, timeout=60)
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
