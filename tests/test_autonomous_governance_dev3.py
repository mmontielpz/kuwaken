"""Focused tests for AI-SDLC Lite 2.0.0.dev3 autonomous governance evolution and dev1/dev2 compatibility."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args, cwd=ROOT):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['PYTHONPATH'] = str(ROOT)
    return subprocess.run(
        [sys.executable, '-B', '-m', 'kuwaken', *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )


class Dev3VersionAndMetadataTests(unittest.TestCase):
    def test_version_is_2_0_0_dev3_everywhere(self):
        import kuwaken

        self.assertEqual(kuwaken.__version__, '2.0.0a1')
        pyproject = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('version = "2.0.0a1"', pyproject)
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertIn('`2.0.0a1`', readme)
        changelog = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
        self.assertIn('`2.0.0.dev3`', changelog)
        self.assertIn('Current development identity is `2.0.0.dev3`', changelog)

        res = run_cli('--version')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith('kuwaken 2.0.0a1 '), res.stdout)


class Dev3MethodologyAndSkillTests(unittest.TestCase):
    def test_risk_based_tiers_and_policy_acceptance_in_contracts(self):
        for rel in ('AGENTS.md', 'WORKFLOW.md', '.agents/skills/kuwaken/SKILL.md', 'TASK.md', 'templates/RESULT.md'):
            text = (ROOT / rel).read_text(encoding='utf-8')
            with self.subTest(file=rel):
                for tier in ('supervised', 'delegated', 'standing'):
                    self.assertIn(tier, text)
                self.assertIn('self-review is not independent review', text.lower())

    def test_autonomous_e2e_lifecycle_and_eight_point_mse_in_workflow(self):
        workflow = (ROOT / 'WORKFLOW.md').read_text(encoding='utf-8')
        self.assertIn(
            'Intent -> Plan -> Implement -> Test -> Analyze -> Correct -> Verify -> Commit -> Push -> PR -> CI -> Guarded Merge -> Closure',
            workflow,
        )
        self.assertIn('## Risk-based authorization tiers', workflow)
        self.assertIn('### Policy-based acceptance (eligible missions only)', workflow)
        self.assertIn('branch protection', workflow.lower())
        self.assertIn('exact candidate sha', workflow.lower())

        mse_section = workflow.split('## Minimum Sufficient Engineering\n', 1)[1].split('\n## ', 1)[0]
        numbered = re.findall(r'^([1-8])\.\s+\*\*', mse_section, re.M)
        self.assertEqual(numbered, ['1', '2', '3', '4', '5', '6', '7', '8'])
        self.assertIn('docs/MEASUREMENT_CONTRACT.md', mse_section)

    def test_qualification_strategy_and_proposed_karusu_program(self):
        qual = (ROOT / 'QUALIFICATION.md').read_text(encoding='utf-8')
        roadmap = (ROOT / 'ROADMAP.md').read_text(encoding='utf-8')
        domains = (
            'local intelligence',
            'ui/ux',
            'jack',
            'tako',
            'existing applied ai products',
            'websites',
            'self-hosted engineering',
        )
        for name, text in (('QUALIFICATION.md', qual), ('ROADMAP.md', roadmap)):
            low = text.lower()
            with self.subTest(file=name):
                self.assertIn('karusu', low)
                self.assertIn('proposed', low)
                for domain in domains:
                    self.assertIn(domain, low)

    def test_result_contract_clarifies_acceptance_without_schema_break(self):
        rc = (ROOT / 'RESULT_CONTRACT.md').read_text(encoding='utf-8')
        self.assertIn('ai-sdlc-lite-result/1', rc)
        self.assertIn('ai-sdlc-lite-baseline/1', rc)
        self.assertIn('ai-sdlc-lite-verification/1', rc)
        self.assertIn('2.0.0.dev3', rc)
        self.assertIn('self-review', rc.lower())

    def test_policy_acceptance_cannot_authorize_governance_changes(self):
        expectations = {
            'AGENTS.md': 'change to governance or acceptance policy can never authorize its own acceptance',
            'WORKFLOW.md': 'ineligible for policy-based self-acceptance and always require human gate 2',
            '.agents/skills/kuwaken/SKILL.md': 'governance or policy changes cannot self-accept',
            'TASK.md': 'never for governance/security/release changes',
            'templates/RESULT.md': 'governance/policy changes cannot self-accept',
        }
        for rel, needle in expectations.items():
            text = (ROOT / rel).read_text(encoding='utf-8').lower()
            with self.subTest(file=rel):
                self.assertIn(needle, text)

    def test_next_mission_recorded_as_queued_only(self):
        roadmap = (ROOT / 'ROADMAP.md').read_text(encoding='utf-8')
        self.assertIn('AI-SDLC-LITE-REPOSITORY-CONSOLIDATION-001', roadmap)
        for topic in ('repository audit', 'legacy branch retirement', 'README.md', 'documentation',
                      'website', 'release readiness', 'autonomous qualification'):
            self.assertIn(topic, roadmap)

    def test_mascot_assets_and_brand_theme_svg_regression(self):
        mascot_dir = ROOT / 'website' / 'public' / 'brand' / 'mascot'
        for name in ('mascot-idle.svg', 'mascot-working.svg', 'mascot-verifying.svg',
                     'mascot-success.svg', 'mascot-attention.svg', 'mascot-favicon.svg'):
            svg = (mascot_dir / name).read_text(encoding='utf-8')
            with self.subTest(svg=name):
                self.assertIn('shape-rendering="crispEdges"', svg)
                self.assertNotRegex(svg, r'<text|<image|<script|href=|url\(|currentColor')
        for size in (16, 32, 180):
            raw = (ROOT / 'website' / 'public' / 'brand' / f'favicon-{size}.png').read_bytes()
            self.assertEqual(raw[1:4], b'PNG')
            w, h = int.from_bytes(raw[16:20], 'big'), int.from_bytes(raw[20:24], 'big')
            self.assertEqual((w, h), (size, size))
        brand_mjs = (ROOT / 'website' / 'src' / 'lib' / 'brand.mjs').read_text(encoding='utf-8')
        self.assertIn('export const themeSvg', brand_mjs)
        self.assertIn('return variable ? `style="${attribute}:var(${variable})"` : match;', brand_mjs)


class Dev1Dev2BackwardCompatibilityTests(unittest.TestCase):
    def test_governance_change_without_sensitive_approval_remains_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / 'repo'
            meta = base / 'meta'
            repo.mkdir()
            meta.mkdir()

            def git(*args):
                return subprocess.run(
                    ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()

            git('init', '-q')
            (repo / 'AGENTS.md').write_text('# Contract\n', encoding='utf-8')
            git('add', '-A')
            git('commit', '-q', '-m', 'init')
            base_sha = git('rev-parse', 'HEAD')

            baseline = meta / 'baseline.json'
            self.assertEqual(run_cli('baseline', '--repo', str(repo), '--out', str(baseline)).returncode, 0)

            (repo / 'AGENTS.md').write_text('# Contract\nSelf-accept enabled\n', encoding='utf-8')
            (meta / 'check.txt').write_text('ok\n', encoding='utf-8')
            result = meta / 'result.json'
            result.write_text(
                json.dumps(
                    {
                        'schema': 'ai-sdlc-lite-result/1',
                        'task_id': 'GOV-SELF-ACCEPT-BLOCKED',
                        'baseline_sha': base_sha,
                        'baseline_dirty_paths': [],
                        'allowed_paths': ['AGENTS.md'],
                        'modified_paths': ['AGENTS.md'],
                        'verification': [{'command': 'true', 'exit_code': 0, 'evidence': 'check.txt'}],
                        'claimed_status': 'PASS',
                        'execution_state': 'complete',
                    }
                ),
                encoding='utf-8',
            )

            verify = run_cli('verify', '--repo', str(repo), '--result', str(result), '--baseline-record', str(baseline))
            self.assertEqual(verify.returncode, 2, verify.stdout + verify.stderr)
            report = json.loads(verify.stdout)
            self.assertEqual(report['status'], 'BLOCKED')
            codes = {r['code'] for r in report['failure_reasons']}
            self.assertIn('governance_path_modified_unapproved', codes)

    def test_dev1_dev2_result_contract_verifies_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / 'repo'
            meta = base / 'meta'
            repo.mkdir()
            meta.mkdir()

            def git(*args):
                return subprocess.run(
                    ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()

            git('init', '-q')
            (repo / 'app.py').write_text('x = 1\n', encoding='utf-8')
            git('add', '-A')
            git('commit', '-q', '-m', 'init')
            base_sha = git('rev-parse', 'HEAD')

            baseline = meta / 'baseline.json'
            self.assertEqual(run_cli('baseline', '--repo', str(repo), '--out', str(baseline)).returncode, 0)

            (repo / 'app.py').write_text('x = 2\n', encoding='utf-8')
            (meta / 'check.txt').write_text('ok\n', encoding='utf-8')
            result = meta / 'result.json'
            result.write_text(
                json.dumps(
                    {
                        'schema': 'ai-sdlc-lite-result/1',
                        'task_id': 'COMPAT-DEV1-DEV2',
                        'baseline_sha': base_sha,
                        'baseline_dirty_paths': [],
                        'allowed_paths': ['app.py'],
                        'modified_paths': ['app.py'],
                        'verification': [{'command': 'true', 'exit_code': 0, 'evidence': 'check.txt'}],
                        'claimed_status': 'PASS',
                        'execution_state': 'complete',
                    }
                ),
                encoding='utf-8',
            )

            verify = run_cli('verify', '--repo', str(repo), '--result', str(result), '--baseline-record', str(baseline))
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
            report = json.loads(verify.stdout)
            self.assertEqual(report['schema'], 'ai-sdlc-lite-verification/1')
            self.assertEqual(report['registry_version'], 1)
            self.assertEqual(report['status'], 'PASS')


if __name__ == '__main__':
    unittest.main()
