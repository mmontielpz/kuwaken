"""Tests for FORGI legacy Skill migration, duplicate-Skill prevention, and safe modification preservation."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import install_skill as installer  # noqa: E402


def _make_legacy_bundle(repo: Path, target: str = 'agents', edited: bool = False) -> Path:
    dest = repo / installer.LEGACY_SKILL_TARGETS[target]
    dest.mkdir(parents=True, exist_ok=True)
    content, hashes = installer.bundle_content()
    for name, data in content.items():
        p = dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    if edited:
        (dest / 'SKILL.md').write_text('# user-edited legacy skill\n', encoding='utf-8')
    return dest


class ForgiLegacySkillMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='forgi-skill-mig-')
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

    def test_legacy_detected_and_refuses_duplicate_on_apply_and_check(self):
        legacy = _make_legacy_bundle(self.repo, 'agents')
        for flag in ('--apply', '--check', '--dry-run'):
            res = self.run_init(flag)
            self.assertEqual(res.returncode, 2, (flag, res.stdout, res.stderr))
            self.assertIn('reason=legacy_installation_present', res.stderr)
        self.assertTrue(legacy.is_dir())
        self.assertFalse((self.repo / '.agents/skills/kuwaken').exists())

    def test_legacy_upgrade_migrates_cleanly_without_duplicates_and_is_idempotent(self):
        for target, canon_rel, legacy_rel in (
            ('agents', '.agents/skills/kuwaken', '.agents/skills/forgi'),
            ('claude-code', '.claude/skills/kuwaken', '.claude/skills/forgi'),
        ):
            with self.subTest(target=target):
                _make_legacy_bundle(self.repo, target)
                prev = self.run_init('--target', target, '--upgrade', '--dry-run')
                self.assertEqual(prev.returncode, 0, prev.stderr)
                self.assertIn('RESULT: PREVIEW', prev.stdout)
                self.assertIn(f'REMOVE "{legacy_rel}/SKILL.md"', prev.stdout)
                self.assertIn(f'INSTALL "{canon_rel}/SKILL.md"', prev.stdout)
                self.assertTrue((self.repo / legacy_rel).is_dir())

                upg = self.run_init('--target', target, '--upgrade')
                self.assertEqual(upg.returncode, 0, upg.stderr)
                self.assertIn('RESULT: UPGRADED', upg.stdout)
                self.assertFalse((self.repo / legacy_rel).exists())
                self.assertTrue((self.repo / canon_rel / 'SKILL.md').is_file())

                # Idempotent re-apply & check
                chk = self.run_init('--target', target, '--check')
                self.assertEqual(chk.returncode, 0, chk.stderr)
                self.assertIn('RESULT: CHECK_OK', chk.stdout)
                self.assertFalse((self.repo / '.mcp.json').exists())  # the upgrade never installs MCP configuration
                reapply = self.run_init('--target', target, '--apply')
                self.assertEqual(reapply.returncode, 0, reapply.stderr)
                if target == 'claude-code':
                    # The first apply after the upgrade creates the project-local MCP file; the next one is unchanged.
                    self.assertIn('RESULT: INITIALIZED', reapply.stdout)
                    entry = json.loads((self.repo / '.mcp.json').read_bytes())['mcpServers']['kuwaken']
                    self.assertEqual(entry, {'command': sys.executable, 'args': ['-I', '-m', 'kuwaken.native_mcp']})
                    reapply = self.run_init('--target', target, '--apply')
                    self.assertEqual(reapply.returncode, 0, reapply.stderr)
                else:
                    self.assertFalse((self.repo / '.mcp.json').exists())
                self.assertIn('RESULT: UNCHANGED', reapply.stdout)

    def test_user_edited_legacy_skill_is_preserved_and_fails_safely(self):
        legacy = _make_legacy_bundle(self.repo, 'agents', edited=True)
        before = (legacy / 'SKILL.md').read_text(encoding='utf-8')
        upg = self.run_init('--upgrade')
        self.assertEqual(upg.returncode, 2, upg.stdout + upg.stderr)
        self.assertIn('reason=installation_content_conflict', upg.stderr)
        self.assertEqual((legacy / 'SKILL.md').read_text(encoding='utf-8'), before)
        self.assertFalse((self.repo / '.agents/skills/kuwaken').exists())

    def test_duplicate_active_skills_fail_closed(self):
        _make_legacy_bundle(self.repo, 'agents')
        canon = self.repo / '.agents/skills/kuwaken'
        canon.mkdir(parents=True)
        for flag in ('--check', '--apply', '--upgrade'):
            res = self.run_init(flag)
            self.assertEqual(res.returncode, 2, (flag, res.stdout, res.stderr))
            self.assertIn('reason=duplicate_skill_installation', res.stderr)

    def test_legacy_uninstall_removes_intact_bundle(self):
        legacy = _make_legacy_bundle(self.repo, 'agents')
        res = self.run_init('--uninstall')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('RESULT: UNINSTALLED', res.stdout)
        self.assertFalse(legacy.exists())

    def test_uninstall_preserves_owned_ai_sdlc_lite(self):
        self.assertEqual(self.run_init('--apply').returncode, 0)
        current = self.repo / '.agents/skills/kuwaken'
        forgi = _make_legacy_bundle(self.repo, 'agents')
        legacy = forgi.with_name('ai-sdlc-lite')
        forgi.rename(legacy)
        before = {path.relative_to(legacy): path.read_bytes() for path in legacy.rglob('*') if path.is_file()}
        for result in ('UNINSTALLED', 'NOT_INSTALLED'):
            done = self.run_init('--uninstall')
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn('RESULT: ' + result, done.stdout)
            self.assertFalse(current.exists())
            after = {path.relative_to(legacy): path.read_bytes() for path in legacy.rglob('*') if path.is_file()}
            self.assertEqual(after, before)


if __name__ == '__main__':
    unittest.main()
