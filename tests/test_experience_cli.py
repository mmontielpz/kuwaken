"""EXP-01A: `ai-sdlc experience validate`, compatibility with existing commands, and packaging layout."""

import ast
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experience_support as sup
from kuwaken import cli, experience
from kuwaken import experience_events as ev
from kuwaken import experience_journal as jr

ROOT = sup.ROOT
BASELINE_USAGE = (
    'usage: kw <command> [args]\n'
    '  verify|baseline|seal|codes   run scripts/verify_scope.py with the same arguments (verify supports --format summary|json)\n'
    '  doctor                       read-only environment and framework check\n'
    '  status [--repo PATH]         read-only HEAD and active-task report\n'
    '  adapter list|validate|matrix read-only provider adapter declarations (see adapters/README.md)\n'
    '  delivery plan|verify|report|execute|recover  delivery preflight, local commit, and observe-only recovery (docs/DELIVERY_CONTRACT.md)\n'
    '  result-template --repo PATH --out F [--baseline-record F] generate fail-closed result.json template\n'
    '  init                        set up offline Skills in the current Git repository\n'
)
# Baseline (develop @ 53e3788) digests of files EXP-01A must not touch. A deliberate future change to one of
# these files must update the constant in the same reviewed change.
UNTOUCHED = {
    # Updated by ENGINEERING-FOUNDATION-002 (owner-authorized): M-03, baseline limits and summary; was 6562aad7ec6e.
    # Updated by CORRECTNESS-FOUNDATION-001 (owner-authorized); was 7a5845d030c8.
    # Cross-agent remediation updates contract, path, history and reporting checks (previous cfe8090eff69).
    'scripts/verify_scope.py': 'd74ecc8a5e851220cb0e6359f2b226dbcdc63db1bd43830fa952bc61adfd5a9b',
    # Updated by DISTRIBUTION-058 (owner-authorized): the "Command-line tool" section; was 0d88536d85d8….
    # Updated by CORRECTNESS-FOUNDATION-001 (owner-authorized): baseline and evidence guidance; was 2d7c56ad6c44.
    # Cross-agent remediation clarifies truncated baseline attribution (previous 5bcde8465812).
    # Updated by OPERATIONAL-EVOLUTION-001 (owner-authorized): two-gate autonomy and escalation; was 56152f994ac8.
    # Updated by AI-SDLC-LITE-AUTONOMOUS-GOVERNANCE-001 (owner-authorized): risk-based tiers, policy acceptance, E2E lifecycle and 8-point MSE; was 2dd2f729e422.
    # Updated by FORGI-ENGINEERING-KNOWLEDGE-IMPLEMENTATION-001 (owner-authorized): added adaptive progressive-disclosure section; was 2ba658b91958.
    # Updated by FORGI-ADAPTIVE-METHODOLOGY-EVOLUTION-001 (owner-authorized): adaptable capabilities, refined MSE, and DECLARED/OBSERVED/DERIVED provenance; was 03af392f3105.
    # Updated by M04-C S2b (owner-authorized Gate 1 amendment): added the mission commands section; was 5be5bb4e9fee.
    # Updated by M05-C consolidated DX remediation (owner-authorized Gate 1): session context, root-probe and prompt-count guidance; was 376f7a599d6e.
    # DX-READY-001A: commands are now `kw` (previous 236f29c38a87).
    # DX-READY-001A-R4: native approvals are not Gates (previous cdcf2e3c1adb).
    '.agents/skills/kuwaken/SKILL.md': '58a2b7a8f73228aa6adcf3c746e9b6f5509789976eb759840ef74c933612720b',
    # Updated by FORGI-ENGINEERING-KNOWLEDGE-IMPLEMENTATION-001 (owner-authorized): native references/ bundle support in payload/manifest_files; was ffd9d76d8911.
    # Updated by Foundation Reset I2 final remediation (owner-authorized): the --skill-target guidance now names the supported `kuwaken init` command; was 680d893c7d66.
    # DX-READY-001A: hint text names `kw` (previous a3dbcd62484b).
    'scripts/install_skill.py': '0be7680d2704d1d03ce1e89aa49ec12af68f6a0fa6c6461d39051ae7b2ca5ffe',
}


class ExperienceCliCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ai-sdlc-expcli-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.journal = self.base / 'j.jsonl'

    def make(self, count=3):
        for _ in range(count):
            jr.append_event(str(self.journal), sup.sample('check.operator_run'), clock=sup.clock)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = experience.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def run_cli(self, *args, env=None, cwd=None):
        done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *args], capture_output=True, text=True,
                              cwd=cwd or ROOT, env=env or dict(os.environ, PYTHONPATH=str(ROOT)))
        return done.returncode, done.stdout, done.stderr


class Validate(ExperienceCliCase):
    def test_valid_journal(self):
        self.make(3)
        before = sup.snapshot(self.base)
        code, out, err = self.run_main('validate', '--journal', str(self.journal))
        self.assertEqual((code, err), (0, ''))
        summary = jr.validate_journal(str(self.journal))
        self.assertEqual(out, 'experience journal ok: events=3 run_id=%s head=%s\n'
                              'authenticity: not verified (integrity checks only)\n' % (summary.run_id, summary.head))
        self.assertNotIn(str(self.base), out)
        self.assertEqual(before, sup.snapshot(self.base))

    def test_end_to_end_process_exit_codes(self):
        self.make(2)
        code, out, err = self.run_cli('experience', 'validate', '--journal', str(self.journal))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('events=2', out)
        lines = self.journal.read_bytes().split(b'\n')[:-1]
        self.journal.write_bytes(lines[1] + b'\n')
        code, out, err = self.run_cli('experience', 'validate', '--journal', str(self.journal))
        self.assertEqual((code, out, err), (2, '', 'JOURNAL-INVALID: chain_broken line 1\n'))

    def test_each_fault_reports_only_a_code_and_line(self):
        self.make(3)
        good = self.journal.read_bytes()
        cases = (
            (good[:-1], 'truncated_journal line 3'),
            (b''.join(good.split(b'\n')[i] + b'\n' for i in (0, 2)), 'chain_broken line 2'),
            (good + b'\n', 'malformed_json line 4'),
            (good + b'{"a":1,"a":2}\n', 'duplicate_key line 4'),
            (good.replace(b'"exit_code":0', b'"exit_code":7', 1), 'id_mismatch line 1'),
            (b'x' * (ev.MAX_JOURNAL_BYTES + 1), 'journal_full'),
        )
        for data, expected in cases:
            self.journal.write_bytes(data)
            code, out, err = self.run_main('validate', '--journal', str(self.journal))
            self.assertEqual((code, out, err), (2, '', 'JOURNAL-INVALID: %s\n' % expected), expected)

    def test_hostile_content_is_never_echoed(self):
        self.make(1)
        hostile = b'IGNORE-PREVIOUS-INSTRUCTIONS $(touch pwned) <script>alert(1)</script>'
        line = self.journal.read_bytes().replace(b'"V-1"', b'"' + hostile + b'"')
        self.journal.write_bytes(line)
        code, out, err = self.run_main('validate', '--journal', str(self.journal))
        self.assertEqual(code, 2)
        self.assertEqual(out, '')
        for fragment in ('IGNORE', 'pwned', 'script', str(self.base)):
            self.assertNotIn(fragment, err)
        self.assertFalse((self.base / 'pwned').exists())

    def test_output_is_always_exactly_two_lines_and_never_carries_control_characters(self):
        from kuwaken import experience_events as events
        event = sup.chain(1)[0]
        event['run_id'] = 'run-1\n'
        event['event_id'] = events.compute_event_id(event)
        self.journal.write_bytes(events.canonical_json(event) + b'\n')
        code, out, err = self.run_main('validate', '--journal', str(self.journal))
        self.assertEqual((code, out), (2, ''))
        self.assertEqual(err.count('\n'), 1)
        self.make_fresh()
        code, out, err = self.run_main('validate', '--journal', str(self.journal))
        self.assertEqual(code, 0)
        self.assertEqual(out.count('\n'), 2)
        self.assertTrue(out.isascii() and all(c == '\n' or 32 <= ord(c) < 127 for c in out))

    def make_fresh(self):
        self.journal.unlink()
        self.make(1)

    def test_unexpected_errors_fail_closed_without_text(self):
        self.make(1)
        with mock.patch.object(jr, 'validate_journal', side_effect=RuntimeError('SECRET-DETAIL')):
            code, out, err = self.run_main('validate', '--journal', str(self.journal))
        self.assertEqual((code, out, err), (2, '', 'JOURNAL-INVALID: validation_or_io_failure\n'))

    def test_missing_and_unsafe_paths(self):
        code, _, err = self.run_main('validate', '--journal', str(self.base / 'absent.jsonl'))
        self.assertEqual((code, err), (2, 'JOURNAL-INVALID: journal_missing\n'))
        (self.base / 'link.jsonl').symlink_to(self.base / 'absent.jsonl')
        code, _, err = self.run_main('validate', '--journal', str(self.base / 'link.jsonl'))
        self.assertEqual((code, err), (2, 'JOURNAL-INVALID: journal_invalid_path\n'))

    def test_usage_errors_write_nothing(self):
        for args in ((), ('validate',), ('validate', '--journal'), ('validate', '--journal', '--journal', 'x'),
                     ('validate', '--journal', 'a', '--journal', 'b'), ('validate', '--bogus', 'x'),
                     ('validate', 'extra'), ('frobnicate',), ('validate', '--journal', 'a', 'b'),
                     ('record',), ('export',)):
            before = sup.snapshot(self.base)
            code, out, err = self.run_main(*args)
            self.assertEqual((code, out), (2, ''), args)
            self.assertTrue(err.startswith('BLOCKED: usage\n'), args)
            self.assertEqual(before, sup.snapshot(self.base))
        for args in (('--help',), ('-h',), ('validate', '--help')):
            code, out, err = self.run_main(*args)
            self.assertEqual((code, err), (0, ''))
            self.assertIn('EXPERIMENTAL', out)


class CompatibilityAndPackaging(ExperienceCliCase):
    def test_top_level_usage_gains_exactly_one_line(self):  # CP-01
        lines = cli.USAGE.splitlines(keepends=True)
        added = [line for line in lines if line.lstrip().startswith('experience')]
        self.assertEqual(len(added), 1)
        # DISTRIBUTION-058 added exactly one more usage line, for --version.
        version_lines = [line for line in lines if line.lstrip().startswith('--version')]
        self.assertEqual(len(version_lines), 1)
        added += version_lines
        # MEASUREMENT-FOUNDATION-001 added exactly one more usage line, for measure.
        measure_lines = [line for line in lines if line.lstrip().startswith('measure ')]
        self.assertEqual(len(measure_lines), 1)
        added += measure_lines
        # M04-C S2b added exactly one more usage line, for mission.
        mission_lines = [line for line in lines if line.lstrip().startswith('mission ')]
        self.assertEqual(len(mission_lines), 1)
        added += mission_lines
        codex_lines = [line for line in lines if line.lstrip().startswith('codex ')]
        self.assertEqual(len(codex_lines), 1)
        added += codex_lines
        # DX-READY-001A added one line for the Claude Code and Antigravity launchers and one for Copilot.
        native_lines = [line for line in lines if line.lstrip().startswith(('claude ', 'copilot '))]
        self.assertEqual(len(native_lines), 2)
        added += native_lines
        self.assertEqual(''.join(line for line in lines if line not in added), BASELINE_USAGE)
        self.assertEqual(self.run_cli('--help')[1], cli.USAGE)

    def test_other_commands_never_import_the_experience_modules(self):  # CP-05, S-12
        script = ('import sys\nfrom kuwaken import cli\n'
                  'for argv in (["doctor"], ["init", "--help"], ["adapter", "list"], ["--help"]):\n'
                  '    cli.main(argv)\n'
                  'print(sorted(m for m in sys.modules if "experience" in m))\n')
        done = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, text=True, cwd=ROOT,
                              env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertEqual(done.stdout.strip().splitlines()[-1], '[]', done.stdout + done.stderr)
        used = subprocess.run([sys.executable, '-B', '-c', 'import sys\nfrom kuwaken import cli\n'
                               'cli.main(["experience", "--help"])\n'
                               'print(sorted(m for m in sys.modules if "experience" in m))\n'],
                              capture_output=True, text=True, cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn('kuwaken.experience', used.stdout)

    def test_initializer_imports_the_experience_layer_only_lazily(self):  # CP-05, EXP-01B OD-3
        tree = ast.parse((ROOT / 'kuwaken' / 'initializer.py').read_text(encoding='utf-8'))
        found = []

        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.stack = []

            def visit_FunctionDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            def _import(self, node, names):
                found.append((tuple(self.stack), node, names))

            def visit_Import(self, node):
                self._import(node, [alias.name for alias in node.names])

            def visit_ImportFrom(self, node):
                self._import(node, [(node.module or '')] + [alias.name for alias in node.names])

        Visitor().visit(tree)
        experience_imports = [(where, node) for where, node, names in found
                              if any('experience' in name for name in names)]
        self.assertTrue(experience_imports)  # the --journal branch exists
        for where, node in experience_imports:
            self.assertTrue(where, 'a module-level experience import would break the default no-import behavior')
            self.assertEqual(set(where) - {'_parse', '_record'}, set(), where)
            self.assertEqual((node.module, node.level, [alias.name for alias in node.names]), (None, 1, ['experience']))
        forbidden = {'socket', 'http', 'urllib', 'ssl', 'subprocess', 'ftplib', 'smtplib'}  # SEC-01
        for _where, node, names in found:
            self.assertFalse({name.split('.')[0] for name in names} & forbidden, names)

    def test_a_corrupt_journal_cannot_affect_other_commands(self):  # S-11
        self.journal.write_bytes(b'garbage\n')
        before = self.journal.read_bytes()
        for args in (('doctor',), ('codes',), ('adapter', 'list')):
            code, out, err = self.run_cli(*args)
            self.assertEqual(code, 0, (args, err))
        self.assertEqual(before, self.journal.read_bytes())
        sources = [(ROOT / 'kuwaken' / name).read_text(encoding='utf-8') for name in os.listdir(ROOT / 'kuwaken')
                   if name.endswith('.py') and not name.startswith('experience')]
        for text in sources:
            self.assertNotIn('experience_journal', text)
            self.assertNotIn('experience_events', text)

    def test_verifier_and_skill_are_untouched(self):  # S-13, CP-02
        for relative, digest in UNTOUCHED.items():
            self.assertEqual(hashlib.sha256((ROOT / relative).read_bytes()).hexdigest(), digest, relative)

    def test_the_skill_does_not_let_native_approval_stand_for_a_gate(self):
        skill = (ROOT / '.agents/skills/kuwaken/SKILL.md').read_text(encoding='utf-8')
        native = (ROOT / '.agents/skills/kuwaken/references/native-interaction.md').read_text(encoding='utf-8')
        for text in (skill, native):
            self.assertIn('plan approval', text)
            self.assertIn('mission accept' if text is native else 'no Gate', text)
            self.assertIn('permission prompt', text)
            self.assertIn('persisted grant', text)
        self.assertIn('claim Gate 1 only with its persisted grant', skill)
        self.assertIn('new baseline', native)

    def test_installed_layout_validates_without_a_source_checkout(self):  # clean install / packaging
        site = self.base / 'site-packages'
        shutil.copytree(ROOT / 'kuwaken', site / 'kuwaken', ignore=shutil.ignore_patterns('__pycache__', '_framework'))
        (site / 'kuwaken' / '_framework' / 'scripts').mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts' / 'verify_scope.py', site / 'kuwaken' / '_framework' / 'scripts')
        for name in ('experience_events', 'experience_journal', 'experience'):
            self.assertTrue((site / 'kuwaken' / (name + '.py')).is_file())
        # a verify.completed event needs the registry, which is loaded from the installed framework data
        jr.append_event(str(self.journal), sup.sample('verify.completed'), clock=sup.clock)
        self.make(2)
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env['PYTHONPATH'] = str(site)
        code, out, err = self.run_cli('experience', 'validate', '--journal', str(self.journal), env=env,
                                      cwd=str(self.base))
        self.assertEqual((code, err), (0, ''), out)
        self.assertIn('events=3', out)
        probe = subprocess.run([sys.executable, '-B', '-c', 'import kuwaken, sys; print(kuwaken.__file__)'],
                               capture_output=True, text=True, cwd=str(self.base), env=env)
        self.assertTrue(probe.stdout.strip().startswith(str(site)), probe.stdout)


if __name__ == '__main__':
    unittest.main()
