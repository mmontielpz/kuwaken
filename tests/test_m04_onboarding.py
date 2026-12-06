"""M04 doctor inventory. Read-only. No install, network, or skill deletion."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def doctor(cwd, path=None):
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    if path is not None:
        env['PATH'] = str(path)
    return subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'doctor'], cwd=cwd, env=env, capture_output=True)


class DoctorInventory(unittest.TestCase):
    def test_legacy_and_current_skills_are_hashed_without_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / '.agents' / 'skills' / 'ai-sdlc-lite'
            current = root / '.claude' / 'skills' / 'kuwaken'
            legacy.mkdir(parents=True)
            current.mkdir(parents=True)
            (legacy / 'SKILL.md').write_bytes(b'legacy\n')
            (current / 'SKILL.md').write_bytes(b'current\n')
            linked = root / '.github' / 'skills' / 'linked'
            linked.parent.mkdir(parents=True)
            linked.symlink_to(legacy, target_is_directory=True)
            digest = hashlib.sha256(b'legacy\n').hexdigest()
            done = doctor(tmp)
            text = done.stdout.decode()
            self.assertEqual(done.returncode, 0, done.stderr.decode())
            self.assertIn('skill project-agents ai-sdlc-lite: PRESENT sha256=%s legacy=yes' % digest, text)
            self.assertIn('skill project-claude kuwaken: PRESENT', text)
            self.assertNotIn('skill project-github linked', text)
            self.assertIn('cp -RP .agents/skills/ai-sdlc-lite "$backup/"', text)
            self.assertIn('provider copilot:', text)
            self.assertIn('qualified=UNKNOWN', text)
            self.assertIn('qualified=PENDING_M05', text)
            self.assertIn('activated=NOT_RUN', text)
            self.assertTrue((legacy / 'SKILL.md').is_file())

    def test_canonical_provider_paths_and_absent_cli_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'git').symlink_to(shutil.which('git'))
            claude = bin_dir / 'claude'
            claude.write_text('#!/bin/sh\n: > provider-was-run\n')
            claude.chmod(0o755)
            marker = root / '.claude/skills/kuwaken/SKILL.md'
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b'current\n')
            # A linked scope ancestor must not make the same marker visible to shared providers.
            (root / '.agents').symlink_to(root / '.claude', target_is_directory=True)
            done = doctor(root, bin_dir)
            text = done.stdout.decode()
            self.assertEqual(done.returncode, 0, done.stderr.decode())
            self.assertIn('provider claude-code: INSTALLED launcher=claude project_skill=PRESENT', text)
            self.assertIn('provider agy: ABSENT launcher=agy project_skill=NOT_SEEN', text)
            self.assertIn('then run `agy --version`', text)
            self.assertIn('copilot --no-auto-update --version', text)
            self.assertNotIn('provider gemini:', text)
            self.assertFalse((root / 'provider-was-run').exists())

    def test_empty_directory_reports_no_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = doctor(tmp).stdout.decode()
            self.assertIn('skill inventory: NONE in the current directory', text)


if __name__ == '__main__':
    unittest.main()
