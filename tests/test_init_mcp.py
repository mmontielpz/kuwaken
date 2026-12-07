"""Project-local MCP configuration installed with the Claude Code target: ownership, preservation, refusal."""

from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
import shutil
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from kuwaken import experience_events as ev
from kuwaken import experience_journal as jr
from kuwaken import initializer as init

CLAUDE = '.claude/skills/kuwaken'
OTHER = b'{\n  "mcpServers": {"other": {"command": "x"}}\n}\n'


def tree(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
            for p in sorted(root.rglob('*')) if '.git/' not in p.as_posix() + '/' and p.name != '.git'}


class McpConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kuwaken-mcp-')
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        self.mcp = self.repo / '.mcp.json'
        self.expected = init._mcp_text(sys.executable)

    def run_main(self, argv, **env):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                patch('subprocess.run', side_effect=AssertionError('subprocess forbidden')), \
                patch.object(socket, 'socket', side_effect=AssertionError('network forbidden')):
            code = init.main(argv)
        return code, out.getvalue(), err.getvalue()

    def invoke(self, *args):
        return self.run_main(['--repo', str(self.repo), '--target', 'claude-code', *args])

    def test_apply_creates_exact_config_and_is_idempotent(self):
        code, out, err = self.invoke('--apply')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('RESULT: INITIALIZED', out)
        self.assertEqual(self.mcp.read_bytes(), self.expected)
        entry = json.loads(self.expected)['mcpServers']['kuwaken']
        self.assertEqual(entry, {'command': sys.executable, 'args': ['-I', '-m', 'kuwaken.native_mcp']})
        before = tree(self.repo)
        code, out, err = self.invoke('--apply')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('RESULT: UNCHANGED', out)
        self.assertIn('MCP Verified .mcp.json', out)
        self.assertEqual(tree(self.repo), before)

    def test_preview_and_check_create_nothing(self):
        before = tree(self.repo)
        code, out, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn('MCP Would create .mcp.json', out)
        code, out, _ = self.invoke('--dry-run')
        self.assertEqual(code, 0)
        self.assertIn('MCP Would create .mcp.json', out)
        self.assertTrue(out.endswith('RESULT: PREVIEW\n'))
        self.assertEqual(tree(self.repo), before)

    def test_check_verifies_skill_only_and_ignores_the_mcp_file(self):
        self.invoke('--apply')
        self.mcp.write_bytes(b'{not json')
        code, out, err = self.invoke('--check')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('RESULT: CHECK_OK', out)
        self.assertNotIn('MCP ', out)

    def test_preview_result_matches_apply_for_every_config_state(self):
        self.invoke('--apply')
        for name, data, preview, apply in (
                ('absent', None, 'PREVIEW', 'INITIALIZED'), ('owned', self.expected, 'UNCHANGED', 'UNCHANGED'),
                ('foreign', OTHER, 'UNCHANGED', 'UNCHANGED')):
            with self.subTest(name):
                self.mcp.unlink(missing_ok=True)
                if data:
                    self.mcp.write_bytes(data)
                before = tree(self.repo)
                for flag in ((), ('--dry-run',)):
                    code, out, _ = self.invoke(*flag)
                    self.assertEqual(code, 0)
                    self.assertTrue(out.endswith('RESULT: %s\n' % preview), (flag, out[-60:]))
                    self.assertEqual(tree(self.repo), before)
                code, out, _ = self.invoke('--apply')
                self.assertTrue(out.endswith('RESULT: %s\n' % apply), out[-60:])
        code, out, _ = self.run_main(['--repo', str(self.repo), '--dry-run'])
        self.assertTrue(out.endswith('RESULT: PREVIEW\n') or out.endswith('RESULT: UNCHANGED\n'))

    def test_existing_skill_without_config_gets_config_on_apply(self):
        self.invoke('--apply')
        self.mcp.unlink()
        code, out, _ = self.invoke('--apply')
        self.assertEqual(code, 0)
        self.assertIn('RESULT: INITIALIZED', out)
        self.assertEqual(self.mcp.read_bytes(), self.expected)

    def test_agents_target_never_writes_config(self):
        code, _, _ = self.run_main(['--repo', str(self.repo), '--apply'])
        self.assertEqual(code, 0)
        self.assertFalse(self.mcp.exists())

    def test_unrelated_existing_config_is_preserved_byte_identical(self):
        self.mcp.write_bytes(OTHER)
        code, out, err = self.invoke('--apply')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('MCP Preserved unmodified', out)
        self.assertEqual(self.mcp.read_bytes(), OTHER)
        self.assertTrue((self.repo / CLAUDE / 'SKILL.md').is_file())
        code, out, _ = self.invoke('--uninstall')
        self.assertEqual(code, 0)
        self.assertEqual(self.mcp.read_bytes(), OTHER)

    def test_conflicts_and_unsafe_files_are_refused_without_mutation(self):
        cases = {
            'conflicting entry': (b'{"mcpServers": {"kuwaken": {"command": "other"}}}\n', 'mcp_config_conflict'),
            'edited owned entry': (self.expected.replace(b'"-I"', b'"-X"'), 'mcp_config_conflict'),
            'invalid json': (b'{not json', 'mcp_config_invalid'),
            'not an object': (b'[]', 'mcp_config_invalid'),
            'servers not an object': (b'{"mcpServers": []}', 'mcp_config_invalid'),
            'command-only edit': (self.expected.replace(sys.executable.encode(), b'/opt/other/bin/python'),
                                  'mcp_config_conflict'),
        }
        for name, (data, reason) in cases.items():
            with self.subTest(name):
                self.mcp.write_bytes(data)
                before = tree(self.repo)
                code, _, err = self.invoke('--apply')
                self.assertEqual(code, 2)
                self.assertIn('reason=' + reason, err)
                self.assertEqual(tree(self.repo), before)
                self.assertFalse((self.repo / '.claude').exists())
        self.mcp.unlink()
        target = Path(self.temp.name) / 'elsewhere.json'
        target.write_bytes(OTHER)
        self.mcp.symlink_to(target)
        before = tree(self.repo)
        code, _, err = self.invoke('--apply')
        self.assertEqual(code, 2)
        self.assertIn('reason=unsafe_file', err)
        self.assertEqual(tree(self.repo), before)
        self.assertEqual(target.read_bytes(), OTHER)

    def test_uninstall_removes_only_owned_config(self):
        self.invoke('--apply')
        before = tree(self.repo)
        code, out, _ = self.invoke('--uninstall', '--dry-run')
        self.assertEqual(code, 0)
        self.assertIn('REMOVE ".mcp.json"', out)
        self.assertEqual(tree(self.repo), before)
        code, out, _ = self.invoke('--uninstall')
        self.assertEqual(code, 0)
        self.assertFalse(self.mcp.exists())
        self.assertFalse((self.repo / CLAUDE).exists())

    def run_auto(self, *args):
        with tempfile.TemporaryDirectory(dir=self.temp.name) as bin_dir:
            launcher = Path(bin_dir) / 'claude'
            launcher.write_text('#!/bin/sh\nexit 97\n')
            launcher.chmod(0o755)
            with patch.dict(os.environ, PATH=bin_dir), patch.object(Path, 'cwd', return_value=self.repo):
                return self.run_main(list(args))

    def test_refusals_are_recorded_as_valid_install_failed_events(self):
        journal = Path(self.temp.name) / 'j' / 'j.jsonl'
        journal.parent.mkdir()
        cases = (('conflict', b'{"mcpServers": {"kuwaken": {}}}', 'mcp_config_conflict', 'installation_content_conflict'),
                 ('invalid', b'{not json', 'mcp_config_invalid', 'validation_or_io_failure'),
                 ('interpreter', None, 'mcp_interpreter_unknown', 'validation_or_io_failure'))
        for name, data, reason, journaled in cases:
            with self.subTest(name):
                self.mcp.unlink(missing_ok=True)
                if data:
                    self.mcp.write_bytes(data)
                with patch.object(sys, 'executable', '' if data is None else sys.executable):
                    code, _, err = self.invoke('--apply', '--journal', str(journal), '--repo-classification', 'synthetic')
                self.assertEqual(code, 2)
                self.assertIn('reason=' + reason, err)
                self.assertNotIn('JOURNAL:', err)
                last = jr.parse_journal(journal.read_bytes())[0][-1]
                self.assertEqual((last['type'], last['data']['reason_code']), ('install.failed', journaled))
                self.assertIn(journaled, ev.INIT_REASONS)  # the frozen /1 set, unchanged

    def test_upgrade_never_installs_or_inspects_the_mcp_file(self):
        self.invoke('--apply')
        self.mcp.write_bytes(b'{"mcpServers": {"kuwaken": {"command": "other"}}}\n')
        before = tree(self.repo)
        for args in (('--upgrade',), ('--upgrade', '--dry-run')):
            code, out, err = self.invoke(*args)
            self.assertEqual((code, err), (0, ''))
            self.assertNotIn('MCP ', out)
        self.assertEqual(tree(self.repo), before)
        self.mcp.unlink()
        self.assertEqual(self.invoke('--upgrade')[0], 0)
        self.assertFalse(self.mcp.exists())

    def test_automatic_late_conflict_leaves_no_git_or_skill_residue(self):
        shutil.rmtree(self.repo / '.git/info')
        self.mcp.write_bytes(OTHER)
        with patch.object(init, '_mcp_plan', return_value='create'):
            code, _, err = self.run_auto()
        self.assertEqual(code, 2)
        self.assertIn('reason=mcp_config_conflict', err)
        self.assertEqual(self.mcp.read_bytes(), OTHER)
        self.assertFalse((self.repo / '.git/info').exists())
        self.assertFalse((self.repo / '.claude').exists())

    def test_uninstall_keeps_a_config_that_is_not_exactly_ours_and_never_blocks_on_it(self):
        self.invoke('--apply')
        for data in (self.expected.replace(sys.executable.encode(), b'/opt/other/bin/python'), b'{not json'):
            with self.subTest(data[:24]):
                self.mcp.write_bytes(data)
                code, out, err = self.invoke('--uninstall')
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(self.mcp.read_bytes(), data)
                self.assertFalse((self.repo / CLAUDE).exists())
                self.mcp.unlink()
                self.assertEqual(self.invoke('--apply')[0], 0)

    def test_uninstall_leaves_an_unsafe_config_path_alone(self):
        self.invoke('--apply')
        self.mcp.unlink()
        target = Path(self.temp.name) / 'elsewhere.json'
        target.write_bytes(self.expected)
        self.mcp.symlink_to(target)
        self.assertEqual(self.invoke('--uninstall')[0], 0)
        self.assertTrue(self.mcp.is_symlink())
        self.assertEqual(target.read_bytes(), self.expected)

    def test_uninstall_does_not_delete_a_config_replaced_after_inspection(self):
        self.invoke('--apply')
        real = init._remove_owned

        def replace_then_remove(*args):
            self.mcp.write_bytes(OTHER)
            return real(*args)
        with patch.object(init, '_remove_owned', replace_then_remove):
            self.assertEqual(self.invoke('--uninstall')[0], 0)
        self.assertEqual(self.mcp.read_bytes(), OTHER)

    def test_a_config_appearing_after_preflight_is_refused_before_the_skill_is_written(self):
        with patch.object(init, '_mcp_plan', return_value='create'):
            self.mcp.write_bytes(OTHER)
            code, _, err = self.invoke('--apply')
        self.assertEqual(code, 2)
        self.assertIn('reason=mcp_config_conflict', err)
        self.assertEqual(self.mcp.read_bytes(), OTHER)
        self.assertFalse((self.repo / '.claude').exists())

    def test_uninstall_without_skill_leaves_config(self):
        self.mcp.write_bytes(self.expected)
        self.assertIn('NOT_INSTALLED', self.invoke('--uninstall')[1])
        self.assertEqual(self.mcp.read_bytes(), self.expected)

    def test_automatic_init_installs_excludes_and_preserves_with_claude_launcher(self):
        def auto(*args):
            with tempfile.TemporaryDirectory(dir=self.temp.name) as bin_dir:
                launcher = Path(bin_dir) / 'claude'
                launcher.write_text('#!/bin/sh\nexit 97\n')
                launcher.chmod(0o755)
                with patch.dict(os.environ, PATH=bin_dir), patch.object(Path, 'cwd', return_value=self.repo):
                    return self.run_main(list(args))
        before = tree(self.repo)
        code, out, err = auto('--dry-run')
        self.assertEqual(code, 0, err)
        self.assertIn('MCP Would create .mcp.json', out)
        self.assertEqual(tree(self.repo), before)
        code, out, err = auto()
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(self.mcp.read_bytes(), self.expected)
        self.assertIn(b'/.mcp.json\n', (self.repo / '.git/info/exclude').read_bytes())
        self.assertEqual(git_status(self.repo), '')
        self.assertIn('RESULT: UNCHANGED', auto()[1])
        self.mcp.write_bytes(OTHER)
        before = tree(self.repo)
        self.assertEqual(auto()[0], 0)
        self.assertEqual(tree(self.repo), before)
        exclude = self.repo / '.git/info/exclude'
        exclude.write_bytes(exclude.read_bytes().replace(b'/.mcp.json\n', b''))
        self.mcp.write_bytes(self.expected)
        self.assertEqual(auto()[0], 0)
        self.assertIn(b'/.mcp.json\n', exclude.read_bytes())  # an owned file is re-excluded after a partial run

    def test_automatic_conflict_on_a_fresh_repository_changes_nothing_including_git_metadata(self):
        self.mcp.write_bytes(b'{"mcpServers": {"kuwaken": {}}}')
        git = self.repo / '.git'
        before = {p.relative_to(git).as_posix(): (p.read_bytes() if p.is_file() else None)
                  for p in sorted(git.rglob('*'))}
        with tempfile.TemporaryDirectory(dir=self.temp.name) as bin_dir:
            launcher = Path(bin_dir) / 'claude'
            launcher.write_text('#!/bin/sh\nexit 97\n')
            launcher.chmod(0o755)
            with patch.dict(os.environ, PATH=bin_dir), patch.object(Path, 'cwd', return_value=self.repo):
                code, _, err = self.run_main([])
        self.assertEqual(code, 2)
        self.assertIn('reason=mcp_config_conflict', err)
        self.assertEqual({p.relative_to(git).as_posix(): (p.read_bytes() if p.is_file() else None)
                          for p in sorted(git.rglob('*'))}, before)
        self.assertFalse((self.repo / '.claude').exists())


def git_status(repo):
    return subprocess.run(['git', '-C', str(repo), 'status', '--porcelain'],
                          capture_output=True, text=True, check=True).stdout


if __name__ == '__main__':
    unittest.main()
