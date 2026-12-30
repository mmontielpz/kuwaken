"""Deterministic tests for the provider adapter contract (ai-sdlc-adapter/1) and the `adapter` CLI namespace.

Offline and read-only. No provider is executed, probed or installed; fixtures are synthetic.
"""

import ast
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kuwaken import adapters  # noqa: E402

PROVIDERS = ('claude-code', 'copilot', 'codex', 'agy')
CAPABILITIES = ('version_detect', 'skill_install', 'skill_discovery', 'skill_invocation', 'instruction_file',
                'noninteractive_run', 'structured_output', 'resume', 'cancellation', 'timeout', 'native_sandbox',
                'native_approval', 'usage_reporting')
STATUSES = ('SUPPORTED', 'NOT_QUALIFIED', 'UNKNOWN', 'UNSUPPORTED')
NEEDED = ('AGENTS.md', '.agents/skills/kuwaken/SKILL.md', 'QUALIFICATION.md', 'QUALIFICATION_MATRIX.md', 'README.md',
          'scripts/install_skill.py', 'adapters/agents/codex/README.md', 'adapters/agents/codex/examples/declaration.json',
          'docs/qualification/CLAUDE-C1B-runtime-discovery.md',
          'docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md')
S, N, U = 'SUPPORTED', 'NOT_QUALIFIED', 'UNKNOWN'
EXPECTED = {  # the locked classification; any change must be a deliberate, evidence-backed edit
    'claude-code': {**dict.fromkeys(CAPABILITIES, U), 'version_detect': S, 'skill_install': S, 'skill_discovery': S,
                    'skill_invocation': S, 'noninteractive_run': S, 'structured_output': S, 'usage_reporting': S},
    'copilot': {'version_detect': S, 'skill_install': S, 'skill_discovery': S, 'skill_invocation': S,
                'instruction_file': S, 'noninteractive_run': S, 'structured_output': S, 'resume': U, 'cancellation': U,
                'timeout': U, 'native_sandbox': N, 'native_approval': N, 'usage_reporting': S},
    'codex': {'version_detect': S, 'skill_install': S, 'skill_discovery': N, 'skill_invocation': S,
              'instruction_file': N, 'noninteractive_run': S, 'structured_output': S, 'resume': U, 'cancellation': U,
              'timeout': U, 'native_sandbox': S, 'native_approval': N, 'usage_reporting': S},
    'agy': {**dict.fromkeys(CAPABILITIES, U), 'version_detect': S, 'skill_install': S, 'skill_discovery': N,
            'skill_invocation': S, 'noninteractive_run': S, 'structured_output': S, 'timeout': S,
            'usage_reporting': S},
}
UNSAFE = ('\x1b', '\u009b', '\u0085', '\u2028', '\u202e', '\u200b', '\u00a0', '\u3000', '\ufffd', '\ue000')


def cli_env(**extra):
    env = dict(os.environ)
    env.update({'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'})
    env.update(extra)
    return env


def run_cli(*args, cwd=None, env=None):
    done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *args], cwd=cwd, env=env or cli_env(), capture_output=True)
    return done.returncode, done.stdout.decode('utf-8', errors='replace'), done.stderr.decode('utf-8', errors='replace')


def tree_digest(root):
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


class Project(unittest.TestCase):
    """A disposable project holding just the evidence files the declarations cite."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.project = self.base / 'project'
        for rel in NEEDED:
            target = self.project / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, target)
        self.vocab, error = adapters.load_vocabulary()
        self.assertIsNone(error)
        self.good = json.loads((ROOT / 'adapters/agents/copilot/provider-adapter.json').read_text(encoding='utf-8'))

    def declaration(self):
        return copy.deepcopy(self.good)

    def write(self, data, name='decl.json'):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
        return path

    def check(self, data, name='decl.json'):
        report, _ = adapters.validate_declaration(self.write(data, name), self.project, self.vocab)
        return report

    def assert_valid(self, data):
        report = self.check(data)
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['state'], 'ADAPTER_DECLARATION_VALID')
        return report

    def assert_invalid(self, data, fragment=None):
        report = self.check(data)
        self.assertEqual(report['state'], 'INVALID', 'declaration was accepted')
        self.assertTrue(report['errors'])
        if fragment:
            self.assertTrue(any(fragment in e for e in report['errors']), (fragment, report['errors']))
        for error in report['errors']:
            self.assertTrue(error.isascii() or not any(c in error for c in UNSAFE), error)
        return report


class ShippedDeclarations(Project):
    def test_all_three_providers_validate(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                report, data = adapters.validate_declaration(ROOT / f'adapters/agents/{provider}/provider-adapter.json', ROOT)
                self.assertEqual((report['state'], report['errors'], report['provider']), ('ADAPTER_DECLARATION_VALID', [], provider))
                self.assertEqual(data['provider'], provider)

    def test_report_never_claims_execution_probing_or_qualification(self):
        report, _ = adapters.validate_declaration(ROOT / 'adapters/agents/codex/provider-adapter.json', ROOT)
        self.assertIs(report['execution_authorized'], False)
        self.assertIs(report['provider_executed'], False)
        self.assertIs(report['version_probed'], False)
        self.assertIs(report['effective_permissions_verified'], False)
        self.assertEqual(report['qualification'], {'smoke': 'NOT_RUN', 'deep': 'NOT_RUN'})

    def test_exact_vocabulary(self):
        self.assertEqual(tuple(self.vocab['providers']), PROVIDERS)
        self.assertEqual(tuple(self.vocab['statuses']), STATUSES)
        self.assertEqual(tuple(self.vocab['capabilities']), CAPABILITIES)
        self.assertEqual(tuple(self.vocab['bases']), ('observed', 'documented', 'configuration', 'none'))
        for provider in PROVIDERS:
            data = json.loads((ROOT / f'adapters/agents/{provider}/provider-adapter.json').read_text(encoding='utf-8'))
            self.assertEqual(tuple(data['capabilities']), CAPABILITIES, provider)

    def test_locked_classification_per_provider(self):
        for provider in PROVIDERS:
            data = json.loads((ROOT / f'adapters/agents/{provider}/provider-adapter.json').read_text(encoding='utf-8'))
            actual = {name: entry['status'] for name, entry in data['capabilities'].items()}
            self.assertEqual(actual, EXPECTED[provider], provider)

    def test_declarations_stay_inside_their_evidence(self):
        for provider in PROVIDERS:
            data = json.loads((ROOT / f'adapters/agents/{provider}/provider-adapter.json').read_text(encoding='utf-8'))
            self.assertIs(data['execution_authorized'], False)
            self.assertEqual(data['qualification'], {'smoke': 'NOT_RUN', 'deep': 'NOT_RUN'})
            self.assertEqual(data['provider_version']['compatibility_claim'], 'none')

    def test_versions_and_instructions_agree_with_existing_records(self):
        existing = json.loads((ROOT / 'adapters/agents/codex/examples/declaration.json').read_text(encoding='utf-8'))
        load = lambda p: json.loads((ROOT / f'adapters/agents/{p}/provider-adapter.json').read_text(encoding='utf-8'))
        self.assertEqual(load('copilot')['provider_version']['observed'], '1.0.117')
        self.assertEqual(load('codex')['provider_version']['observed'], '0.172.0')
        self.assertEqual(load('codex')['instruction_files'], existing['instruction_paths'])
        self.assertEqual(load('codex')['skill']['source_path'], existing['skill_path'])
        self.assertEqual(load('claude-code')['provider_version']['observed'], '2.1.333')
        self.assertEqual(load('agy')['provider_version']['observed'], '1.5.22')

    def test_declarations_do_not_exceed_the_qualification_matrix(self):
        text = (ROOT / 'QUALIFICATION_MATRIX.md').read_text(encoding='utf-8')
        rows = {name: next(line for line in text.splitlines() if line.startswith('| ' + name + ' |'))
                for name in ('GitHub Copilot CLI', 'OpenAI Codex', 'Claude Code')}
        cells = {name: [c.strip() for c in row.split('|')] for name, row in rows.items()}
        for name in rows:
            self.assertEqual(cells[name][6], 'NOT RUN', name)  # deep
        self.assertTrue(cells['Claude Code'][2].startswith('UNKNOWN'))
        self.assertTrue(cells['Claude Code'][5].startswith('NOT RUN'))
        self.assertIn('1.0.109', rows['GitHub Copilot CLI'])
        self.assertIn('0.167.2', rows['OpenAI Codex'])
        self.assertIn('UNVERIFIED', cells['OpenAI Codex'][4])
        claude = json.loads((ROOT / 'adapters/agents/claude-code/provider-adapter.json').read_text(encoding='utf-8'))
        self.assertEqual({n for n, e in claude['capabilities'].items() if e['status'] != 'UNKNOWN'},
                         {'version_detect', 'skill_install', 'skill_discovery', 'skill_invocation',
                          'noninteractive_run', 'structured_output', 'usage_reporting'})
        self.assertEqual(claude['qualification'], {'smoke': 'NOT_RUN', 'deep': 'NOT_RUN'})


class StatusEvidenceConsistency(Project):
    def setCap(self, name, **changes):
        data = self.declaration()
        data['capabilities'][name].update(changes)
        return data

    def test_supported_requires_observed_basis_and_evidence(self):
        self.assert_invalid(self.setCap('skill_invocation', status='SUPPORTED', basis='documented'), 'SUPPORTED requires')
        self.assert_invalid(self.setCap('skill_invocation', status='SUPPORTED', basis='observed', evidence=[]), 'SUPPORTED requires')
        self.assert_invalid(self.setCap('skill_install', basis='configuration'), 'SUPPORTED requires')
        self.assert_invalid(self.setCap('skill_install', basis='none'), 'SUPPORTED requires')

    def test_not_qualified_requires_documentation_or_configuration_evidence(self):
        self.assert_invalid(self.setCap('native_approval', basis='observed'), 'NOT_QUALIFIED requires')
        self.assert_invalid(self.setCap('native_approval', basis='none'), 'NOT_QUALIFIED requires')
        self.assert_invalid(self.setCap('native_approval', evidence=[]), 'NOT_QUALIFIED requires')
        self.assert_valid(self.setCap('native_approval', basis='configuration'))

    def test_unknown_requires_no_basis_and_no_evidence(self):
        self.assert_invalid(self.setCap('resume', evidence=['README.md']), 'UNKNOWN requires')
        self.assert_invalid(self.setCap('resume', basis='observed'), 'UNKNOWN requires')
        self.assert_invalid(self.setCap('resume', basis='documented'), 'UNKNOWN requires')

    def test_unsupported_requires_evidence_of_absence(self):
        self.assert_invalid(self.setCap('resume', status='UNSUPPORTED'), 'UNSUPPORTED requires')
        self.assert_invalid(self.setCap('resume', status='UNSUPPORTED', basis='configuration', evidence=['README.md']), 'UNSUPPORTED requires')
        self.assert_valid(self.setCap('resume', status='UNSUPPORTED', basis='documented', evidence=['README.md']))
        self.assert_valid(self.setCap('resume', status='UNSUPPORTED', basis='observed', evidence=['QUALIFICATION.md']))

    def test_invalid_vocabulary_values(self):
        for value in ('supported', 'PASS', 'QUALIFIED', '', None, 7, ['SUPPORTED'], {'a': 1}):
            with self.subTest(status=value):
                self.assert_invalid(self.setCap('resume', status=value), 'invalid status')
        for value in ('guess', '', None, ['none']):
            with self.subTest(basis=value):
                self.assert_invalid(self.setCap('resume', basis=value), 'invalid basis')

    def test_missing_and_unknown_capabilities(self):
        data = self.declaration()
        del data['capabilities']['timeout']
        self.assert_invalid(data, 'missing capability timeout')
        data = self.declaration()
        data['capabilities']['telepathy'] = data['capabilities']['timeout']
        self.assert_invalid(data, 'unknown capability')
        data = self.declaration()
        data['capabilities']['timeout']['extra'] = 1
        self.assert_invalid(data, 'unknown field')
        data = self.declaration()
        del data['capabilities']['timeout']['note']
        self.assert_invalid(data, 'missing field note')

    def test_evidence_must_exist_and_be_unique_and_bounded(self):
        self.assert_invalid(self.setCap('skill_install', evidence=['no/such/file.md']), 'not a contained regular file')
        self.assert_invalid(self.setCap('skill_install', evidence=['README.md', 'README.md']), 'unique')
        self.assert_invalid(self.setCap('skill_install', evidence=['README.md'] * 1 + ['QUALIFICATION.md', 'AGENTS.md', 'scripts/install_skill.py', 'QUALIFICATION_MATRIX.md', '.agents/skills/kuwaken/SKILL.md']), 'at most 5')
        self.assert_invalid(self.setCap('skill_install', evidence='README.md'), 'list')

    def test_instruction_files_agree_with_the_capability(self):
        data = self.declaration()
        data['instruction_files'] = []
        self.assert_invalid(data, 'instruction_files must be non-empty')
        data = json.loads((ROOT / 'adapters/agents/claude-code/provider-adapter.json').read_text(encoding='utf-8'))
        data['instruction_files'] = ['AGENTS.md']
        self.assert_invalid(data, 'instruction_files must be non-empty')


class VersionSchemaAndFixedFields(Project):
    def test_schema_and_provider(self):
        for value in ('ai-sdlc-adapter/2', '', None, 1):
            data = self.declaration()
            data['schema'] = value
            self.assert_invalid(data, 'schema must be')
        for value in ('gemini', 'Copilot', '', None, ['copilot']):
            data = self.declaration()
            data['provider'] = value
            self.assert_invalid(data, 'provider must be one of')

    def test_observed_version_is_numeric_or_null(self):
        for value in ('1.2.3', '1.0', '10.20.30.40', None):
            data = self.declaration()
            data['provider_version']['observed'] = value
            self.assert_valid(data)
        for value in ('v1.2.3', '1', '1.2.3-beta', 'latest', '^1.0.0', '1.2.3 ', '', 5, ['1.2.3'], '1..2'):
            with self.subTest(value=value):
                data = self.declaration()
                data['provider_version']['observed'] = value
                self.assert_invalid(data, 'observed must be null or a numeric version')

    def test_no_compatibility_claim_and_no_authority_and_no_qualification(self):
        for value in ('compatible', 'exact', True, None, ''):
            data = self.declaration()
            data['provider_version']['compatibility_claim'] = value
            self.assert_invalid(data, 'compatibility_claim')
        for value in (True, 'false', 0, None, 'no'):
            data = self.declaration()
            data['execution_authorized'] = value
            self.assert_invalid(data, 'execution_authorized must be false')
        data = self.declaration()
        del data['execution_authorized']
        self.assert_invalid(data, 'missing field execution_authorized')
        for key in ('smoke', 'deep'):
            for value in ('PASS', 'QUALIFIED', 'PARTIAL', 'SUPPORTED', None, False):
                data = self.declaration()
                data['qualification'][key] = value
                self.assert_invalid(data, 'must be NOT_RUN')
        data = self.declaration()
        data['qualification']['unattended'] = 'QUALIFIED'
        self.assert_invalid(data, 'unknown field')

    def test_unknown_and_missing_top_level_fields(self):
        data = self.declaration()
        data['qualified'] = True
        self.assert_invalid(data, 'unknown field')
        for key in list(self.good):
            data = self.declaration()
            del data[key]
            self.assert_invalid(data, 'missing field')

    def test_platforms_limitations_and_skill(self):
        for value in (['plan9'], ['linux', 'linux'], 'linux', [1]):
            data = self.declaration()
            data['platforms_observed'] = value
            self.assert_invalid(data, 'platforms_observed')
        for value in ([], ['x'] * 11, 'text', [1], ['']):
            data = self.declaration()
            data['limitations'] = value
            self.assert_invalid(data)
        data = self.declaration()
        data['skill']['source_path'] = 'README.md'
        self.assert_invalid(data, 'skill.source_path must be')
        (self.project / '.agents/skills/kuwaken/SKILL.md').write_text('')
        self.assert_invalid(self.declaration(), 'is empty')


class HostileInputs(Project):
    def test_duplicate_keys_constants_encoding_size_and_shape(self):
        text = json.dumps(self.good)
        dup = text.replace('"provider": "copilot"', '"provider": "copilot", "provider": "codex"', 1)
        self.assertNotEqual(dup, text)
        cases = {'duplicate keys': dup, 'NaN': text[:-1] + ', "x": NaN}', 'Infinity': text[:-1] + ', "x": Infinity}',
                 'empty': '', 'list': '[1]', 'string': '"x"', 'truncated': text[: len(text) // 2],
                 'nesting': '{"a":' * 4000 + '1' + '}' * 4000, 'trailing garbage': text + ' x'}
        for label, content in cases.items():
            with self.subTest(case=label):
                report = self.check(content)
                self.assertEqual(report['state'], 'INVALID')
                self.assertTrue(report['errors'])
        path = self.project / 'binary.json'
        path.write_bytes(b'\xff\xfe\x00{')
        report, _ = adapters.validate_declaration(path, self.project, self.vocab)
        self.assertEqual(report['state'], 'INVALID')

    def test_oversized_files_are_rejected(self):
        padded = json.dumps(self.good)[:-1] + ',"pad": "' + 'a' * 70000 + '"}'
        report = self.check(padded)
        self.assertEqual(report['state'], 'INVALID')
        self.assertIn('larger than', report['errors'][0])
        data = self.declaration()
        data['capabilities']['resume']['note'] = 'n' * 241
        self.assert_invalid(data, 'note')
        data = self.declaration()
        data['limitations'] = ['l' * 401]
        self.assert_invalid(data)

    def test_deeply_nested_values_are_bounded(self):
        data = self.declaration()
        deep = 'x'
        for _ in range(20):
            deep = {'a': deep}
        data['limitations'] = [deep]
        self.assert_invalid(data, 'nested too deeply')

    def test_unsafe_unicode_is_rejected_everywhere_and_never_echoed(self):
        places = (('limitations', 0), ('note', None), ('evidence', None), ('provider', None), ('field name', None))
        for char in UNSAFE + ('\ud800',):
            for where, _ in places:
                with self.subTest(char=hex(ord(char)), where=where):
                    data = self.declaration()
                    value = 'a%sb' % char
                    if where == 'limitations':
                        data['limitations'] = [value]
                    elif where == 'note':
                        data['capabilities']['resume']['note'] = value
                    elif where == 'evidence':
                        data['capabilities']['skill_install']['evidence'] = [value]
                    elif where == 'provider':
                        data['provider'] = value
                    else:
                        data['capabilities'][value] = data['capabilities']['resume']
                    report = self.check(json.dumps(data))
                    self.assertEqual(report['state'], 'INVALID')
                    for error in report['errors']:
                        self.assertTrue(error.isascii(), error)
                        self.assertNotIn(char, error)

    def test_safe_unicode_text_is_accepted(self):
        data = self.declaration()
        data['capabilities']['resume']['note'] = 'Nota con acentos: caf\u00e9, \u65e5\u672c\u8a9e, \U0001f642'
        data['limitations'] = ['Limitaci\u00f3n con espacios normales y \u00fcn\u00efcode.']
        self.assert_valid(json.dumps(data, ensure_ascii=False))

    def test_non_ascii_space_variants_are_rejected(self):
        for char in ('\u00a0', '\u2003', '\u202f', '\u3000', '\u1680', '\u205f'):
            data = self.declaration()
            data['limitations'] = ['a%sb' % char]
            self.assert_invalid(json.dumps(data))


class PathContainment(Project):
    def test_unsafe_evidence_and_instruction_paths(self):
        bad = ['../README.md', 'a/../README.md', '/etc/passwd', '/tmp/x', 'README.md/', './README.md', 'a//b', '*', 'docs/*.md',
               'back\\slash', 'C:\\x', 'C:/x', '~/x', '$HOME/x', 'a/./b', '', '.', '..', 'x' * 300, 'weird[1].md', 'a{b}.md']
        for ref in bad:
            with self.subTest(ref=ref):
                data = self.declaration()
                data['capabilities']['skill_install']['evidence'] = [ref]
                self.assert_invalid(data, 'not a contained regular file')
                data = self.declaration()
                data['instruction_files'] = [ref]
                self.assert_invalid(data, 'instruction_files')

    def test_existing_files_with_glob_or_special_names_are_still_refused(self):
        names = ('weird[1].md', 'a{b}.md', 'star*.md', 'what?.md', '~tilde.md', '$dollar.md', 'back\\slash.md', 'colon:name.md')
        for name in names:
            try:
                (self.project / name).write_text('present\n')
            except OSError:
                continue
            with self.subTest(name=name):
                self.assertTrue((self.project / name).is_file())
                data = self.declaration()
                data['capabilities']['skill_install']['evidence'] = [name]
                self.assert_invalid(data, 'not a contained regular file')

    def test_directories_and_missing_files_are_not_evidence(self):
        for ref in ('scripts', 'adapters/agents', 'nothing.md'):
            data = self.declaration()
            data['capabilities']['skill_install']['evidence'] = [ref]
            self.assert_invalid(data, 'not a contained regular file')

    def test_symlinked_evidence_and_parent_directories_are_rejected(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'secret.md').write_text('CANARY-SECRET-5c1d\n')
        try:
            os.symlink(outside / 'secret.md', self.project / 'linked.md')
            os.symlink(outside, self.project / 'linkdir', target_is_directory=True)
            os.symlink(self.project / 'README.md', self.project / 'inside-link.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        try:
            os.symlink(self.project / 'adapters', self.project / 'alias', target_is_directory=True)  # stays inside the project
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        for ref in ('linked.md', 'linkdir/secret.md', 'inside-link.md', 'alias/agents/codex/README.md'):
            with self.subTest(ref=ref):
                data = self.declaration()
                data['capabilities']['skill_install']['evidence'] = [ref]
                report = self.assert_invalid(data, 'not a contained regular file')
                self.assertNotIn('CANARY', json.dumps(report))

    def test_symlinked_declaration_files_are_rejected(self):
        real = self.write(self.good, 'real.json')
        outside = self.base / 'outside.json'
        outside.write_text(json.dumps(self.good))
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'd.json').write_text(json.dumps(self.good))
        try:
            os.symlink(real, self.project / 'link.json')
            os.symlink(outside, self.base / 'outlink.json')
            os.symlink(elsewhere, self.project / 'sub', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        for config in (self.project / 'link.json', self.base / 'outlink.json', self.project / 'sub' / 'd.json'):
            with self.subTest(config=config.name):
                report, data = adapters.validate_declaration(config, self.project, self.vocab)
                self.assertEqual(report['state'], 'INVALID')
                self.assertIsNone(data)

    def test_project_and_config_outside_each_other_work_and_missing_files_fail(self):
        outside = self.base / 'outside.json'
        outside.write_text(json.dumps(self.good))
        report, _ = adapters.validate_declaration(outside, self.project, self.vocab)
        self.assertEqual(report['errors'], [])
        report, _ = adapters.validate_declaration(self.base / 'missing.json', self.project, self.vocab)
        self.assertEqual(report['state'], 'INVALID')
        empty = self.base / 'empty-project'
        empty.mkdir()
        report, _ = adapters.validate_declaration(outside, empty, self.vocab)
        self.assertEqual(report['state'], 'INVALID')
        self.assertTrue(any('instruction_files' in e or 'skill.source_path' in e or 'evidence' in e for e in report['errors']))


class VocabularyTamper(unittest.TestCase):
    def framework_copy(self, mutate=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        shutil.copytree(ROOT / 'adapters', base / 'adapters', ignore=shutil.ignore_patterns('godot', '__pycache__'))
        for rel in NEEDED:
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy2(ROOT / rel, target)
        if mutate:
            mutate(base)
        return base

    def run_main(self, base, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(adapters, 'ROOT', base), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = adapters.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_untampered_copy_validates(self):
        code, out, _ = self.run_main(self.framework_copy(), 'validate')
        self.assertEqual(code, 0, out)

    def test_missing_or_malformed_schema_blocks_everything(self):
        def drop_schema(base):
            (base / 'adapters/adapter-contract.schema.json').unlink()

        def break_vocab(base):
            path = base / 'adapters/adapter-contract.schema.json'
            data = json.loads(path.read_text())
            data['x-vocabulary']['capabilities'].append('resume')
            path.write_text(json.dumps(data))

        def wrong_id(base):
            path = base / 'adapters/adapter-contract.schema.json'
            data = json.loads(path.read_text())
            data['$id'] = 'ai-sdlc-adapter/9'
            path.write_text(json.dumps(data))

        def extra_key(base):
            path = base / 'adapters/adapter-contract.schema.json'
            data = json.loads(path.read_text())
            data['x-vocabulary']['extra'] = ['x']
            path.write_text(json.dumps(data))

        for mutate in (drop_schema, break_vocab, wrong_id, extra_key):
            with self.subTest(mutate=mutate.__name__):
                for command in ('list', 'validate', 'matrix'):
                    code, out, err = self.run_main(self.framework_copy(mutate), command)
                    self.assertEqual(code, 2)
                    self.assertIn('BLOCKED', err)
                    self.assertEqual(out, '')

    def test_provider_must_match_its_directory(self):
        def swap(base):
            path = base / 'adapters/agents/codex/provider-adapter.json'
            data = json.loads(path.read_text())
            data['provider'] = 'copilot'
            path.write_text(json.dumps(data))

        code, out, _ = self.run_main(self.framework_copy(swap), 'validate')
        self.assertEqual(code, 2)
        self.assertIn('does not match its directory', out)
        code, out, err = self.run_main(self.framework_copy(swap), 'matrix')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('codex', err)

    def test_missing_declaration_blocks_matrix(self):
        def drop(base):
            (base / 'adapters/agents/claude-code/provider-adapter.json').unlink()

        code, out, err = self.run_main(self.framework_copy(drop), 'matrix')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('claude-code', err)


class MatrixAndCli(unittest.TestCase):
    def test_matrix_text_and_json_are_deterministic_and_match_the_classification(self):
        first = run_cli('adapter', 'matrix')
        with tempfile.TemporaryDirectory() as elsewhere:
            second = run_cli('adapter', 'matrix', cwd=elsewhere)
        self.assertEqual(first, second)
        self.assertEqual(first[0], 0)
        self.assertEqual(first[2], '')
        self.assertTrue(first[1].isascii())
        lines = first[1].splitlines()
        self.assertEqual(lines[0], 'AI-SDLC Lite provider adapter matrix (ai-sdlc-adapter/1)')
        self.assertEqual(lines[1].split(), ['capability', *PROVIDERS])
        for name, line in zip(CAPABILITIES, lines[2:2 + len(CAPABILITIES)]):
            self.assertEqual(line.split(), [name, *(EXPECTED[p][name] for p in PROVIDERS)])
        self.assertIn('observed version', lines[2 + len(CAPABILITIES)])
        self.assertIn('never authorizes execution', first[1])
        raw = run_cli('adapter', 'matrix', '--json')
        self.assertEqual(raw, run_cli('adapter', 'matrix', '--json'))
        document = json.loads(raw[1])
        self.assertEqual(list(document['providers']), list(PROVIDERS))
        self.assertEqual(document['capabilities'], list(CAPABILITIES))
        for provider in PROVIDERS:
            self.assertEqual(document['providers'][provider]['capabilities'], EXPECTED[provider])
            self.assertEqual(document['providers'][provider]['qualification'], {'smoke': 'NOT_RUN', 'deep': 'NOT_RUN'})
        self.assertIs(document['execution_authorized'], False)
        self.assertIs(document['version_probed'], False)
        self.assertEqual(document['providers']['claude-code']['observed_version'], '2.1.333')

    def test_list_and_validate_succeed_from_anywhere(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            for args in (('adapter', 'list'), ('adapter', 'validate')):
                from_root, anywhere = run_cli(*args, cwd=ROOT), run_cli(*args, cwd=elsewhere)
                self.assertEqual(from_root, anywhere)
                self.assertEqual(from_root[0], 0, from_root)
                self.assertIn('RESULT: VALID', from_root[1])
                self.assertIn('no provider was executed or probed', from_root[1])
        out = run_cli('adapter', 'list')[1]
        self.assertIn('claude-code: ADAPTER_DECLARATION_VALID; observed version 2.1.333', out)
        self.assertIn('copilot: ADAPTER_DECLARATION_VALID; observed version 1.0.117', out)
        self.assertIn('codex: ADAPTER_DECLARATION_VALID; observed version 0.172.0', out)
        self.assertIn('agy: ADAPTER_DECLARATION_VALID; observed version 1.5.22', out)

    def test_validate_a_single_config(self):
        good = ROOT / 'adapters/agents/copilot/provider-adapter.json'
        code, out, err = run_cli('adapter', 'validate', '--config', str(good), '--project', str(ROOT))
        self.assertEqual((code, err), (0, ''))
        self.assertIn('copilot: ADAPTER_DECLARATION_VALID', out)
        code, out, _ = run_cli('adapter', 'validate', '--project', str(ROOT), '--config', str(good))
        self.assertEqual(code, 0)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.json'
            bad.write_text('{"schema": "ai-sdlc-adapter/1", "provider": "copilot", "execution_authorized": true}')
            code, out, err = run_cli('adapter', 'validate', '--config', str(bad), '--project', str(ROOT))
            self.assertEqual((code, err), (2, ''))
            self.assertIn('RESULT: INVALID', out)
            self.assertIn('execution_authorized must be false', out)

    def test_usage_errors_exit_2_and_never_echo_arguments(self):
        for args in ((), ('adapter',), ('adapter', 'frobnicate'), ('adapter', 'list', 'extra'), ('adapter', 'matrix', '--yaml'),
                     ('adapter', 'validate', '--config', 'x'), ('adapter', 'validate', '--project', 'x'),
                     ('adapter', 'validate', '--config', 'a', '--config', 'b', '--project', 'c'), ('adapter', 'validate', 'x')):
            with self.subTest(args=args):
                self.assertEqual(run_cli(*args)[0], 2)
        for hostile in ('bad\x1b[31m', 'x\u202ey', 'z\u009b0m'):
            code, out, err = run_cli('adapter', hostile)
            self.assertEqual((code, out), (2, ''))
            self.assertTrue(err.isascii() or all(c not in err for c in UNSAFE), err)
            self.assertFalse(any(c in err for c in ('\x1b', '\u202e', '\u009b')))
            code, out, err = run_cli('adapter', 'validate', '--config', hostile + '.json', '--project', str(ROOT))
            self.assertEqual(code, 2)
            self.assertFalse(any(c in out + err for c in ('\x1b', '\u202e', '\u009b')))
        self.assertEqual(run_cli('adapter', '--help')[0], 0)
        self.assertIn('adapter', run_cli('--help')[1])

    def test_unsafe_declaration_content_never_reaches_the_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads((ROOT / 'adapters/agents/copilot/provider-adapter.json').read_text(encoding='utf-8'))
            data['capabilities']['resume']['note'] = 'x\x1b[31mred\u202e'
            data['capabilities']['bad\x1b[2Jname'] = data['capabilities']['resume']
            data['limitations'] = ['a\u009b0m']
            data['extra\u2028field'] = 1
            path = Path(tmp) / 'hostile.json'
            path.write_text(json.dumps(data))
            code, out, err = run_cli('adapter', 'validate', '--config', str(path), '--project', str(ROOT))
        self.assertEqual(code, 2)
        for char in UNSAFE + ('\ud800',):
            self.assertNotIn(char, out + err)
        self.assertIn('\\x1b', out)  # shown escaped

    def test_existing_commands_are_unchanged(self):
        direct = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/verify_scope.py'), 'codes'], capture_output=True, env=cli_env())
        via = run_cli('codes')
        self.assertEqual((via[0], via[1]), (direct.returncode, direct.stdout.decode()))
        self.assertEqual(run_cli('doctor')[0], 0)
        self.assertEqual(run_cli('status')[0], 0)
        code, out, err = run_cli('frobnicate')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('unknown command', err)
        self.assertEqual(run_cli()[0], 2)
        for command in ('verify', 'baseline', 'seal'):
            self.assertEqual(run_cli(command)[0], 2)


class ReadOnlyAndNoExecution(unittest.TestCase):
    def test_commands_write_nothing_and_spawn_nothing(self):
        def forbidden(*_args, **_kwargs):
            raise AssertionError('a subprocess, shell or network operation was attempted')

        before = tree_digest(ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'c.json'
            config.write_text((ROOT / 'adapters/agents/codex/provider-adapter.json').read_text(encoding='utf-8'))
            empty_before = tree_digest(tmp)
            with mock.patch.object(subprocess, 'run', forbidden), mock.patch.object(subprocess, 'Popen', forbidden), \
                    mock.patch.object(os, 'system', forbidden), mock.patch.object(os, 'popen', forbidden), \
                    mock.patch.object(socket.socket, 'connect', forbidden), mock.patch.object(socket, 'create_connection', forbidden):
                for args in (['list'], ['validate'], ['matrix'], ['matrix', '--json'],
                             ['validate', '--config', str(config), '--project', str(ROOT)], ['validate', '--bogus'], ['nope']):
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = adapters.main(args)
                    self.assertIn(code, (0, 2), args)
            self.assertEqual(tree_digest(tmp), empty_before)
        self.assertEqual(tree_digest(ROOT), before)

    def test_no_provider_or_credential_or_config_access_in_the_source(self):
        source = (ROOT / 'kuwaken' / 'adapters.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports, attrs = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imports.add((node.module or '').split('.')[0])
            elif isinstance(node, ast.Attribute):
                attrs.add(node.attr)
            elif isinstance(node, ast.Name):
                attrs.add(node.id)
        self.assertEqual(imports - {'json', 'os', 're', 'stat', 'sys', 'unicodedata', 'pathlib'}, set())
        for banned in ('subprocess', 'Popen', 'system', 'popen', 'environ', 'getenv', 'expanduser', 'which', 'connect',
                       'urlopen', 'socket', 'write_text', 'write_bytes', 'mkdir', 'unlink', 'rmdir', 'rename', 'replace', 'remove'):
            self.assertNotIn(banned, attrs, banned)
        for forbidden_open in ("'w'", '"w"', "'a'", '"a"', "'wb'", "'x'"):
            self.assertNotIn('open(' + forbidden_open, source)

    def test_python_39_syntax_and_standard_library_only(self):
        for name in ('adapters.py', 'cli.py'):
            path = ROOT / 'kuwaken' / name
            ast.parse(path.read_text(encoding='utf-8'), feature_version=(3, 9))
        for rel in ('tests/test_adapter_contract.py',):
            ast.parse((ROOT / rel).read_text(encoding='utf-8'), feature_version=(3, 9))

    def test_display_rules_match_the_cli_implementation(self):
        from kuwaken import cli
        samples = ['plain', 'with space', 'caf\u00e9', '\u65e5\u672c\u8a9e', '\U0001f642', 'e\u0301'] + ['a%sb' % c for c in UNSAFE]
        samples += ['a\x00b', 'a\x7fb', 'a\ud800b', 'a\u2028b', 'a\u2029b', 'a\u200bb', 'a\u0085b', '']
        for text in samples:
            self.assertEqual(adapters._display_safe(text), cli._display_safe(text), repr(text))

    def test_hostile_project_content_is_never_executed(self):
        marker = Path(tempfile.mkdtemp()) / 'EXECUTED'
        self.addCleanup(shutil.rmtree, str(marker.parent), True)
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for rel in NEEDED:
                target = project / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, target)
            (project / '.git').mkdir()
            (project / '.git' / 'config').write_text('[core]\n\tfsmonitor = touch %s\n' % marker)
            script = project / 'hook.sh'
            script.write_text('#!/bin/sh\ntouch %s\n' % marker)
            script.chmod(0o755)
            config = project / 'adapters' / 'agents' / 'copilot' / 'provider-adapter.json'
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text((ROOT / 'adapters/agents/copilot/provider-adapter.json').read_text(encoding='utf-8'))
            code, out, _ = run_cli('adapter', 'validate', '--config', str(config), '--project', str(project))
        self.assertEqual(code, 0, out)
        self.assertFalse(marker.exists())


class LauncherDeclarationParity(unittest.TestCase):
    def test_every_launcher_has_a_valid_declaration_and_install_target(self):
        from kuwaken.initializer import NATIVE_LAUNCHERS, _installer

        targets = _installer().SKILL_TARGETS
        providers = [provider for provider, _ in NATIVE_LAUNCHERS.values()]
        declared = sorted(path.parent.name for path in (ROOT / 'adapters' / 'agents').glob('*/provider-adapter.json'))
        self.assertEqual(sorted(providers), declared)
        self.assertEqual(sorted(providers), sorted(PROVIDERS))
        for launcher, (provider, target) in NATIVE_LAUNCHERS.items():
            report, data = adapters.validate_declaration(ROOT / adapters.default_declaration(provider))
            self.assertIsNotNone(data, (launcher, report))
            self.assertEqual(data['provider'], provider)
            self.assertIn(target, targets)
            self.assertEqual(target, 'claude-code' if provider == 'claude-code' else 'agents')


class ProviderProfileAndLauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.name', 'Test User'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.email', 'test@example.com'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'remote', 'add', 'origin', 'https://github.com/org/repo.git'], check=True)
        (self.repo / 'AGENTS.md').write_text('Use the repository instructions.\n', encoding='utf-8')
        (self.repo / '.agents/skills/kuwaken').mkdir(parents=True)
        (self.repo / '.agents/skills/kuwaken/SKILL.md').write_text('Use the KUWAKEN skill.\n', encoding='utf-8')
        (self.repo / 'a.txt').write_text('hello\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'AGENTS.md', '.agents/skills/kuwaken/SKILL.md', 'a.txt'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-q', '-m', 'init'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'checkout', '-q', '-b', 'feat/profile'], check=True)
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o700)
        self.evidence = self.base / 'evidence'
        self.evidence.mkdir(mode=0o700)
        self.fake_bin = self.base / 'bin'
        self.fake_bin.mkdir(mode=0o700)
        self.kuwaken_bin = self.fake_bin / 'kw'
        self.kuwaken_bin.write_text('#!/bin/sh\n', encoding='utf-8')
        self.kuwaken_bin.chmod(0o755)

    def _capture_grant(self, mission_dir=None, hours=72):
        from kuwaken import mission_run
        stdin = io.StringIO('YES\n')
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}), \
                mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(io.StringIO()):
            return mission_run.grant(
                self.repo, mission_dir, 'Bounded task', ['a.txt'], ['ci-gate'],
                base='master', approver='Owner', hours=hours, attempts=2)

    def _run_cli_inproc(self, argv, tty=True, which_map=None, run_result=None, run_side_effect=None):
        from kuwaken import cli
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO()
        wmap = which_map if which_map is not None else {'copilot': '/usr/bin/copilot', 'kw': str(self.kuwaken_bin)}
        completed = run_result if run_result is not None else subprocess.CompletedProcess([], 0)
        run_mock = mock.MagicMock(return_value=completed, side_effect=run_side_effect)
        real_run, git = subprocess.run, shutil.which('git')

        def dispatch(command, *args, **kwargs):  # the grant's checkout binding reads git for every provider
            return (real_run if str(command[0]) == git else run_mock)(command, *args, **kwargs)

        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}), \
                mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=tty), \
                mock.patch.object(out, 'isatty', return_value=tty), \
                mock.patch.object(cli.shutil, 'which', side_effect=lambda name, **kw: git if name == 'git' else wmap.get(name)), \
                mock.patch.object(cli, '_resolve_kuwaken_bin', return_value=str(self.kuwaken_bin)), \
                mock.patch.object(cli.subprocess, 'run', dispatch), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue(), run_mock

    def test_derive_profile_observe_and_implement_invariants(self):
        profile, err = adapters.derive_profile('copilot', self.repo, mode='observe', evidence_dir=self.evidence)
        self.assertIsNone(err)
        self.assertEqual((profile['provider'], profile['mode'], profile['assurance']), ('copilot', 'observe', 'POLICY_ONLY'))
        self.assertEqual(profile['context']['availability'], 'OBSERVED')
        self.assertEqual(profile['context']['native_discovery'], 'NOT_QUALIFIED')
        self.assertEqual(profile['context']['instruction_consumption'], 'NOT_QUALIFIED')
        self.assertFalse(any(a.startswith('write(') for a in profile['args']))
        self.assertFalse(any(a.startswith('--allow-all') or a == '--yolo' for a in profile['args']))
        self.assertIn('shell(git push:*)', profile['args'])
        self.assertFalse(profile['allow_kuwaken'])

        # implement without verified grant_sha256 is refused
        bad, err = adapters.derive_profile('copilot', self.repo, mode='implement', allowed_paths=['a.txt'])
        self.assertIsNone(bad)
        self.assertIn('grant_sha256', err)

        # unsupported provider and unsafe paths are refused
        self.assertEqual(adapters.derive_profile('codex', self.repo)[0]['args'], [])
        self.assertIsNotNone(adapters.derive_profile('copilot', self.repo, mode='implement',
                                                     allowed_paths=['../escape.txt'], grant_sha256='a' * 64)[1])

        # opt-in allow_kuwaken adds bin dir + shell(<bin>:*) and classifies POLICY_ONLY
        opt, err = adapters.derive_profile('copilot', self.repo, mode='observe',
                                           kuwaken_bin=str(self.kuwaken_bin), allow_kuwaken=True)
        self.assertIsNone(err)
        self.assertIn(str(self.fake_bin), opt['args'])
        self.assertIn('shell(%s:*)' % self.kuwaken_bin, opt['args'])
        self.assertTrue(any('POLICY_ONLY' in note and 'kw' in note for note in opt['limitations']))

    def test_copilot_context_is_required_without_changing_native_permission_args(self):
        agents_path = self.repo / 'AGENTS.md'
        skill_path = self.repo / '.agents/skills/kuwaken/SKILL.md'
        expected, err = adapters.derive_profile('copilot', self.repo, mode='observe', evidence_dir=self.evidence)
        self.assertIsNone(err)
        self.assertEqual(expected['context']['paths'], [str(agents_path), str(skill_path)])

        def assert_launch_blocked(expected_code):
            profile, derive_err = adapters.derive_profile('copilot', self.repo, mode='observe', evidence_dir=self.evidence)
            self.assertIsNone(profile)
            self.assertIn(expected_code, derive_err)
            code, _, cli_err, run_mock = self._run_cli_inproc(
                ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)], tty=True)
            self.assertEqual(code, 2)
            self.assertIn(expected_code, cli_err)
            run_mock.assert_not_called()

        # Missing AGENTS.md or SKILL.md blocks launch
        agents_path.unlink()
        assert_launch_blocked('COPILOT_CONTEXT_UNAVAILABLE')
        agents_path.write_text('Use the repository instructions.\n', encoding='utf-8')

        skill_path.unlink()
        assert_launch_blocked('COPILOT_CONTEXT_UNAVAILABLE')
        skill_path.write_text('Use the KUWAKEN skill.\n', encoding='utf-8')

        # Empty, whitespace-only, and non-UTF-8 context files are rejected
        for bad_content in (b'', b'   \n\t\n', b'\xff\xfe\x00'):
            skill_path.write_bytes(bad_content)
            assert_launch_blocked('COPILOT_CONTEXT_INVALID')
        skill_path.write_text('Use the KUWAKEN skill.\n', encoding='utf-8')

        # Unreadable context file is rejected before launch
        if os.name == 'posix' and hasattr(os, 'geteuid') and os.geteuid() != 0:
            agents_path.chmod(0o000)
            try:
                assert_launch_blocked('COPILOT_CONTEXT_UNAVAILABLE')
            finally:
                agents_path.chmod(0o644)

        # Symlinked context file and symlinked parent directory escaping repository are rejected
        external_file = self.base / 'external-agents.md'
        external_file.write_text('External instructions.\n', encoding='utf-8')
        agents_path.unlink()
        agents_path.symlink_to(external_file)
        assert_launch_blocked('COPILOT_CONTEXT_UNAVAILABLE')
        agents_path.unlink()
        agents_path.write_text('Use the repository instructions.\n', encoding='utf-8')

        external_agents_dir = self.base / 'external-agents'
        (external_agents_dir / 'skills/kuwaken').mkdir(parents=True)
        (external_agents_dir / 'skills/kuwaken/SKILL.md').write_text('External skill.\n', encoding='utf-8')
        shutil.rmtree(self.repo / '.agents')
        (self.repo / '.agents').symlink_to(external_agents_dir)
        assert_launch_blocked('COPILOT_CONTEXT_UNAVAILABLE')
        (self.repo / '.agents').unlink()
        skill_path.parent.mkdir(parents=True)
        skill_path.write_text('Use the KUWAKEN skill.\n', encoding='utf-8')

        # Restored valid repository-local context preserves native permission arguments
        actual, err = adapters.derive_profile('copilot', self.repo, mode='observe', evidence_dir=self.evidence)
        self.assertIsNone(err)
        self.assertEqual(actual['args'], expected['args'])

        # Missing context also blocks implement mode with an active persisted grant
        self._capture_grant()
        agents_path.unlink()
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)], tty=True)
        self.assertEqual(code, 2)
        self.assertIn('COPILOT_CONTEXT_UNAVAILABLE', err)
        run_mock.assert_not_called()

    def test_copilot_guided_evidence_write_is_narrow_and_preserves_deny_rules(self):
        mission_dir = self.base / 'mission'
        mission_dir.mkdir(mode=0o700)
        worker_dir = mission_dir / 'worker'
        worker_dir.mkdir(mode=0o700)
        profile, err = adapters.derive_profile(
            'copilot', self.repo, mode='implement', allowed_paths=['a.txt'], grant_sha256='a' * 64,
            evidence_dir=worker_dir, mission_dir=mission_dir, no_auto_update=True, guided_evidence_write=True)
        self.assertIsNone(err)
        self.assertIn('write(%s)' % (self.repo / 'a.txt'), profile['args'])
        self.assertIn('write(%s)' % (worker_dir / 'result.json'), profile['args'])
        self.assertIn('write(%s)' % (worker_dir / 'verification.log'), profile['args'])
        self.assertFalse(any(a.startswith('write(') and '*' in a for a in profile['args']))
        self.assertNotIn('write(%s)' % worker_dir, profile['args'])
        self.assertNotIn('write(%s)' % (worker_dir / 'copilot-usage.json'), profile['args'])
        self.assertNotIn('write(%s)' % mission_dir, profile['args'])
        self.assertFalse(any(a.startswith('--allow-all') or a == '--yolo' for a in profile['args']))
        for denied in ('shell(git push:*)', 'shell(git commit:*)', 'shell(gh pr:*)', 'shell(copilot:*)'):
            self.assertIn(denied, profile['args'])

        # Rejects wrong evidence dir, observe mode, or symlinked worker targets
        self.assertIsNotNone(adapters.derive_profile(
            'copilot', self.repo, mode='implement', allowed_paths=['a.txt'], grant_sha256='a' * 64,
            evidence_dir=self.evidence, mission_dir=mission_dir, guided_evidence_write=True)[1])
        self.assertIsNotNone(adapters.derive_profile(
            'copilot', self.repo, mode='observe', evidence_dir=worker_dir,
            mission_dir=mission_dir, guided_evidence_write=True)[1])
        (worker_dir / 'verification.log').symlink_to(self.repo / 'a.txt')
        self.assertIsNotNone(adapters.derive_profile(
            'copilot', self.repo, mode='implement', allowed_paths=['a.txt'], grant_sha256='a' * 64,
            evidence_dir=worker_dir, mission_dir=mission_dir, guided_evidence_write=True)[1])
        (worker_dir / 'verification.log').unlink()
        (worker_dir / 'result.json').symlink_to(self.repo / 'a.txt')
        self.assertIsNotNone(adapters.derive_profile(
            'copilot', self.repo, mode='implement', allowed_paths=['a.txt'], grant_sha256='a' * 64,
            evidence_dir=worker_dir, mission_dir=mission_dir, guided_evidence_write=True)[1])

    def test_codex_native_policy_matches_exact_grant_paths(self):
        profile, error = adapters.derive_profile('codex', self.repo, mode='implement',
                                                 allowed_paths=['a.txt'], grant_sha256='a' * 64,
                                                 mission_dir=self.state, evidence_dir=self.evidence)
        self.assertIsNone(error)
        filesystem = {':minimal': 'read', str(self.repo): 'read',
                      str(self.repo / 'a.txt'): 'write', str(self.evidence): 'write'}
        filesystem['glob_scan_max_depth'] = None
        policy = {'filesystem': filesystem, 'network': {'enabled': False, 'domains': None},
                  'extends': None, 'workspace_roots': None, 'credentials': None}
        config = {'default_permissions': 'bounded', 'permissions': {'bounded': policy},
                  'sandbox_mode': None, 'approval_policy': 'on-request'}
        self.assertIsNone(adapters.codex_policy(profile, config, None))
        for changed in ({'sandbox_mode': 'workspace-write'}, {'approval_policy': 'on-failure'},
                        {'default_permissions': ':workspace'}, {'workspace_roots': ['/tmp']},
                        {'default_permissions': None}):
            self.assertIsNotNone(adapters.codex_policy(profile, dict(config, **changed), None), changed)
        for root in (self.repo, self.repo / '.git', self.state, self.base):
            with mock.patch.dict(filesystem, {str(root): 'write'}):
                self.assertIn('exceeds the grant', adapters.codex_policy(profile, config, None))
        with mock.patch.dict(policy, {'extends': ':workspace'}):
            self.assertIsNotNone(adapters.codex_policy(profile, config, None))
        self.assertIsNotNone(adapters.codex_policy(profile, config, {}))

    def test_codex_launcher_preserves_effective_policy_and_blocks_unclassified_policy(self):
        commands = ['codex', '--repo', str(self.repo), '--mode', 'observe']
        native = {'codex': '/usr/bin/codex', 'kw': str(self.kuwaken_bin)}
        credentials = dict.fromkeys(
            ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN',
             'OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_ACCESS_TOKEN'), 'fixture-token')
        for version in ('0.174.0', '0.178.0'):
            with self.subTest(version=version), mock.patch.dict(os.environ, credentials), \
                    mock.patch('kuwaken.mission_run._codex_config', return_value=(
                        {'default_permissions': ':read-only', 'approval_policy': 'never'}, None, version)) as inspect:
                code, _, error, run_mock = self._run_cli_inproc(commands, which_map=native)
                self.assertEqual(code, 0, error)
                inspect.assert_called_once()
                run_mock.assert_called_once()
                self.assertEqual(run_mock.call_args.args[0], ['/usr/bin/codex'])
                self.assertEqual(run_mock.call_args.kwargs['env']['KUWAKEN_PROVIDER'], 'codex')
                self.assertTrue(credentials.keys().isdisjoint(inspect.call_args.args[2]))
                self.assertTrue(credentials.keys().isdisjoint(run_mock.call_args.kwargs['env']))
                self.assertIn('version=' + version, error)
                self.assertIn('POLICY_ONLY', error)
                self.assertIn('UNKNOWN', error)
        with mock.patch('kuwaken.mission_run._codex_config', return_value=(
                {'default_permissions': ':workspace', 'approval_policy': 'never'}, None, '0.178.0')):
            code, _, error, run_mock = self._run_cli_inproc(commands, which_map=native)
            self.assertEqual(code, 2)
            self.assertIn('requires an effective native read-only policy', error)
            self.assertNotIn('version=', error)
            run_mock.assert_not_called()
        with mock.patch('kuwaken.mission_run._codex_config', side_effect=ValueError('invalid reply')):
            code, _, error, run_mock = self._run_cli_inproc(commands, which_map=native)
            self.assertEqual(code, 2)
            self.assertIn('native Codex policy UNKNOWN', error)
            self.assertNotIn('version=', error)
            run_mock.assert_not_called()

    def test_codex_launches_one_worker_after_rechecking_bound_grant(self):
        captured, directory = self._capture_grant()
        real_git = subprocess.run
        mapping = {'codex': '/usr/bin/codex', 'kuwaken': str(self.kuwaken_bin), 'git': shutil.which('git')}
        model = mock.Mock(return_value=subprocess.CompletedProcess([], 0))

        def dispatch(argv, **options):
            return model(argv, **options) if argv[0] == mapping['codex'] else real_git(argv, **options)

        config = {'default_permissions': 'bounded', 'approval_policy': 'never',
                  'permissions': {'bounded': {'filesystem': {':minimal': 'read',
                                                           str(self.repo / 'a.txt'): 'write'}}}}
        args = ['codex', '--repo', str(self.repo), '--mission', str(directory), '--mode', 'implement']
        with mock.patch('kuwaken.mission_run._codex_config', return_value=(config, None, '0.178.0')) as inspect:
            code, _, error, _ = self._run_cli_inproc(args, which_map=mapping, run_side_effect=dispatch)
            self.assertEqual(code, 0, error)
            inspect.assert_called_once()
            model.assert_called_once()
            self.assertEqual(model.call_args.args[0], [mapping['codex']])
            self.assertEqual(model.call_args.kwargs['env']['KUWAKEN_GRANT_SHA256'], captured['digest'])

    def test_codex_implementation_rejects_expired_or_rebound_grant_before_native_probe(self):
        from kuwaken import mission_run
        self._capture_grant()
        real_git = subprocess.run
        mapping = {'codex': '/usr/bin/codex', 'kuwaken': str(self.kuwaken_bin), 'git': shutil.which('git')}

        def git_only(argv, **options):
            self.assertEqual(argv[0], mapping['git'])
            return real_git(argv, **options)

        args = ['codex', '--repo', str(self.repo), '--mode', 'implement']
        with mock.patch('kuwaken.mission_run._codex_config') as inspect:
            with mock.patch('kuwaken.mission.Mission._live',
                            side_effect=mission_run.d.Rejected('GRANT_EXPIRED')):
                code, _, error, _ = self._run_cli_inproc(args, which_map=mapping, run_side_effect=git_only)
                self.assertEqual(code, 2)
                self.assertIn('GRANT_EXPIRED', error)
            subprocess.run(['git', '-C', str(self.repo), 'remote', 'set-url', 'origin',
                            'https://github.com/org/different.git'], check=True)
            code, _, error, _ = self._run_cli_inproc(args, which_map=mapping, run_side_effect=git_only)
            self.assertEqual(code, 2)
            self.assertIn('GRANT_REPOSITORY_MISMATCH', error)
            inspect.assert_not_called()

    def test_adapter_profile_distinguishes_absent_valid_and_invalid_grants(self):
        # Absent grant -> defaults to observe (zero write rules); --mode implement fails closed
        code, out, err, run_mock = self._run_cli_inproc(
            ['adapter', 'profile', '--provider', 'copilot', '--repo', str(self.repo), '--format', 'json'], tty=False)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual((data['mode'], data['grant_sha256']), ('observe', None))
        self.assertFalse(any(a.startswith('write(') for a in data['args']))
        run_mock.assert_not_called()

        code, _, err, _ = self._run_cli_inproc(
            ['adapter', 'profile', '--provider', 'copilot', '--repo', str(self.repo), '--mode', 'implement'], tty=False)
        self.assertEqual(code, 2)
        self.assertIn('GRANT_MISSING', err)

        # Valid persisted grant -> implement mode bound to grant digest and allowed_paths
        captured, mdir = self._capture_grant()
        code, out, err, _ = self._run_cli_inproc(
            ['adapter', 'profile', '--provider', 'copilot', '--repo', str(self.repo),
             '--evidence', str(self.evidence), '--format', 'json'], tty=False)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual((data['mode'], data['grant_sha256']), ('implement', captured['digest']))
        self.assertIn('write(%s)' % (self.repo / 'a.txt'), data['args'])
        self.assertIn('--usage-output-file', data['args'])

        # Altered grant -> rejected without fallback to observe
        gpath = mdir / 'grant.json'
        corrupt = json.loads(gpath.read_text(encoding='utf-8'))
        corrupt['mission'] = 'tampered'
        gpath.write_text(json.dumps(corrupt), encoding='utf-8')
        code, _, err, _ = self._run_cli_inproc(
            ['adapter', 'profile', '--provider', 'copilot', '--repo', str(self.repo)], tty=False)
        self.assertEqual(code, 2)
        self.assertIn('rejected without fallback', err)

    def test_kuwaken_copilot_launcher_argv_fail_closed_and_exit_propagation(self):
        # Absent grant launches copilot in observe mode with structured argv and propagates exit code
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)],
            tty=True, run_result=subprocess.CompletedProcess([], 7))
        self.assertEqual(code, 7, err)
        self.assertIn('mode=observe', err)
        called_argv = run_mock.call_args[0][0]
        self.assertEqual(called_argv[0], '/usr/bin/copilot')
        self.assertIn('shell(git push:*)', called_argv)
        self.assertFalse(any(a.startswith('write(') for a in called_argv))
        self.assertEqual(run_mock.call_args[1]['cwd'], str(self.repo))

        # Non-TTY fails closed without launching
        code, _, err, run_mock = self._run_cli_inproc(['copilot', '--repo', str(self.repo)], tty=False)
        self.assertEqual(code, 2)
        self.assertIn('interactive terminal required', err)
        run_mock.assert_not_called()

        # Missing executable fails closed without launching
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo)], tty=True, which_map={})
        self.assertEqual(code, 2)
        self.assertIn('not found on PATH', err)
        run_mock.assert_not_called()

        # OSError / signal handled cleanly as exit 2
        code, _, err, _ = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo)], tty=True, run_side_effect=OSError('exec failed'))
        self.assertEqual(code, 2)
        self.assertIn('OSError', err)
        code, _, err, _ = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo)], tty=True, run_result=subprocess.CompletedProcess([], -15))
        self.assertEqual(code, 2)
        self.assertIn('signal 15', err)

        # Valid grant launches in implement mode; invalid grant fails closed with zero launch
        captured, mdir = self._capture_grant()
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--allow-kuwaken'], tty=True)
        self.assertEqual(code, 0, err)
        self.assertIn('mode=implement', err)
        self.assertIn(captured['digest'][:12], err)
        called_argv = run_mock.call_args[0][0]
        self.assertIn('write(%s)' % (self.repo / 'a.txt'), called_argv)
        self.assertIn('shell(%s:*)' % self.kuwaken_bin, called_argv)

        (mdir / 'grant.json').write_text('{bad json', encoding='utf-8')
        code, _, err, run_mock = self._run_cli_inproc(['copilot', '--repo', str(self.repo)], tty=True)
        self.assertEqual(code, 2)
        self.assertIn('rejected without fallback', err)
        run_mock.assert_not_called()

    def test_session_context_nested_launch_refusal_and_usage_artifact_freshness(self):
        # Nested launch refused when KUWAKEN_SESSION=1
        with mock.patch.dict(os.environ, {'KUWAKEN_SESSION': '1'}):
            code, _, err, run_mock = self._run_cli_inproc(['copilot', '--repo', str(self.repo)], tty=True)
        self.assertEqual(code, 2)
        self.assertIn('nested launch refused', err)
        run_mock.assert_not_called()

        # Valid grant injects validated KUWAKEN_* context, prepends KUWAKEN_BIN dir to PATH, and exposes mission_dir POLICY_ONLY
        captured, mdir = self._capture_grant()
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence), '--allow-kuwaken'], tty=True)
        self.assertEqual(code, 0, err)
        called_argv = run_mock.call_args[0][0]
        called_env = run_mock.call_args[1]['env']
        self.assertIn(str(mdir), called_argv)
        self.assertFalse(any(a == 'write(%s)' % mdir for a in called_argv))
        self.assertEqual(called_env['KUWAKEN_SESSION'], '1')
        self.assertEqual(called_env['KUWAKEN_PROVIDER'], 'copilot')
        self.assertEqual(called_env['KUWAKEN_MODE'], 'implement')
        self.assertEqual(called_env['KUWAKEN_MISSION_DIR'], str(mdir))
        self.assertEqual(called_env['KUWAKEN_GRANT_SHA256'], captured['digest'])
        self.assertEqual(called_env['KUWAKEN_EVIDENCE_DIR'], str(self.evidence))
        self.assertEqual(called_env['KUWAKEN_BIN'], str(self.kuwaken_bin))
        self.assertTrue(called_env['PATH'].startswith(str(self.fake_bin)))
        self.assertIn('--add-dir grants path access (POLICY_ONLY)', err)
        self.assertIn('not security boundaries', err)
        self.assertIn('usage_artifact=MISSING (metrics UNKNOWN)', err)

        # Stale usage artifact (unchanged pre-existing file) must be classified STALE / UNKNOWN
        usage_path = self.evidence / 'copilot-usage.json'
        usage_path.write_text(json.dumps({'totalUserRequests': 1}), encoding='utf-8')
        code, _, err, _ = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)], tty=True)
        self.assertEqual(code, 0, err)
        self.assertIn('usage_artifact=STALE (unchanged from pre-launch file; metrics UNKNOWN)', err)

        # Malformed usage artifact written during run -> INVALID / UNKNOWN
        def write_bad(*args, **kwargs):
            if '--version' not in args[0]:
                usage_path.write_text('{not-json', encoding='utf-8')
            return subprocess.CompletedProcess([], 0, '')

        code, _, err, _ = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)],
            tty=True, run_side_effect=write_bad)
        self.assertEqual(code, 0, err)
        self.assertIn('usage_artifact=INVALID:malformed_json (metrics UNKNOWN)', err)

        # Fresh valid JSON written during run -> OBSERVED with honest session-identity caveat
        def write_fresh(*args, **kwargs):
            if '--version' not in args[0]:
                usage_path.write_text(json.dumps({'totalUserRequests': 2, 'modelMetrics': {}}), encoding='utf-8')
            return subprocess.CompletedProcess([], 0, '')

        code, _, err, _ = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--evidence', str(self.evidence)],
            tty=True, run_side_effect=write_fresh)
        self.assertEqual(code, 0, err)
        self.assertIn('usage_artifact=OBSERVED', err)
        self.assertIn('timestamps alone do not prove session identity', err)

    def test_path_precedence_bare_kuwaken_no_auto_update_and_folder_trust_limitation(self):
        from kuwaken import cli

        # PATH precedence: even when bin_dir already appears later behind a shadow binary, bin_dir moves to index 0
        shadow_dir = self.base / 'shadow'
        shadow_dir.mkdir(mode=0o700)
        shadow_bin = shadow_dir / 'kw'
        shadow_bin.write_text('#!/bin/sh\necho shadow\n', encoding='utf-8')
        shadow_bin.chmod(0o755)
        with mock.patch.dict(os.environ, {'PATH': str(shadow_dir) + os.pathsep + '/usr/bin' + os.pathsep + str(self.fake_bin)}):
            env = cli._session_env({'provider': 'copilot', 'mode': 'observe', 'authorized_paths': ['a.txt']},
                                   self.repo, str(self.kuwaken_bin))
        self.assertEqual(shutil.which('kw', path=env['PATH']), str(self.kuwaken_bin))
        self.assertEqual(env['PATH'].split(os.pathsep)[0], str(self.fake_bin))
        self.assertEqual(env['PATH'].split(os.pathsep).count(str(self.fake_bin)), 1)
        self.assertEqual(env['KUWAKEN_MISSION_SCOPE'], 'a.txt')

        # Opt-in --no-auto-update is absent by default and present only when requested; bare + abs shell(kuwaken:*) emitted
        default_prof, err = adapters.derive_profile('copilot', self.repo, mode='observe',
                                                    kuwaken_bin=str(self.kuwaken_bin), allow_kuwaken=True)
        self.assertIsNone(err)
        self.assertNotIn('--no-auto-update', default_prof['args'])
        self.assertIn('shell(kw:*)', default_prof['args'])
        self.assertIn('shell(%s:*)' % self.kuwaken_bin, default_prof['args'])
        self.assertTrue(any('interactive folder trust' in note for note in default_prof['limitations']))

        qual_prof, err = adapters.derive_profile('copilot', self.repo, mode='observe',
                                                 kuwaken_bin=str(self.kuwaken_bin), allow_kuwaken=True,
                                                 no_auto_update=True)
        self.assertIsNone(err)
        self.assertIn('--no-auto-update', qual_prof['args'])

        # Launcher passes --no-auto-update when requested and logs version probe
        code, _, err, run_mock = self._run_cli_inproc(
            ['copilot', '--repo', str(self.repo), '--allow-kuwaken', '--no-auto-update'], tty=True)
        self.assertEqual(code, 0, err)
        # First call is _probe_copilot_version, second is actual launch
        launch_argv = run_mock.call_args_list[-1][0][0]
        self.assertIn('--no-auto-update', launch_argv)
        self.assertIn('shell(kw:*)', launch_argv)
        self.assertIn('version=', err)

    def test_verify_runner_profile_binding_and_fail_closed_controls(self):
        captured, mdir = self._capture_grant()
        worker_dir = mdir / 'worker'
        worker_dir.mkdir(mode=0o700)
        runner = mdir / 'verify-runner'
        runner.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        runner.chmod(0o500)

        # Positive: exact shell(<abs-path>) emitted without wildcard or unrestricted python, with POLICY_ONLY caveats
        prof, err = adapters.derive_profile(
            'copilot', self.repo, mode='implement', grant=captured,
            evidence_dir=worker_dir, mission_dir=mdir, no_auto_update=True,
            guided_evidence_write=True, verify_runner=runner)
        self.assertIsNone(err)
        self.assertIn('shell(%s)' % runner, prof['args'])
        self.assertNotIn('shell(%s:*)' % runner, prof['args'])
        self.assertFalse(any('python' in a for a in prof['args']))
        self.assertIn('shell(git push:*)', prof['args'])
        self.assertTrue(any('not an immutability' in note and 'POLICY_ONLY' in note for note in prof['limitations']))
        self.assertTrue(any('do not provide OS sandbox containment' in note and 'LD_PRELOAD' in note
                            for note in prof['limitations']))

        # Codex rejects verify_runner
        _, err = adapters.derive_profile('codex', self.repo, mode='implement', grant=captured,
                                         mission_dir=mdir, verify_runner=runner)
        self.assertIn('only for Copilot', err)

        # Observe mode and missing mission_dir rejected
        _, err = adapters.derive_profile('copilot', self.repo, mode='observe', mission_dir=mdir, verify_runner=runner)
        self.assertIn('implement mode', err)
        _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured, verify_runner=runner)
        self.assertIn('mission directory', err)

        # Wrong name or outside mission_dir rejected
        other = mdir / 'other-runner'
        other.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        other.chmod(0o500)
        _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                         mission_dir=mdir, verify_runner=other)
        self.assertIn('verify-runner directly inside mission directory', err)

        outside_dir = self.base / 'outside-mission'
        outside_dir.mkdir(mode=0o700)
        outside_runner = outside_dir / 'verify-runner'
        outside_runner.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        outside_runner.chmod(0o500)
        _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                         mission_dir=mdir, verify_runner=outside_runner)
        self.assertIn('directly inside mission directory', err)

        # Writable, non-executable, group-accessible, hardlinked, symlinked, and permissive mission dir rejected
        for mode in (0o700, 0o400, 0o550, 0o505):
            runner.chmod(mode)
            _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                             mission_dir=mdir, verify_runner=runner)
            self.assertIn('non-writable executable', err, oct(mode))
        runner.chmod(0o500)

        hardlink = mdir / 'hardlink-runner'
        os.link(runner, hardlink)
        try:
            _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                             mission_dir=mdir, verify_runner=runner)
            self.assertIn('non-writable executable', err)
        finally:
            hardlink.unlink()

        mdir.chmod(0o755)
        try:
            _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                             mission_dir=mdir, verify_runner=runner)
            self.assertIn('group or other accessible', err)
        finally:
            mdir.chmod(0o700)

        runner.unlink()
        os.symlink(outside_runner, runner)
        _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                         mission_dir=mdir, verify_runner=runner)
        self.assertIsNotNone(err)

        # Mission directory overlapping repository rejected
        repo_mission = self.repo / 'nested-mission'
        repo_mission.mkdir(mode=0o700)
        repo_runner = repo_mission / 'verify-runner'
        repo_runner.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        repo_runner.chmod(0o500)
        _, err = adapters.derive_profile('copilot', self.repo, mode='implement', grant=captured,
                                         mission_dir=repo_mission, verify_runner=repo_runner)
        self.assertIn('overlaps repository', err)


class ClaudeAgyLauncherTests(unittest.TestCase):
    setUp = ProviderProfileAndLauncherTests.setUp
    _capture_grant = ProviderProfileAndLauncherTests._capture_grant
    CREDENTIALS = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GH_TOKEN',
                   'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')

    LAUNCHER = '/opt/kuwaken-venv/bin/kw'
    FILTERED = {'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'), 'agy': ('GEMINI_API_KEY', 'GOOGLE_API_KEY')}

    during_probe = None

    def launch(self, argv, tty=True, extra=None, launcher=LAUNCHER):
        from kuwaken import cli
        real, launched = subprocess.run, []
        self.probes = []

        def run(command, *args, **kwargs):
            if Path(str(command[0])).name in ('claude', 'agy'):
                if '--version' in command:
                    self.probes.append(kwargs.get('env'))
                    if self.during_probe:
                        self.during_probe()
                    return subprocess.CompletedProcess(command, 0, '9.9.9\n', '')
                launched.append((list(command), dict(kwargs['env'])))
                self.parent_during_run = dict(os.environ)  # at launch, after the child environment was built
                return subprocess.CompletedProcess(command, 0)
            return real(command, *args, **kwargs)

        out, err, stdin = io.StringIO(), io.StringIO(), io.StringIO()
        found = {'claude': '/usr/bin/claude', 'agy': '/usr/bin/agy', 'git': shutil.which('git')}
        environment = dict({name: 'SECRET-' + name for name in self.CREDENTIALS},
                           XDG_STATE_HOME=str(self.state), CLAUDE_CODE_OAUTH_TOKEN='subscription')
        environment.update(extra or {})
        with mock.patch.dict(os.environ, environment), mock.patch('sys.stdin', stdin), \
                mock.patch.object(stdin, 'isatty', return_value=tty), mock.patch.object(out, 'isatty', return_value=tty), \
                mock.patch.object(cli.shutil, 'which', side_effect=lambda name, **kw: found.get(name)), \
                mock.patch.object(cli, '_resolve_launcher',
                                  return_value=(launcher, None if launcher else 'bin/kw is missing')), \
                mock.patch.object(cli.subprocess, 'run', side_effect=run), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop('KUWAKEN_SESSION', None)
            os.environ.update(extra or {})
            code = cli.main(argv)
        return code, err.getvalue(), launched

    def _mission(self, baseline=True):
        from kuwaken import mission_run
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}):
            directory = mission_run.default_directory(self.repo, 'feat/profile')
            self.git_head = subprocess.check_output(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], text=True).strip()
            subprocess.run(['git', '-C', str(self.repo), 'branch', '-f', 'master', 'HEAD'], check=True)
        self._capture_grant()
        if baseline:
            mission_run._capture_staged_baseline(self.repo, directory, self.git_head,
                                                 publish_to=directory / 'baseline.json')
        return directory

    def test_claude_is_not_launched_with_another_runtimes_mcp_server(self):
        directory = self._mission()
        old = self.state / 'previous' / 'bin'
        old.mkdir(parents=True)
        (old / 'python').symlink_to(sys.executable)
        path = self.repo / '.mcp.json'
        stale = json.dumps({'mcpServers': {'other': {'command': 'x'}, 'kuwaken': {
            'command': str(old / 'python'), 'args': ['-I', '-m', 'kuwaken.native_mcp']}}})
        named = json.dumps({'mcpServers': {'kuwaken': {'command': 'other'}}})  # not written by init, still not ours
        for text in (stale, stale.replace(str(old), str(self.state / 'removed' / 'bin')), named, '{'):
            path.write_text(text)
            for mode in ('observe', 'implement'):
                code, err, launched = self.launch(['claude', '--repo', str(self.repo), '--mode', mode])
                self.assertEqual((code, launched), (2, []), (mode, err))
                self.assertIn('MCP_RUNTIME_MISMATCH', err)
                if text == stale:
                    self.assertIn(json.dumps(str(old / 'python')), err)
                    self.assertIn(json.dumps(sys.executable), err)
                self.assertEqual(path.read_text(), text)  # nothing is rewritten
        path.write_text(stale.replace(str(old / 'python'), sys.executable))
        for mode in ('observe', 'implement'):
            code, err, launched = self.launch(['claude', '--repo', str(self.repo), '--mode', mode])
            self.assertEqual((code, len(launched)), (0, 1), err)
        path.write_text(stale)  # another provider does not read Claude's project file
        self.assertEqual(len(self.launch(['agy', '--repo', str(self.repo)])[2]), 1)
        self.assertTrue((directory / 'grant.json').exists())

    def test_observe_uses_plan_mode_and_filters_only_that_providers_credentials(self):
        github = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')
        for provider, args in (('claude', ['--permission-mode', 'plan']), ('agy', ['--mode', 'plan'])):
            code, err, launched = self.launch([provider, '--repo', str(self.repo)])
            self.assertEqual(code, 0, err)
            (command, env), = launched
            self.assertEqual(command, ['/usr/bin/' + provider, *args])
            dropped = self.FILTERED[provider] + github
            self.assertEqual([name for name in dropped if name in env], [])
            for name in set(self.CREDENTIALS) - set(dropped):  # another provider's variables are not ours to remove
                self.assertEqual(env[name], 'SECRET-' + name)
            self.assertEqual(env['CLAUDE_CODE_OAUTH_TOKEN'], 'subscription')
            self.assertEqual((env['KUWAKEN_SESSION'], env['KUWAKEN_MODE'], env['KUWAKEN_BIN']),
                             ('1', 'observe', self.LAUNCHER))
            self.assertNotIn('SECRET-', err)
            self.assertIn('mode=observe', err)
            self.assertIn('version=9.9.9', err)
            self.assertIn('authentication mode is not verified', err)

    def test_the_parent_environment_is_not_modified(self):
        code, err, _ = self.launch(['claude', '--repo', str(self.repo)])
        self.assertEqual(code, 0, err)
        for name in self.CREDENTIALS:  # read while kw was running, before the test helper restores anything
            self.assertEqual(self.parent_during_run[name], 'SECRET-' + name)

    def test_the_version_probe_gets_the_filtered_environment_too(self):
        for provider in ('claude', 'agy'):
            self.launch([provider, '--repo', str(self.repo)])
            probe, = self.probes
            self.assertIsNotNone(probe, 'the probe inherited the whole parent environment')
            self.assertEqual([name for name in self.FILTERED[provider] + ('GH_TOKEN', 'GITHUB_TOKEN') if name in probe], [])

    def test_a_grant_that_expires_during_the_probe_stops_the_launch(self):
        self._mission()
        from kuwaken import delivery, mission
        for provider in ('claude', 'agy'):
            state = {'expired': False}

            def live(held):
                delivery.require(not state['expired'], 'GRANT_EXPIRED')

            self.during_probe = lambda: state.update(expired=True)
            with mock.patch.object(mission.Mission, '_live', live):
                code, err, launched = self.launch([provider, '--repo', str(self.repo), '--mode', 'implement'])
            self.assertEqual((code, launched), (2, []), err)
            self.assertIn('GRANT_EXPIRED', err)

    def test_the_launcher_is_verified_again_at_launch_time(self):
        from kuwaken import cli, delivery
        profile = {'provider': 'codex', 'mode': 'observe', 'authorized_paths': [], 'args': []}
        for provider, held, current in (('codex', None, self.LAUNCHER), ('claude', self.LAUNCHER, None),
                                        ('copilot', None, None), ('agy', '/other/bin/kw', self.LAUNCHER)):
            with mock.patch.object(cli, '_resolve_kuwaken_bin', return_value=current), \
                    mock.patch.dict(os.environ, {'KUWAKEN_SESSION': ''}):
                with self.assertRaisesRegex(delivery.Rejected, 'LAUNCHER_NOT_IDENTIFIED'):
                    cli._native_invocation(provider, '/usr/bin/x', self.repo, dict(profile, provider=provider), held)

    def test_a_launcher_lost_after_the_earlier_checks_stops_every_provider(self):  # R2-01
        from kuwaken import cli, mission_run
        config = ({'default_permissions': ':read-only', 'approval_policy': 'never'}, None, '0.174.0')
        for provider in ('codex', 'claude', 'agy', 'copilot'):
            for moment in ('configuration', 'last'):
                if moment == 'configuration' and provider != 'codex':
                    continue
                state = {'launcher': self.LAUNCHER}
                lose = lambda *a, **k: state.update(launcher=None)
                out, err, stdin, started = io.StringIO(), io.StringIO(), io.StringIO(), []
                real = subprocess.run

                def run(command, *args, **kwargs):
                    if str(command[0]).startswith('/usr/bin/') and Path(str(command[0])).name == provider:
                        if '--version' not in command:
                            started.append(command)
                        return subprocess.CompletedProcess(command, 0, '1.0\n', '')
                    return real(command, *args, **kwargs)

                def inspect(*a, **k):
                    if moment == 'configuration':
                        lose()
                    return config

                found = {provider: '/usr/bin/' + provider, 'git': shutil.which('git')}
                with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state), 'KUWAKEN_SESSION': ''}), \
                        mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=True), \
                        mock.patch.object(out, 'isatty', return_value=True), \
                        mock.patch.object(cli.shutil, 'which', side_effect=lambda name, **kw: found.get(name)), \
                        mock.patch.object(cli, '_resolve_launcher', side_effect=lambda: (state['launcher'], 'gone')), \
                        mock.patch.object(mission_run, '_codex_config', side_effect=inspect), \
                        mock.patch.object(cli, '_usage_fingerprint', side_effect=lose if moment == 'last' else None), \
                        mock.patch.object(cli.subprocess, 'run', side_effect=run), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main([provider, '--repo', str(self.repo)])
                self.assertEqual((code, started), (2, []), (provider, moment, err.getvalue()))
                self.assertIn('LAUNCHER_NOT_IDENTIFIED', err.getvalue())

    def test_a_grant_that_expires_right_before_launch_stops_it(self):  # R2-02
        self._mission()
        from kuwaken import cli, delivery, mission
        for provider in ('claude', 'agy'):
            state = {'expired': False}

            def live(held):
                delivery.require(not state['expired'], 'GRANT_EXPIRED')

            with mock.patch.object(mission.Mission, '_live', live), \
                    mock.patch.object(cli, '_usage_fingerprint', side_effect=lambda *a: state.update(expired=True)):
                code, err, launched = self.launch([provider, '--repo', str(self.repo), '--mode', 'implement'])
            self.assertEqual((code, launched), (2, []), err)
            self.assertIn('GRANT_EXPIRED', err)

    def test_a_launcher_lost_while_the_grant_is_read_stops_the_launch(self):
        self._mission()
        from kuwaken import cli, mission, mission_run
        enter = mission.Mission.__enter__
        for provider in ('codex', 'claude', 'agy'):
            state = {'launcher': self.LAUNCHER, 'armed': False}
            out, err, stdin, started = io.StringIO(), io.StringIO(), io.StringIO(), []
            real = subprocess.run

            def run(command, *args, **kwargs):
                if str(command[0]).startswith('/usr/bin/') and Path(str(command[0])).name == provider:
                    if '--version' not in command:
                        started.append(command)
                    return subprocess.CompletedProcess(command, 0, '1.0\n', '')
                return real(command, *args, **kwargs)

            def reading(held):
                value = enter(held)
                if state['armed']:  # the last grant read, after every earlier check
                    state['launcher'] = None
                return value

            found = {provider: '/usr/bin/' + provider, 'git': shutil.which('git')}
            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state), 'KUWAKEN_SESSION': ''}), \
                    mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=True), \
                    mock.patch.object(out, 'isatty', return_value=True), \
                    mock.patch.object(cli.shutil, 'which', side_effect=lambda name, **kw: found.get(name)), \
                    mock.patch.object(cli, '_resolve_launcher', side_effect=lambda: (state['launcher'], 'gone')), \
                    mock.patch.object(mission_run, '_codex_config', return_value=({}, None, '0.174.0')), \
                    mock.patch.object(adapters, 'codex_policy', return_value=None), \
                    mock.patch.object(mission.Mission, '__enter__', reading), \
                    mock.patch.object(cli, '_usage_fingerprint', side_effect=lambda *a: state.update(armed=True)), \
                    mock.patch.object(cli.subprocess, 'run', side_effect=run), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main([provider, '--repo', str(self.repo), '--mode', 'implement'])
            self.assertEqual((code, started), (2, []), (provider, err.getvalue()))
            self.assertIn('LAUNCHER_NOT_IDENTIFIED', err.getvalue(), provider)

    PROVIDERS = ('claude', 'agy', 'codex', 'copilot')

    def admit(self, provider, at=None, change=None, mode=True):
        """One launch with every provider faked; `change` runs at `at`: now, probe, configuration or final."""
        from kuwaken import cli, delivery, mission, mission_run
        out, err, stdin, started = io.StringIO(), io.StringIO(), io.StringIO(), []
        real = subprocess.run
        state = {'expired': False}

        def fire(moment):
            if change and at == moment:
                state['expired'] = change == 'expire'
                if callable(change):
                    change()

        def live(held):
            delivery.require(not state['expired'], 'GRANT_EXPIRED')

        def run(command, *args, **kwargs):
            if str(command[0]).startswith('/fake/'):
                if '--version' in command:
                    fire('probe')
                else:
                    started.append(command)
                return subprocess.CompletedProcess(command, 0, '1.0\n', '')
            return real(command, *args, **kwargs)

        found = dict({name: '/fake/' + name for name in self.PROVIDERS}, git=shutil.which('git'))
        argv = [provider, '--repo', str(self.repo)]
        if mode and provider != 'copilot':
            argv += ['--mode', 'implement' if mode is True else mode]
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state), 'KUWAKEN_SESSION': ''}), \
                mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=True), \
                mock.patch.object(out, 'isatty', return_value=True), \
                mock.patch.object(cli.shutil, 'which', side_effect=lambda name, **kw: found.get(name)), \
                mock.patch.object(cli, '_resolve_launcher', return_value=(self.LAUNCHER, None)), \
                mock.patch.object(mission.Mission, '_live', live), \
                mock.patch.object(mission_run, '_codex_config',
                                  side_effect=lambda *a: fire('configuration') or ({}, None, '0.174.0')), \
                mock.patch.object(adapters, 'codex_policy', return_value=None), \
                mock.patch.object(cli, '_usage_fingerprint', side_effect=lambda *a: fire('final')), \
                mock.patch.object(cli.subprocess, 'run', side_effect=run), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            fire('now')
            code = cli.main(argv)
        return code, err.getvalue(), started

    def test_every_provider_refuses_an_expired_grant_at_every_stage(self):
        self._mission()
        for provider in self.PROVIDERS:
            for at in ('now', 'configuration' if provider == 'codex' else 'probe', 'final'):
                with self.subTest(provider=provider, at=at):
                    code, err, started = self.admit(provider, at, 'expire')
                    self.assertEqual((code, started), (2, []), err)
                    self.assertIn('GRANT_EXPIRED', err)
            with self.subTest(provider=provider, at='valid'):
                code, err, started = self.admit(provider)
                self.assertEqual((code, len(started)), (0, 1), err)

    def test_observe_checks_a_present_grant_at_dispatch_and_carries_no_authority(self):
        self._mission()
        for provider in ('claude', 'agy', 'codex'):
            for at in ('configuration' if provider == 'codex' else 'probe', 'final'):
                with self.subTest(provider=provider, at=at):
                    code, err, started = self.admit(provider, at, 'expire', mode='observe')
                    self.assertEqual((code, started), (2, []), err)
                    self.assertIn('GRANT_EXPIRED', err)
            with self.subTest(provider=provider, at='valid'):
                code, err, started = self.admit(provider, mode='observe')
                self.assertEqual((code, len(started)), (0, 1), err)
                self.assertIn('mode=observe', err)
                self.assertIn('grant=none', err)

    def test_copilot_profile_prints_no_runnable_command(self):
        from kuwaken import cli
        self._mission()

        def profile(*more):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(['adapter', 'profile', '--provider', 'copilot', '--repo', str(self.repo), *more])
            return code, out.getvalue(), err.getvalue()

        for more in ((), ('--format', 'command'), ('--mode', 'implement')):
            with self.subTest(more):
                code, out, err = profile(*more)
                self.assertEqual((code, out), (2, ''), err)
                self.assertIn('diagnostic only', err)
        code, out, err = profile('--format', 'json')
        self.assertEqual(code, 0, err)
        self.assertTrue(any('not a launch command' in item for item in json.loads(out)['limitations']), out)

    def test_no_profile_is_derived_from_an_expired_grant(self):
        """A diagnostic profile has no dispatch check of its own: admission itself must refuse."""
        from kuwaken import cli, delivery, mission
        self._mission()

        def live(held):
            delivery.require(False, 'GRANT_EXPIRED')

        for provider in self.PROVIDERS:
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(provider), mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}), \
                    mock.patch.object(mission.Mission, '_live', live), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(['adapter', 'profile', '--provider', provider, '--repo', str(self.repo), '--format', 'json'])
                self.assertEqual((code, out.getvalue()), (2, ''), err.getvalue())
                self.assertIn('GRANT_EXPIRED', err.getvalue())

    def test_every_provider_refuses_a_grant_bound_to_another_checkout_state(self):
        self._mission()

        def git(*args):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True)

        for provider in self.PROVIDERS:
            for at in ('now', 'probe'):
                if at == 'probe' and provider == 'codex':
                    at = 'configuration'
                head = subprocess.check_output(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], text=True).strip()
                with self.subTest(provider=provider, at=at):
                    code, err, started = self.admit(provider, at, lambda: git('commit', '-q', '--allow-empty', '-m', 'moved'))
                    git('reset', '-q', '--hard', head)
                    self.assertEqual((code, started), (2, []), err)
                    self.assertIn('GRANT_REPOSITORY_MISMATCH', err)

    def test_every_provider_refuses_a_grant_removed_before_launch(self):
        directory = self._mission()
        for provider in self.PROVIDERS:
            at = 'configuration' if provider == 'codex' else 'probe'
            saved = {name: (directory / name).read_bytes() for name in ('grant.json', 'mission.jsonl')}

            def remove():
                for name in saved:
                    (directory / name).unlink()

            with self.subTest(provider=provider):
                code, err, started = self.admit(provider, at, remove)
                self.assertEqual((code, started), (2, []), err)
            for name, data in saved.items():
                (directory / name).write_bytes(data)
                (directory / name).chmod(0o600)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_a_relative_path_entry_probes_and_starts_the_same_executable(self):
        from kuwaken import cli
        caller, seen = self.state / 'caller', self.state / 'seen'
        for where, label in ((caller, 'CALLER'), (self.repo, 'REPOSITORY')):
            tool = where / 'tools' / 'claude'
            tool.parent.mkdir(parents=True)
            tool.write_text('#!/bin/sh\necho %s "$@" >> %s\necho %s\n' % (label, seen, label))
            tool.chmod(0o755)
        exclude = self.repo / '.git' / 'info' / 'exclude'
        exclude.write_text('/tools/\n')
        out, err, stdin = io.StringIO(), io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(caller)
        try:
            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state), 'KUWAKEN_SESSION': '',
                                              'PATH': 'tools' + os.pathsep + os.environ['PATH']}), \
                    mock.patch('sys.stdin', stdin), mock.patch.object(stdin, 'isatty', return_value=True), \
                    mock.patch.object(out, 'isatty', return_value=True), \
                    mock.patch.object(cli, '_resolve_launcher', return_value=(self.LAUNCHER, None)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(['claude', '--repo', str(self.repo), '--mode', 'observe'])
        finally:
            os.chdir(previous)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual([line.split()[0] for line in seen.read_text().splitlines()], ['CALLER', 'CALLER'])

    def test_native_executables_are_made_absolute_without_following_links(self):
        from kuwaken import cli
        here = os.getcwd()
        for found, expected in (('tools/claude', os.path.join(here, 'tools/claude')), ('claude', os.path.join(here, 'claude')),
                                ('./claude', os.path.join(here, './claude')), ('/usr/bin/claude', '/usr/bin/claude'), (None, None)):
            with mock.patch.object(cli.shutil, 'which', return_value=found):
                self.assertEqual(cli._native_executable('claude'), expected, found)
        link = self.state / 'claude'
        link.symlink_to('/bin/sh')
        with mock.patch.dict(os.environ, {'PATH': str(self.state)}):
            self.assertEqual(cli._native_executable('claude'), str(link))

    def test_claude_and_agy_profiles_are_diagnostic_only(self):
        from kuwaken import cli
        for provider in ('claude', 'agy'):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(['adapter', 'profile', '--provider', provider, '--repo', str(self.repo)])
            self.assertEqual((code, out.getvalue()), (2, ''))
            self.assertIn('--format json', err.getvalue())

    def test_no_native_session_starts_without_an_identified_launcher(self):
        for provider in ('claude', 'agy', 'codex', 'copilot'):
            code, err, launched = self.launch([provider, '--repo', str(self.repo)], launcher=None)
            self.assertEqual((code, launched), (2, []), provider)
            self.assertIn('LAUNCHER_NOT_IDENTIFIED', err)
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)}):
            code, out, err = self.launch_profile()
        self.assertEqual(code, 0, err)  # read-only diagnostics stay available

    def launch_profile(self):
        from kuwaken import cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, '_resolve_launcher', return_value=(None, 'bin/kw is missing')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['adapter', 'profile', '--provider', 'claude', '--repo', str(self.repo), '--format', 'json'])
        return code, out.getvalue(), err.getvalue()

    def test_guided_refuses_before_creating_anything_without_a_launcher(self):
        from kuwaken import cli, mission_run
        for provider in ('codex', 'copilot'):
            with mock.patch.object(cli, '_resolve_launcher', return_value=(None, 'x')), \
                    mock.patch.object(mission_run, '_guided_checkout') as checkout, \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                mission_run.main(['resume', '--guided', '--provider', provider, '--start-sha', 'a' * 40, '--checkout',
                                  str(self.base / 'new'), '--branch', 'feature/x', '--base', 'master',
                                  '--mission-text', 't', '--allow', 'a.txt', '--check', 'ci-gate',
                                  '--no-security-checks', '--verify-command', 'true'])
            self.assertIn('LAUNCHER_NOT_IDENTIFIED', out.getvalue(), provider)
            checkout.assert_not_called()

    def test_guided_codex_refuses_before_capturing_a_grant_without_a_launcher(self):
        from kuwaken import cli, mission_run
        with mock.patch.object(cli, '_resolve_launcher', return_value=(None, 'x')), \
                mock.patch.object(mission_run, 'grant') as grant, \
                mock.patch.object(mission_run.shutil, 'which', return_value='/usr/bin/codex'):
            with self.assertRaisesRegex(Exception, 'LAUNCHER_NOT_IDENTIFIED'):
                mission_run._guided(self.repo, self.state / 'm', {
                    '--provider': 'codex', '--security-check': [], '--trunk-security-check': [],
                    '--verify-command': ['true']}, 1)
            grant.assert_not_called()

    def test_implement_keeps_native_prompting_and_never_skips_permissions(self):
        directory = self._mission()
        for provider in ('claude', 'agy'):
            code, err, launched = self.launch([provider, '--repo', str(self.repo), '--mode', 'implement'])
            self.assertEqual(code, 0, err)
            (command, env), = launched
            text = ' '.join(command)
            for banned in ('dangerously', 'bypassPermissions', 'acceptEdits', 'accept-edits', 'dontAsk', ' auto',
                           '--allowedTools', '--allowed-tools'):
                self.assertNotIn(banned, text)
            self.assertEqual(env['KUWAKEN_MISSION_DIR'], str(directory))
            self.assertEqual(env['KUWAKEN_MISSION_SCOPE'], 'a.txt')
        self.assertEqual(self.launch(['claude', '--repo', str(self.repo)])[2][0][0][1:4],
                         ['--permission-mode', 'manual', '--disallowedTools'])
        self.assertEqual(self.launch(['agy', '--repo', str(self.repo)])[2][0][0], ['/usr/bin/agy'])

    def test_implement_refuses_without_grant_baseline_or_matching_checkout(self):
        def refused(provider, needle):
            code, err, launched = self.launch([provider, '--repo', str(self.repo), '--mode', 'implement'])
            self.assertEqual((code, launched), (2, []), err)
            self.assertIn(needle, err)

        for provider in ('claude', 'agy'):
            refused(provider, 'GRANT_MISSING')
        directory = self._mission(baseline=False)
        refused('claude', 'BASELINE')
        from kuwaken import mission_run
        baseline = directory / 'baseline.json'
        mission_run._capture_staged_baseline(self.repo, directory, self.git_head, publish_to=baseline)
        record = json.loads(baseline.read_text())
        record['baseline_sha'] = 'f' * 40
        baseline.write_text(json.dumps(record))
        refused('agy', 'BASELINE')
        baseline.unlink()
        mission_run._capture_staged_baseline(self.repo, directory, self.git_head, publish_to=baseline)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-q', '--allow-empty', '-m', 'moved'], check=True)
        refused('claude', 'GRANT_REPOSITORY_MISMATCH')

    def test_nested_session_terminal_and_unsupported_options_are_refused(self):
        for argv, tty, extra, needle in (
                (['claude'], True, {'KUWAKEN_SESSION': '1'}, 'nested'),
                (['agy'], False, None, 'terminal'),
                (['claude', '--allow-kuwaken'], True, None, 'unsupported'),
                (['agy', '--format', 'json'], True, None, 'unsupported')):
            code, err, launched = self.launch(argv + ['--repo', str(self.repo)], tty=tty, extra=extra)
            self.assertEqual((code, launched), (2, []), argv)
            self.assertIn(needle, err)

    def test_guided_execution_stays_limited_to_codex_and_copilot(self):
        from kuwaken import mission_run
        with self.assertRaisesRegex(Exception, 'USAGE'):
            mission_run._guided(self.repo, self.state / 'm', {'--provider': 'claude'}, 1)

    def test_agy_auto_mode_profile_and_scoped_tools_refusal(self):
        directory = self._mission()
        from kuwaken import mission
        with mission.Mission(self.repo, directory) as held:
            grant = held.grant
        profile, err = adapters.derive_profile('agy', self.repo, mode='implement', grant=grant,
                                               mission_dir=directory, auto=True)
        self.assertIsNone(err)
        self.assertEqual(profile['args'], ['--mode', 'auto'])
        self.assertTrue(profile['auto'])
        _, err = adapters.derive_profile('agy', self.repo, mode='observe', mission_dir=directory, auto=True)
        self.assertIn('--auto is supported only', err)
        _, err = adapters.derive_profile('agy', self.repo, mode='implement', grant=grant,
                                         mission_dir=directory, scoped_tools=True)
        self.assertIn('--scoped-tools is supported only for Claude Code', err)
        _, err = adapters.derive_profile('codex', self.repo, mode='implement', grant=grant,
                                         mission_dir=directory, auto=True)
        self.assertIn('--auto is supported only', err)


if __name__ == '__main__':
    unittest.main()
