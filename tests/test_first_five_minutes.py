"""Tests for V1-S1 first-five-minutes packaging, quickstart, and example flow."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from kuwaken import cli

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / 'examples' / 'first-five-minutes'


class FirstFiveMinutesTests(unittest.TestCase):
    def test_pyproject_metadata_is_zero_dependency_and_exposes_entrypoint(self):
        text = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('name = "kuwaken"', text)
        self.assertIn('requires-python = ">=3.9"', text)
        self.assertIn('dependencies = []', text)
        self.assertIn('forgi = "kuwaken.cli:main"', text)
        self.assertIn('ai-sdlc = "kuwaken.cli:main"', text)
        self.assertIn('kuwaken._framework', text)

    def test_quickstart_and_example_files_exist(self):
        self.assertTrue((ROOT / 'docs' / 'QUICKSTART.md').is_file())
        for rel in ('README.md', 'src/greeter.py', 'tests/test_greeter.py', 'result.pass.json', 'result.blocked.json'):
            self.assertTrue((EXAMPLE / rel).is_file(), f'missing {rel}')

    def test_cli_entrypoint_callable_directly(self):
        self.assertEqual(cli.main(['--help']), 0)

    def test_first_five_minutes_pass_and_blocked_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / 'repo'
            evidence = tmp_path / 'evidence'
            evidence.mkdir()
            shutil.copytree(EXAMPLE, repo)

            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            env['HOME'] = str(tmp_path / 'home')
            Path(env['HOME']).mkdir()

            subprocess.run(['git', '-C', str(repo), 'init', '-q'], env=env, check=True)
            subprocess.run(['git', '-C', str(repo), 'config', 'user.name', 'Example User'], env=env, check=True)
            subprocess.run(['git', '-C', str(repo), 'config', 'user.email', 'example@example.invalid'], env=env, check=True)

            init_apply = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'init', '--repo', str(repo), '--apply'],
                                        cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(init_apply.returncode, 0, init_apply.stderr)
            self.assertIn('RESULT: INITIALIZED', init_apply.stdout)

            init_check = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'init', '--repo', str(repo), '--check'],
                                        cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(init_check.returncode, 0, init_check.stderr)
            self.assertIn('RESULT: CHECK_OK', init_check.stdout)

            subprocess.run(['git', '-C', str(repo), 'add', '.'], env=env, check=True)
            subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-m', 'Initial baseline'], env=env, check=True)
            base_sha = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                                      env=env, capture_output=True, text=True, check=True).stdout.strip()

            doctor = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'doctor'],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(doctor.returncode, 0, doctor.stderr)

            status = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'status', '--repo', str(repo)],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertIn(base_sha, status.stdout)

            record = evidence / 'baseline.json'
            recorded = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'baseline', '--repo', str(repo),
                                       '--out', str(record)], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(recorded.returncode, 0, recorded.stdout + recorded.stderr)

            greeter = repo / 'src' / 'greeter.py'
            greeter.write_text(greeter.read_text(encoding='utf-8').replace('name.strip()', '(name or "").strip()'),
                               encoding='utf-8')
            test_run = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'],
                                      cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(test_run.returncode, 0, test_run.stderr)
            (evidence / 'out.txt').write_text(test_run.stdout + test_run.stderr, encoding='utf-8')

            pass_data = json.loads((repo / 'result.pass.json').read_text(encoding='utf-8'))
            pass_data['baseline_sha'] = base_sha
            pass_file = evidence / 'result.pass.json'
            pass_file.write_text(json.dumps(pass_data, indent=2), encoding='utf-8')

            pass_verify = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'verify', '--repo', str(repo),
                                          '--result', str(pass_file), '--baseline-record', str(record)],
                                         cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(pass_verify.returncode, 0, pass_verify.stdout + pass_verify.stderr)
            pass_report = json.loads(pass_verify.stdout)
            self.assertEqual(pass_report['status'], 'PASS')

            blocked_data = json.loads((repo / 'result.blocked.json').read_text(encoding='utf-8'))
            blocked_data['baseline_sha'] = base_sha
            blocked_file = evidence / 'result.blocked.json'
            blocked_file.write_text(json.dumps(blocked_data, indent=2), encoding='utf-8')

            blocked_verify = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'verify', '--repo', str(repo),
                                             '--result', str(blocked_file), '--baseline-record', str(record)],
                                            cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(blocked_verify.returncode, 2, blocked_verify.stdout + blocked_verify.stderr)
            blocked_report = json.loads(blocked_verify.stdout)
            self.assertEqual(blocked_report['status'], 'BLOCKED')
            codes = {item['code'] for item in blocked_report['failure_reasons']}
            self.assertIn('out_of_scope_modification', codes)
            self.assertIn('declared_mismatch', codes)

    def test_installed_package_layout_works_without_source_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            site_pkg = tmp_path / 'site-packages'
            shutil.copytree(ROOT / 'kuwaken', site_pkg / 'kuwaken')
            framework_dst = site_pkg / 'kuwaken' / '_framework'
            manifest = json.loads((ROOT / 'distribution-manifest.json').read_text())
            for name in manifest['wheel_framework']:
                target = framework_dst / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, target)

            repo = tmp_path / 'ext_repo'
            repo.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            env['PYTHONPATH'] = str(site_pkg)
            subprocess.run(['git', '-C', str(repo), 'init', '-q'], env=env, check=True)

            doctor = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'doctor'],
                                    cwd=tmp_path, env=env, capture_output=True, text=True)
            self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)

            init_preview = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'init', '--repo', str(repo)],
                                          cwd=tmp_path, env=env, capture_output=True, text=True)
            self.assertEqual(init_preview.returncode, 0, init_preview.stdout + init_preview.stderr)
            self.assertIn('RESULT: PREVIEW', init_preview.stdout)
