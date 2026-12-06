"""Offline validation for FORGI-ADAPTIVE-METHODOLOGY-EVOLUTION-001.

Validates:
- Adaptive engineering capabilities, four-axis trust & L0-L7 separation, refined MSE,
  closed-loop experience evolution, DECLARED/OBSERVED/DERIVED evidence provenance,
  fail-closed result-template defaults (ME-03), and Master Roadmap V3 synchronization.
- Eight representative offline scenarios (explicitly distinct from live provider qualification).
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AdaptiveMethodologyContractTests(unittest.TestCase):
    def test_workflow_defines_adaptable_capabilities_four_axis_trust_and_refined_mse(self):
        workflow = (ROOT / 'WORKFLOW.md').read_text(encoding='utf-8')
        self.assertIn('### Adaptive engineering capabilities', workflow)
        for cap in ('Understand', 'Design', 'Build', 'Verify', 'Deliver', 'Learn'):
            self.assertIn(cap, workflow)
        self.assertIn('not mandatory sequential stages', workflow)
        self.assertIn('Four-axis trust model', workflow)
        for axis in (
            'Methodological Authorization',
            'Runtime Enforcement',
            'Environment Capability',
            'Qualification Evidence',
        ):
            self.assertIn(axis, workflow)
        self.assertIn('L3-A', workflow)
        self.assertIn('Required outcomes first. Minimum sufficient total engineering cost.', workflow)
        self.assertNotIn('Optimize for Outcome first, Time second, Tokens third', workflow)
        self.assertIn('### Experience-driven evolution', workflow)
        self.assertIn('Build -> Observe -> Measure -> Learn -> Improve -> Validate', workflow)

    def test_result_contract_defines_provenance_classes_and_fail_closed_defaults(self):
        rc = (ROOT / 'RESULT_CONTRACT.md').read_text(encoding='utf-8')
        for label in ('`DECLARED`', '`OBSERVED`', '`DERIVED`'):
            self.assertIn(label, rc)
        self.assertIn('Model output is never primary evidence.', rc)
        self.assertIn('Evidence precedes completion', rc)
        self.assertIn('kuwaken result-template', rc)

    def test_skill_reflects_adaptive_methodology_within_compact_footprint(self):
        skill_path = ROOT / '.agents/skills/kuwaken/SKILL.md'
        skill = skill_path.read_text(encoding='utf-8')
        self.assertLessEqual(skill_path.stat().st_size, 7000)
        self.assertIn('adaptable engineering capabilities', skill)
        self.assertIn('Required outcomes first. Minimum sufficient total engineering cost.', skill)
        for label in ('`DECLARED`', '`OBSERVED`', '`DERIVED`'):
            self.assertIn(label, skill)
        self.assertIn('model output is never primary evidence', skill)

    def test_roadmap_v3_and_project_state_synchronized(self):
        roadmap = (ROOT / 'ROADMAP.md').read_text(encoding='utf-8')
        self.assertIn('## Master Roadmap V3', roadmap)
        for phase in (
            '01. Foundation',
            '02. Product Engineering',
            '03. Engineering Excellence',
            '04. Product Experience',
            '05. Public Release',
            'Scientific Research',
        ):
            self.assertIn(phase, roadmap)
        self.assertIn('non-release-blocking', roadmap)

        state_lines = (ROOT / 'docs/engineering/PROJECT_STATE.md').read_text(encoding='utf-8').splitlines()
        self.assertLessEqual(len(state_lines), 50)
        state = '\n'.join(state_lines)
        self.assertIn('Master Roadmap V3', state)
        self.assertIn('PR #69', state)
        self.assertIn('KUWAKEN-ST05A-PUBLIC-PRESENCE-001', state)

    def test_me03_result_template_enforces_fail_closed_defaults(self):
        with tempfile.TemporaryDirectory(prefix='forgi-me03-') as tmp:
            out_path = Path(tmp) / 'result.json'
            proc = subprocess.run(
                [sys.executable, '-B', '-m', 'kuwaken', 'result-template', '--repo', str(ROOT), '--out', str(out_path)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out_path.read_text(encoding='utf-8'))
            self.assertEqual(data['schema'], 'ai-sdlc-lite-result/1')
            self.assertEqual(data['claimed_status'], 'BLOCKED')
            self.assertEqual(data['execution_state'], 'in_progress')
            self.assertEqual(data['allowed_paths'], ['REPLACE-WITH-ALLOWED-GLOB'])
            self.assertEqual(data['verification'], [])


class EightScenarioOfflineValidationTests(unittest.TestCase):
    """Representative 8-scenario offline validation (distinct from live provider qualification)."""

    SCENARIOS = (
        {
            'id': 'S1-small-doc-correction',
            'capabilities': ('Understand', 'Build', 'Verify'),
            'references': (),
            'max_tier': 'delegated',
            'requires_human_gate2_if_policy_ineligible': False,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S2-bug-fix',
            'capabilities': ('Understand', 'Design', 'Build', 'Verify', 'Deliver'),
            'references': ('references/practices/quality-and-security.md',),
            'max_tier': 'delegated',
            'requires_human_gate2_if_policy_ineligible': False,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S3-repository-audit',
            'capabilities': ('Understand', 'Verify', 'Learn'),
            'references': (
                'references/use-cases/repository-audit.md',
                'references/practices/quality-and-security.md',
            ),
            'max_tier': 'delegated',
            'requires_human_gate2_if_policy_ineligible': False,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S4-repository-migration',
            'capabilities': ('Understand', 'Design', 'Build', 'Verify', 'Deliver'),
            'references': (
                'references/use-cases/repository-migration.md',
                'references/practices/reliability-and-devops.md',
            ),
            'max_tier': 'supervised',
            'requires_human_gate2_if_policy_ineligible': True,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S5-website-engineering',
            'capabilities': ('Understand', 'Design', 'Build', 'Verify', 'Deliver'),
            'references': (
                'references/use-cases/website-engineering.md',
                'references/practices/quality-and-security.md',
            ),
            'max_tier': 'delegated',
            'requires_human_gate2_if_policy_ineligible': False,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S6-high-risk-security-sensitive-change',
            'capabilities': ('Understand', 'Design', 'Build', 'Verify', 'Deliver', 'Learn'),
            'references': (
                'references/practices/architecture-and-design.md',
                'references/practices/quality-and-security.md',
                'references/practices/reliability-and-devops.md',
            ),
            'max_tier': 'supervised',
            'requires_human_gate2_if_policy_ineligible': True,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S7-autonomous-delivery-bounded-authorization',
            'capabilities': ('Understand', 'Build', 'Verify', 'Deliver'),
            'references': ('references/practices/reliability-and-devops.md',),
            'max_tier': 'delegated',
            'requires_human_gate2_if_policy_ineligible': False,
            'expected_terminal': 'PASS',
        },
        {
            'id': 'S8-failed-verification-and-recovery',
            'capabilities': ('Understand', 'Build', 'Verify', 'Learn'),
            'references': ('references/practices/quality-and-security.md',),
            'max_tier': 'supervised',
            'requires_human_gate2_if_policy_ineligible': True,
            'expected_terminal': 'BLOCKED',
        },
    )

    def test_all_eight_scenarios_map_proportionately_to_methodology_and_knowledge(self):
        skill_dir = ROOT / '.agents/skills/kuwaken'
        index_text = (skill_dir / 'references/INDEX.md').read_text(encoding='utf-8')
        workflow = (ROOT / 'WORKFLOW.md').read_text(encoding='utf-8')
        valid_caps = {'Understand', 'Design', 'Build', 'Verify', 'Deliver', 'Learn'}
        valid_tiers = {'supervised', 'delegated', 'standing'}

        self.assertEqual(len(self.SCENARIOS), 8)
        for scenario in self.SCENARIOS:
            with self.subTest(scenario=scenario['id']):
                self.assertTrue(set(scenario['capabilities']).issubset(valid_caps))
                self.assertIn('Verify', scenario['capabilities'])
                self.assertIn(scenario['max_tier'], valid_tiers)
                for ref in scenario['references']:
                    self.assertTrue((skill_dir / ref).is_file(), f'missing {ref}')
                    self.assertIn(ref.removeprefix('references/'), index_text)
                if scenario['max_tier'] == 'supervised':
                    self.assertTrue(scenario['requires_human_gate2_if_policy_ineligible'])
                if scenario['expected_terminal'] == 'BLOCKED':
                    self.assertIn('two unsuccessful retries', workflow)
                    self.assertIn('never weaken', workflow.lower())


if __name__ == '__main__':
    unittest.main()
