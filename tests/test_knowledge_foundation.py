"""Tests for FORGI Engineering Knowledge Foundation (WP-1/WP-2/WP-3):
- Native references/ integrity, link resolution, and footprint discipline
- Installation, upgrade from prior 3-file bundle, rollback/uninstall, path safety, and user-content preservation
- Offline scenario selection validation (distinct from live provider qualification)
"""

import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import install_skill as installer  # noqa: E402

EXPECTED_REFERENCES = (
    'references/INDEX.md',
    'references/native-interaction.md',
    'references/practices/architecture-and-design.md',
    'references/practices/quality-and-security.md',
    'references/practices/reliability-and-devops.md',
    'references/use-cases/repository-audit.md',
    'references/use-cases/repository-migration.md',
    'references/use-cases/website-engineering.md',
)


class KnowledgeReferenceIntegrityTests(unittest.TestCase):
    def test_all_references_exist_nonempty_and_links_resolve(self):
        skill_dir = ROOT / '.agents/skills/kuwaken'
        for rel in EXPECTED_REFERENCES:
            path = skill_dir / rel
            self.assertTrue(path.is_file(), f'missing reference: {rel}')
            text = path.read_text(encoding='utf-8')
            self.assertGreater(len(text), 200, f'reference unexpectedly short: {rel}')
            for link in re.findall(r'\[[^\]\n]+\]\(([^)\s]+)\)', text):
                if link.startswith(('http://', 'https://', '#')):
                    continue
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), link))
                self.assertTrue((skill_dir / resolved).is_file(), f'broken link {link} in {rel}')

    def test_skill_declares_adaptive_progressive_disclosure(self):
        skill = (ROOT / '.agents/skills/kuwaken/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('references/INDEX.md', skill)
        self.assertIn('default efficiency target', skill.lower())
        self.assertIn('llm-guided', skill.lower())
        self.assertNotIn('deterministic routing', skill.lower().replace('not deterministic routing', ''))

    def test_offline_scenario_selection_coverage(self):
        """Offline check that INDEX.md maps the 3 prioritized scenarios to appropriate modules."""
        index = (ROOT / '.agents/skills/kuwaken/references/INDEX.md').read_text(encoding='utf-8')
        scenarios = {
            'audit': ('use-cases/repository-audit.md', 'practices/quality-and-security.md'),
            'migration': ('use-cases/repository-migration.md', 'practices/reliability-and-devops.md'),
            'website': ('use-cases/website-engineering.md', 'practices/quality-and-security.md'),
        }
        for name, refs in scenarios.items():
            with self.subTest(scenario=name):
                for ref in refs:
                    self.assertIn(ref, index)


class KnowledgeDistributionAndLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='forgi-knowledge-dist-')
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / 'repo'
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], env=env, check=True)

    def run_init(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        return subprocess.run(
            [sys.executable, '-B', '-m', 'kuwaken', 'init', '--repo', str(self.repo), *args],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )

    def test_install_check_and_uninstall_with_references(self):
        for target, base in (('agents', '.agents/skills/kuwaken'), ('claude-code', '.claude/skills/kuwaken')):
            with self.subTest(target=target):
                res = self.run_init('--target', target, '--apply')
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('RESULT: INITIALIZED', res.stdout)
                for rel in EXPECTED_REFERENCES:
                    self.assertTrue((self.repo / base / rel).is_file(), rel)
                chk = self.run_init('--target', target, '--check')
                self.assertEqual(chk.returncode, 0, chk.stderr)
                self.assertIn('RESULT: CHECK_OK', chk.stdout)
                un = self.run_init('--target', target, '--uninstall')
                self.assertEqual(un.returncode, 0, un.stderr)
                self.assertIn('RESULT: UNINSTALLED', un.stdout)
                self.assertFalse((self.repo / base).exists())

    def test_upgrade_from_prior_three_file_bundle_installs_references(self):
        dest = self.repo / '.agents/skills/kuwaken'
        (dest / 'framework').mkdir(parents=True)
        core_files = {
            'SKILL.md': b'---\nname: kuwaken\n---\n# old\n',
            'framework/README.md': b'# old readme\n',
            'framework/LICENSE': b'MIT\n',
        }
        hashes = {k: installer.digest(v) for k, v in core_files.items()}
        for k, v in core_files.items():
            (dest / k).write_bytes(v)
        (dest / installer.MANIFEST).write_text(json.dumps({'format': 2, 'files': hashes}, indent=2) + '\n')

        upg = self.run_init('--upgrade')
        self.assertEqual(upg.returncode, 0, upg.stdout + upg.stderr)
        self.assertIn('RESULT: UPGRADED', upg.stdout)
        for rel in EXPECTED_REFERENCES:
            self.assertTrue((dest / rel).is_file(), rel)
        self.assertEqual(self.run_init('--check').returncode, 0)

    def test_user_edited_reference_fails_closed_and_is_preserved(self):
        self.assertEqual(self.run_init('--apply').returncode, 0)
        ref = self.repo / '.agents/skills/kuwaken/references/INDEX.md'
        ref.write_text('# user customized index\n', encoding='utf-8')
        for flag in ('--check', '--upgrade', '--uninstall'):
            res = self.run_init(flag)
            self.assertEqual(res.returncode, 2, (flag, res.stdout, res.stderr))
            self.assertIn('reason=installation_content_conflict', res.stderr)
        self.assertEqual(ref.read_text(encoding='utf-8'), '# user customized index\n')

    def test_manifest_rejects_unsafe_reference_paths(self):
        base = {'SKILL.md': '0' * 64, 'framework/LICENSE': '0' * 64, 'framework/README.md': '0' * 64}
        for bad in ('references/../escape.md', 'other/file.md', 'references/a\\b.md'):
            with self.assertRaises(installer.Blocked):
                installer.manifest_files({'format': 2, 'files': {**base, bad: '0' * 64}})


if __name__ == '__main__':
    unittest.main()
