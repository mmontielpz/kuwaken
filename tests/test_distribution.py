"""Distribution checks: the wheel must carry everything `init` needs, and the CLI must be discoverable."""

import ast
import base64
import hashlib
import importlib.util
import json
import posixpath
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import venv
import zipfile
from urllib.parse import unquote, urlsplit
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FROZEN_VERIFIER = 'd74ecc8a5e851220cb0e6359f2b226dbcdc63db1bd43830fa952bc61adfd5a9b'
FRAMEWORK_PREFIX = 'kuwaken/_framework/'
sys.path.insert(0, str(ROOT / 'scripts'))
import install_skill as installer  # noqa: E402


def inventory():
    return json.loads((ROOT / 'distribution-manifest.json').read_text())


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cli_modules():
    """The reviewed module list in setup.py, read without executing it."""
    for node in ast.parse((ROOT / 'setup.py').read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'CLI_MODULES':
            return set(ast.literal_eval(node.value))
    raise AssertionError('CLI_MODULES not found')


def imported_modules(name):
    """Every kuwaken module that one kuwaken module imports, including imports inside functions."""
    found = set()
    for node in ast.walk(ast.parse((ROOT / 'kuwaken' / (name + '.py')).read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            found.update(a.name.split('.')[1] for a in node.names if a.name.startswith('kuwaken.'))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 1 and node.module:
                found.add(node.module.split('.')[0])
            elif node.level == 1 or node.module == 'kuwaken':
                found.update(a.name for a in node.names)
            elif node.level == 0 and node.module and node.module.startswith('kuwaken.'):
                found.add(node.module.split('.')[1])
    return {m for m in found if (ROOT / 'kuwaken' / (m + '.py')).is_file()}


def installed_product_checks(python, cli, scratch):
    """Run an installed wheel from outside any checkout. A stub `gh` answers the one readback; no network."""
    check = unittest.TestCase()
    scratch = Path(scratch).resolve()
    work, tools, home, evidence = (scratch / n for n in ('outside', 'tools', 'home', 'evidence'))
    for folder in (work, tools, home, evidence):
        folder.mkdir(mode=0o700)
    git = tools / 'git'
    git.write_text('#!/bin/sh\nfor a in "$@"; do [ "$a" = ls-remote ] && exit 0; done\n'
                   'exec ' + shlex.quote(shutil.which('git')) + ' "$@"\n', encoding='utf-8')
    git.chmod(0o700)
    stub = tools / 'gh'
    stub.write_text('#!/bin/sh\ncase "$1" in --version) echo "gh version 2.0.0"; exit 0;; esac\n'
                    '[ "$1 $2" = "repo view" ] || exit 9\n'
                    'echo \'{"nameWithOwner":"o/r","url":"https://github.com/o/r","defaultBranchRef":{"name":"main"},'
                    '"viewerPermission":"WRITE","isArchived":false}\'\n', encoding='ascii')
    stub.chmod(0o700)
    env = {'PATH': str(tools), 'HOME': str(home), 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1'}

    def run(args):
        done = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, timeout=120)
        check.assertEqual(done.returncode, 0, ' '.join(map(str, args)) + done.stdout + done.stderr)
        return done.stdout

    # Isolated interpreter: no PYTHONPATH, user site or current directory can supply a checkout module.
    origins = run([str(python), '-I', '-B', '-c',
                   'import importlib,sys,sysconfig\n'
                   'for n in sys.argv[1:]: importlib.import_module("kuwaken" if n=="__init__" else "kuwaken."+n) '
                   'if n!="__main__" else None\n'
                   'print(sysconfig.get_path("purelib"))\n'
                   'for n,m in sorted(sys.modules.items()):\n'
                   '    if n.split(".")[0]=="kuwaken" and getattr(m,"__file__",None): print(m.__file__)',
                   *sorted(cli_modules())]).splitlines()
    for origin in origins[1:]:
        check.assertTrue(origin.startswith(origins[0] + os.sep), origin)
        check.assertFalse(origin.startswith(str(ROOT) + os.sep), origin)
    isolated = [str(python), '-I', '-B', str(cli), 'doctor', 'preflight']
    check.assertIn('classification.', run(isolated))
    refused = subprocess.run(isolated + ['--delivery', 'o/r', '--evidence', str(evidence)], cwd=work, env=env,
                             capture_output=True, text=True, timeout=120)
    check.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
    check.assertIn('AUTHENTICATED_DELIVERY_DISABLED', refused.stderr)
    check.assertEqual(list(evidence.iterdir()), [])


def stand_in_wheel(folder):
    """A wheel of the checkout's modules, written without a build backend. The installer generates `kw` from it."""
    info = 'kuwaken-2.0.0a1.dist-info/'
    files = {'kuwaken/' + p.name: p.read_bytes() for p in sorted((ROOT / 'kuwaken').glob('*.py'))}
    files[info + 'METADATA'] = b'Metadata-Version: 2.1\nName: kuwaken\nVersion: 2.0.0a1\n'
    files[info + 'WHEEL'] = b'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n'
    files[info + 'entry_points.txt'] = b'[console_scripts]\nkw = kuwaken.cli:main\n'
    record = ''.join('%s,sha256=%s,%d\n' % (
        name, base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('='), len(data))
        for name, data in files.items())
    files[info + 'RECORD'] = (record + info + 'RECORD,,\n').encode()
    wheel = folder / 'kuwaken-2.0.0a1-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return wheel


def install_reviewed_wheel(python, wheel, expected_digest, env, destination):
    if sha256(wheel) != expected_digest:
        raise ValueError('unexpected wheel SHA-256: %s' % wheel.name)
    subprocess.run([str(python), '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check',
                    'install', '--no-index', '--no-deps', '--no-compile', '--force-reinstall', str(wheel)],
                   env=env, cwd=destination, check=True)


def verify_release_artifacts(output, reference_source, expected_wheel_digest):
    """Exercise release artifacts from clean, explicit inputs in disposable environments."""
    wheel, = (output / 'wheel').glob('*.whl')
    rebuilt, = (output / 'rebuilt').glob('*.whl')
    sdist, = (output / 'sdist').glob('*.tar.gz')
    reference, = (output / 'prospective-baseline').glob('*.whl')
    resources = set(inventory()['wheel_framework'])
    expected_digests = {wheel: expected_wheel_digest, reference: sha256(reference)}
    check = unittest.TestCase()
    check.assertEqual(sha256(wheel), expected_wheel_digest, 'wheel differs from independent builder')
    check.assertEqual(rebuilt.read_bytes(), wheel.read_bytes(), 'sdist rebuild differs from source wheel')
    check.assertEqual(sha256(ROOT / 'scripts/verify_scope.py'), FROZEN_VERIFIER)

    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        check.assertEqual(len(members), len(set(members)), 'duplicate wheel members')
        check.assertEqual({name[len(FRAMEWORK_PREFIX):] for name in members
                           if name.startswith(FRAMEWORK_PREFIX)}, resources)
        modules = {name for name in members if name.startswith('kuwaken/') and
                   not name.startswith(FRAMEWORK_PREFIX)}
        build_inputs = resources | modules | {'pyproject.toml', 'setup.py'}
        for name in resources:
            check.assertEqual(archive.read(FRAMEWORK_PREFIX + name), (ROOT / name).read_bytes(), name)
    with tarfile.open(sdist) as archive:
        files = [member for member in archive.getmembers() if member.isfile() and '/' in member.name]
        members = {member.name.split('/', 1)[1]: member for member in files}
        check.assertEqual(len(members), len(files), 'duplicate sdist files')
        for name in sorted(build_inputs):
            check.assertIn(name, members, 'missing sdist build input')
            with archive.extractfile(members[name]) as stream:
                check.assertEqual(stream.read(), (ROOT / name).read_bytes(), name)

    with tempfile.TemporaryDirectory(prefix='kuwaken-release-') as tmp:
        project = Path(tmp) / 'project'
        project.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith(('GIT_', 'PIP_', 'PYTHON'))}
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        subprocess.run(['git', 'init', '-q', str(project)], env=env, check=True)
        unrelated = project / 'owner.txt'
        unrelated.write_text('preserve this file\n', encoding='utf-8')
        virtualenv = Path(tmp) / 'venv'
        venv.EnvBuilder(with_pip=True, symlinks=os.name != 'nt').create(virtualenv)
        python = virtualenv / 'bin/python'
        cli = virtualenv / 'bin/kw'
        current_cli = {}
        foreign = virtualenv / 'bin/kuwaken-unrelated'
        package = Path(subprocess.check_output([str(python), '-I', '-c',
                       'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip()) / 'kuwaken'

        wrong = Path(tmp) / wheel.name
        shutil.copyfile(wheel, wrong)
        with zipfile.ZipFile(wrong, 'a') as archive:
            archive.comment = b'wrong same-version artifact'
        with check.assertRaisesRegex(ValueError, 'unexpected wheel SHA-256'):
            install_reviewed_wheel(python, wrong, expected_digests[wheel], env, project)
        check.assertFalse(package.exists(), 'wrong wheel reached installation')

        target = ['--repo', str(project), '--target', 'agents']
        skill = project / '.agents/skills/kuwaken'

        def skill_files():
            return {p.relative_to(skill).as_posix(): sha256(p) for p in skill.rglob('*') if p.is_file()}

        foreign.write_text('not ours\n', encoding='utf-8')

        def install(artifact, source):
            # The reference is a locally built test fixture, not the authenticated ST-03 wheel. It predates the
            # kuwaken namespace, so each artifact is checked under its own package layout, and replacement or
            # rollback must leave exactly that one layout installed.
            install_reviewed_wheel(python, artifact, expected_digests[artifact], env, project)
            layout = 'kuwaken' if (source / 'kuwaken').is_dir() else 'ai_sdlc'
            other = 'ai_sdlc' if layout == 'kuwaken' else 'kuwaken'
            check.assertFalse((package.parent / other).exists(), 'replacement left the other package layout installed')
            installed = package.parent / layout / '_framework'
            for path in installed.rglob('*'):
                if path.is_file():
                    name = path.relative_to(installed)
                    check.assertEqual(path.read_bytes(), (source / name).read_bytes(), str(name))
            expected_resources = json.loads((source / 'distribution-manifest.json').read_text())['wheel_framework']
            check.assertEqual({p.relative_to(installed).as_posix() for p in installed.rglob('*') if p.is_file()},
                              set(expected_resources))
            check.assertEqual(sha256(installed / 'scripts/verify_scope.py'), FROZEN_VERIFIER)
            # Each artifact exposes exactly its own entry points; upgrade removes the old ones and rollback restores.
            table = (source / 'pyproject.toml').read_text(encoding='utf-8').split('[project.scripts]\n', 1)[1]
            declared = [row.split('=')[0].strip() for row in table.split('\n[', 1)[0].split('\n') if '=' in row]
            for name in ('kw', 'kuwaken', 'ai-sdlc', 'forgi'):
                check.assertEqual(cli.with_name(name).exists(), name in declared, name)
            for name in declared:
                subprocess.run([str(cli.with_name(name)), '--version'], env=env, cwd=project, check=True)
            check.assertEqual(foreign.read_text(), 'not ours\n', 'an unrelated executable changed')
            current_cli['path'] = cli.with_name('kw' if 'kw' in declared else declared[0])

        def init(action):
            subprocess.run([str(current_cli['path']), 'init', *target, action], env=env, cwd=project, check=True)

        def bundled(source):
            manifest = json.loads((source / 'distribution-manifest.json').read_text())['project']
            return {name: sha256(source / path) for name, path in manifest.items()}

        # Same version, same Skill payload: artifacts replace each other under one installation. A changed
        # payload must be refused without touching the installation, and moves only by uninstall and apply.
        current, previous = bundled(ROOT), bundled(reference_source)
        changed = current != previous
        # A different file set is refused on inventory first; the same files with different bytes on the version.
        conflict, other = (('installation_inventory_conflict', 'installation_version_conflict')
                           if current.keys() != previous.keys()
                           else ('installation_version_conflict', 'installation_inventory_conflict'))
        install(wheel, ROOT)
        init('--apply')
        for artifact, source in ((reference, reference_source), (wheel, ROOT)):
            install(artifact, source)
            if changed:
                before = skill_files()
                refused = subprocess.run([str(current_cli['path']), 'init', *target, '--check'], env=env, cwd=project,
                                         capture_output=True, text=True)
                check.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                check.assertIn('reason=' + conflict, refused.stdout + refused.stderr)
                check.assertNotIn('reason=' + other, refused.stdout + refused.stderr)
                check.assertEqual(skill_files(), before, 'a refused check changed the installation')
                init('--uninstall')
                init('--apply')
            init('--check')

        # Version-conflict coverage must not depend on the reference payload: same files, one recorded digest changed.
        manifest = skill / '.install-manifest.json'
        original = manifest.read_bytes()
        record = json.loads(original)
        record['files'][sorted(record['files'])[0]] = 'f' * 64
        manifest.write_text(json.dumps(record), encoding='utf-8')
        before = skill_files()
        refused = subprocess.run([str(current_cli['path']), 'init', *target, '--check'], env=env, cwd=project,
                                 capture_output=True, text=True)
        check.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        check.assertIn('reason=installation_version_conflict', refused.stdout + refused.stderr)
        check.assertNotIn('reason=installation_inventory_conflict', refused.stdout + refused.stderr)
        check.assertEqual(skill_files(), before, 'a refused check changed the installation')
        manifest.write_bytes(original)
        init('--check')

        installed_product_checks(python, current_cli['path'], tempfile.mkdtemp(dir=tmp))
        subprocess.run([str(current_cli['path']), 'init', *target, '--uninstall'], env=env, cwd=project, check=True)
        subprocess.run([str(python), '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check',
                        'uninstall', '--yes', 'kuwaken'], env=env, cwd=project, check=True)
        check.assertFalse(cli.exists())
        check.assertFalse(package.exists())
        check.assertFalse((package.parent / 'ai_sdlc').exists())
        check.assertFalse((project / '.agents/skills/kuwaken').exists())
        check.assertEqual(unrelated.read_text(), 'preserve this file\n')

    print('Offline candidate integrity and prospective replacement/rollback: PASS')
    print('Historical ST-03 upgrade, downgrade and rollback: BLOCKED (original wheel unavailable)')


class PackageDataTests(unittest.TestCase):
    def test_exact_default_and_explicit_sources(self):
        content, _ = installer.bundle_content()
        expected_refs = {
            'references/INDEX.md',
            'references/native-interaction.md',
            'references/practices/architecture-and-design.md',
            'references/practices/quality-and-security.md',
            'references/practices/reliability-and-devops.md',
            'references/use-cases/repository-audit.md',
            'references/use-cases/repository-migration.md',
            'references/use-cases/website-engineering.md',
        }
        self.assertEqual(set(content), {'SKILL.md', 'framework/README.md', 'framework/LICENSE',
                                        '.install-manifest.json', *expected_refs})
        manifest = inventory()
        self.assertEqual(set(manifest['project']), set(content) - {installer.MANIFEST})
        for target, source in manifest['project'].items():
            self.assertIn(source, manifest['wheel_framework'])
            self.assertEqual(content[target], (ROOT / source).read_bytes())
        self.assertEqual(json.loads(content[installer.MANIFEST])['format'], 2)

    def test_offline_document_links_resolve(self):
        resources = set(inventory()['wheel_framework'])
        for name in resources:
            if not name.endswith('.md') or name == 'templates/skill-outcomes-link.md':
                continue  # this stub resolves relative to its installed project destination
            for link in re.findall(r'\[[^\]\n]+\]\(([^)\s]+)\)', (ROOT / name).read_text(encoding='utf-8')):
                url = urlsplit(link)
                if not url.scheme and not url.netloc and url.path:
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
                    self.assertIn(target, resources, (name, link))

    def test_markdown_cannot_expand_install(self):
        from unittest.mock import patch
        original = installer.reference_bytes
        def with_extra_link(name):
            data = original(name)
            return data + b'\n[More](ROADMAP.md)\n' if name.endswith('/SKILL.md') else data
        with patch.object(installer, 'reference_bytes', with_extra_link):
            self.assertEqual(set(installer.payload()), set(inventory()['project']))

class VersionAndSkillTests(unittest.TestCase):
    def run_cli(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        return subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *args], cwd=ROOT, env=env,
                              capture_output=True, text=True)

    def test_version_flag(self):
        for flag in ('--version', '-V', 'version'):
            done = self.run_cli(flag)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex(done.stdout, r'^kuwaken \S+ \((source tree|installed package (?:kuwaken|forgi-sdlc|ai-sdlc-lite))\)\n$')
            self.assertEqual(done.stderr, '')
        self.assertEqual(self.run_cli('--version', 'extra').returncode, 2)
        self.assertIn('--version', self.run_cli('--help').stdout)

    def test_version_matches_pyproject_and_package_init(self):
        import kuwaken
        pyproject = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), kuwaken.__version__)
        done = self.run_cli('--version')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith(f'kuwaken {kuwaken.__version__} '), done.stdout)

    def test_distribution_keeps_its_name_and_exposes_only_kw(self):
        pyproject = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('name = "kuwaken"', pyproject)
        self.assertIn('[project.scripts]\nkw = "kuwaken.cli:main"\n\n', pyproject)

    def test_skill_names_the_cli_and_forbids_self_install(self):
        skill = (ROOT / installer.SKILL / 'SKILL.md').read_text(encoding='utf-8')
        for needle in ('kw doctor', 'matching offline wheel', 'Do not install packages',
                       'result-template', 'init --repo . --check'):
            self.assertIn(needle, skill)

    def test_real_installers_layouts_are_accepted_only_when_they_run(self):
        """Real pip and uv console scripts, executed by the real shell and kernel. Accepted implies runnable."""
        with tempfile.TemporaryDirectory(prefix='kuwaken-launch-') as tmp:
            tmp = Path(tmp).resolve()
            wheel = stand_in_wheel(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith(('PIP_', 'PYTHON', 'UV_'))}
            env.update(HOME=str(tmp / 'home'), PYTHONDONTWRITEBYTECODE='1')
            long = 'l' * 200

            def run(args, **kwargs):
                return subprocess.run([str(a) for a in args], cwd=str(tmp), capture_output=True, text=True,
                                      timeout=120, env=dict(env, **kwargs.pop('extra', {})))

            def verdict(python, **kwargs):
                done = run([python, '-I', '-c', 'from kuwaken import cli; print(cli._resolve_launcher()[1] or "OK")'],
                           **kwargs)
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout.strip()

            def runs(launcher):
                try:
                    done = run([launcher, '--version'])
                except OSError:
                    return False
                return done.returncode == 0 and done.stdout.startswith('kuwaken ')

            def pip_environment(folder):
                venv.EnvBuilder(with_pip=True, symlinks=os.name != 'nt').create(folder)
                done = run([folder / 'bin/python', '-I', '-m', 'pip', 'install', '--no-index', '--no-deps',
                            '--isolated', '--disable-pip-version-check', wheel])
                self.assertEqual(done.returncode, 0, done.stderr[-600:])
                return folder

            def check(python, launcher, expected):
                got = verdict(python)
                if expected == 'accept':
                    self.assertEqual(got, 'OK')
                    self.assertTrue(runs(launcher), launcher.read_text()[:300])
                else:
                    self.assertIn(expected, got)

            form = 'unsupported launcher form'
            # `$1` (not `$IDENT`) avoids Python 3.9 distutils.util.subst_vars while still triggering POSIX sh expansion.
            pip = {'plain': 'accept', 'a b': 'accept', 'd$1': 'accept', 'd$1 x': form, "it's": 'accept',
                   "it's x": 'accept', 'b\\s x': form, 'tick`x y': form, long: 'accept', long[:180] + '$1': form,
                   '(p)' + long[:180]: form}
            for number, (name, expected) in enumerate(pip.items()):
                with self.subTest(installer='pip', layout=name[:20] + str(len(name))):
                    where = pip_environment(tmp / 'pip' / str(number) / name / 'env')
                    check(where / 'bin/python', where / 'bin/kw', expected)
            if shutil.which('uv'):
                uv = {'plain': 'accept', 'a b': 'accept', 'd$KW x': 'accept', "it's x": 'accept', 'b\\s x': form,
                      long: 'accept', long[:180] + '$KW': 'accept'}
                for number, (name, expected) in enumerate(uv.items()):
                    with self.subTest(installer='uv', layout=name[:20] + str(len(name))):
                        folder = tmp / 'uv' / str(number) / name
                        done = run(['uv', 'tool', 'install', '--offline', '--python', sys.executable, wheel],
                                   extra={'UV_TOOL_DIR': str(folder / 'tools'), 'UV_TOOL_BIN_DIR': str(folder / 'bin'),
                                          'UV_CACHE_DIR': str(tmp / 'uvcache'), 'UV_PYTHON_DOWNLOADS': 'never'})
                        self.assertEqual(done.returncode, 0, done.stderr[-600:])
                        where = folder / 'tools' / 'kuwaken'
                        check(where / 'bin/python', where / 'bin/kw', expected)

            where = pip_environment(tmp / 'owned' / 'env')
            launcher, python = where / 'bin/kw', where / 'bin/python'
            original = launcher.read_bytes()
            body = original.split(b'\n', 1)[1]
            other = pip_environment(tmp / 'other' / 'env')
            changed = 'differs from the script the installer recorded'
            for label, data in {'copied from another installation': (other / 'bin/kw').read_bytes(),
                                'edited body': original + b'print(1)\n',
                                'foreign body': original.split(b'\n', 1)[0] + b'\nfrom kuwaken.cli import main\n',
                                'missing interpreter': b'#!/missing/python\n' + body,
                                'wrong interpreter': b'#!' + bytes(other / 'bin/python') + b'\n' + body}.items():
                with self.subTest(label):
                    launcher.write_bytes(data)
                    expected = 'does not run' if label == 'missing interpreter' else changed
                    got = verdict(python)
                    self.assertNotEqual(got, 'OK')
                    self.assertTrue(expected in got or changed in got, got)
            launcher.write_bytes(original)
            self.assertEqual(verdict(python), 'OK')
            record, = where.glob('lib/python*/site-packages/kuwaken-*.dist-info/RECORD')
            record.write_text(''.join(line if '/kw,' not in line else line.split(',')[0] + ',,\n'
                                      for line in record.read_text().splitlines(True)))
            self.assertIn('unsupported layout', verdict(python))

    def test_quickstart_documents_offline_wheel_install(self):
        guide = (ROOT / 'docs' / 'QUICKSTART.md').read_text(encoding='utf-8')
        self.assertIn('pip wheel --no-build-isolation --no-deps', guide)
        self.assertIn('pip install --no-index --no-deps', guide)

    def test_documented_requirements_file_accepts_only_the_recorded_digest(self):
        guide = (ROOT / 'docs' / 'QUICKSTART.md').read_text(encoding='utf-8')
        section = guide.split('\n## 1. Install\n', 1)[1].split('\n## ', 1)[0]
        line, = [row for row in section.splitlines() if row.startswith('/path/to/') and '--hash=sha256:' in row]
        with tempfile.TemporaryDirectory(prefix='kuwaken-hash-') as tmp:
            tmp = Path(tmp).resolve()
            wheel = tmp / 'kuwaken-2.0.0a1-py3-none-any.whl'
            info = 'kuwaken-2.0.0a1.dist-info/'
            files = {info + 'METADATA': 'Metadata-Version: 2.1\nName: kuwaken\nVersion: 2.0.0a1\n',
                     info + 'WHEEL': 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
            files[info + 'RECORD'] = ''.join(name + ',,\n' for name in list(files) + [info + 'RECORD'])
            with zipfile.ZipFile(wheel, 'w') as archive:  # a stand-in: only pip's hash enforcement is under test
                for name, body in files.items():
                    archive.writestr(name, body)
            venv.EnvBuilder(with_pip=True, symlinks=os.name != 'nt').create(tmp / 'venv')
            env = {k: v for k, v in os.environ.items() if not k.startswith(('PIP_', 'PYTHON'))}

            def install(requirement):
                (tmp / 'reviewed-requirements.txt').write_text(requirement + '\n', encoding='utf-8')
                return subprocess.run(
                    [str(tmp / 'venv/bin/python'), '-I', '-m', 'pip', 'install', '--no-index', '--no-deps', '--isolated',
                     '--disable-pip-version-check', '--require-hashes', '--force-reinstall', '-r',
                     'reviewed-requirements.txt'], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=120)
            documented = line.replace('/path/to', str(tmp))
            self.assertNotEqual(install(documented.replace('<recorded-digest>', '0' * 64)).returncode, 0)
            self.assertNotEqual(install(documented.split(' --hash=')[0]).returncode, 0)
            accepted = install(documented.replace('<recorded-digest>', sha256(wheel)))
            self.assertEqual(accepted.returncode, 0, accepted.stderr[-600:])

    def test_documented_grant_check_is_the_command_not_a_manual_comparison(self):
        guide = (ROOT / 'docs' / 'QUICKSTART.md').read_text(encoding='utf-8')
        self.assertNotIn('Compare the change with your grant', guide)
        self.assertNotIn('entries are outside the grant', guide)
        self.assertRegex(guide, r'kw verify --repo \S+ --result \S+ --mission ')
        self.assertIn('uv tool install', guide)
        self.assertIn('choose a new folder', guide)  # the pip environment must not already exist
        self.assertNotIn('grep -qx', guide)

    def test_quickstart_documents_the_same_version_skill_remedy(self):
        guide = (ROOT / 'docs' / 'QUICKSTART.md').read_text(encoding='utf-8')
        section = guide.split('\n### Existing installations\n', 1)[1].split('\n### ', 1)[0]
        for needle in ('installation_version_conflict', '--target claude-code --uninstall', '`--apply`', '`--check`',
                       '--target agents', 'installation_content_conflict', 'installation_inventory_conflict'):
            self.assertIn(needle, section)

    def test_skill_install_guidance_does_not_depend_on_unbundled_files(self):
        content, _ = installer.bundle_content()
        skill = content['SKILL.md'].decode('utf-8')
        self.assertNotIn('framework/docs/QUICKSTART.md', skill)
        self.assertIn('ask the operator for the matching offline wheel', skill)


@unittest.skipUnless(importlib.util.find_spec('setuptools'), 'setuptools is required to build the wheel')
class BuiltWheelTests(unittest.TestCase):
    def test_wheel_installs_the_skill_without_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
                '.git', '.venv', 'node_modules', '__pycache__', 'build', '*.egg-info', 'dist'))
            stale = source / 'build/lib/kuwaken/_framework/tasks/old/RESULT.md'
            stale.parent.mkdir(parents=True)
            stale.write_text('prior build residue')
            (source / 'kuwaken/local_only.py').write_text('# local build residue')
            built = subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--no-index', '--no-build-isolation', '--no-deps',
                                    '-q', '-w', str(tmp / 'dist'), str(source)], capture_output=True, text=True)
            if built.returncode != 0:
                self.fail('wheel build failed: ' + built.stderr[-600:])
            wheel = next((tmp / 'dist').glob('*.whl'))
            site = tmp / 'site'
            with zipfile.ZipFile(wheel) as archive:
                self.assertEqual([n for n in archive.namelist() if 'website' in Path(n).parts or 'node_modules' in Path(n).parts], [])
                prefix = 'kuwaken/_framework/'
                members = {n[len(prefix):] for n in archive.namelist() if n.startswith(prefix)}
                self.assertEqual(members, set(inventory()['wheel_framework']))
                self.assertNotIn('kuwaken/local_only.py', archive.namelist())
                self.assertEqual(archive.read(prefix + 'scripts/verify_scope.py'),
                                 (ROOT / 'scripts/verify_scope.py').read_bytes())
                archive.extractall(site)
            shutil.rmtree(source)  # nothing of the checkout may remain reachable
            repo = tmp / 'project'
            repo.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            env['PYTHONPATH'] = str(site)
            subprocess.run(['git', '-C', str(repo), 'init', '-q'], env=env, check=True)
            launchers = tmp / 'bin'
            launchers.mkdir()
            claude = launchers / 'claude'
            claude.write_text('#!/bin/sh\nexit 97\n')
            claude.chmod(0o755)
            env['PATH'] = str(launchers)
            for command in (['doctor'], ['--version'], ['adapter', 'validate'],
                            ['init'], ['init'],
                            ['init', '--repo', str(repo), '--target', 'claude-code', '--check']):
                command_env = env if command[0] != 'doctor' else {**env, 'PATH': os.environ['PATH']}
                done = subprocess.run([sys.executable, '-B', '-m', 'kuwaken', *command], cwd=repo, env=command_env,
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, ' '.join(command) + done.stdout + done.stderr)
            self.assertIn(b'/.claude/skills/kuwaken/\n', (repo / '.git/info/exclude').read_bytes())
            self.assertTrue((repo / '.claude' / 'skills' / 'kuwaken' / 'SKILL.md').is_file())
            self.assertTrue((repo / '.claude' / 'skills' / 'kuwaken' / 'references' / 'INDEX.md').is_file())
            self.assertTrue((repo / '.claude' / 'skills' / 'kuwaken' / 'references' / 'use-cases' / 'repository-migration.md').is_file())


class CliModuleCompletenessTests(unittest.TestCase):
    def test_every_module_reachable_from_the_cli_is_packaged(self):
        listed, seen, pending = cli_modules(), set(), ['cli', '__main__', '__init__']
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                pending.extend(imported_modules(name))
        self.assertEqual(sorted(seen - listed), [], 'imported by the CLI but missing from setup.py CLI_MODULES')
        self.assertEqual(sorted(n for n in listed if not (ROOT / 'kuwaken' / (n + '.py')).is_file()), [])

    def test_wheel_and_checkout_hash_the_same_worker_identity(self):
        # `kw worker identity` covers every kuwaken/*.py, so a module left out of the wheel changes the digest.
        self.assertEqual(sorted({p.stem for p in (ROOT / 'kuwaken').glob('*.py')} - cli_modules()), [])


@unittest.skipUnless(importlib.util.find_spec('setuptools'), 'setuptools is required to build the wheel')
def installed_mcp_checks(python, cli, tmp, env):
    """The installed product writes a project-local MCP entry that starts the installed, fixture-guarded server."""
    repo = tmp / 'mcp-repo'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=env)
    done = subprocess.run([str(cli), 'init', '--repo', str(repo), '--target', 'claude-code', '--apply'],
                          env=env, cwd=tmp, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-400:] + done.stderr[-400:]
    entry = json.loads((repo / '.mcp.json').read_bytes())['mcpServers']['kuwaken']
    assert entry['command'] == str(python) and entry['args'] == ['-I', '-m', 'kuwaken.native_mcp'], entry
    assert (repo / '.claude/skills/kuwaken/references/native-interaction.md').is_file()
    requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
                    'name': 'kuwaken_gate1_propose', 'arguments': {
                        'repo': str(repo), 'mission_dir': str(repo / '.mission'), 'mission_text': 'x',
                        'allow': ['README.md'], 'check': ['ci-gate'], 'base': 'main'}}}]
    launch = {k: v for k, v in env.items() if k != 'KUWAKEN_NATIVE_TEST_FIXTURE'}
    run = subprocess.run([entry['command'], *entry['args']], cwd=tmp, env=launch, capture_output=True, text=True,
                         timeout=120, input=''.join(json.dumps(r) + '\n' for r in requests))
    replies = {r['id']: r['result'] for r in map(json.loads, run.stdout.splitlines())}
    assert replies[1]['serverInfo']['name'] == 'kuwaken', replies[1]
    assert sorted(tool['name'] for tool in replies[2]['tools']) == [
        'kuwaken_gate1_grant', 'kuwaken_gate1_propose', 'kuwaken_gate2_accept', 'kuwaken_gate2_propose'], replies[2]
    assert replies[3]['isError'] and json.loads(replies[3]['content'][0]['text']) == {
        'reasons': ['NATIVE_FIXTURE_ONLY']}, replies[3]
    assert not (repo / '.mission').exists()


class InstalledProductTests(unittest.TestCase):
    def test_sdist_to_wheel_install_runs_preflight_without_the_checkout(self):
        with tempfile.TemporaryDirectory(prefix='kuwaken-installed-') as tmp:
            tmp = Path(tmp).resolve()
            source = tmp / 'src'
            shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
                '.git', '.venv', 'node_modules', '__pycache__', 'build', '*.egg-info', 'dist'))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'PIP_', 'PYTHON'))}
            env['PYTHONDONTWRITEBYTECODE'] = '1'

            def run(*args, cwd):
                done = subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
                self.assertEqual(done.returncode, 0, done.stdout[-600:] + done.stderr[-600:])

            run(sys.executable, '-B', '-c',
                'import sys; from setuptools.build_meta import build_sdist; build_sdist(sys.argv[1])',
                str(tmp / 'sdist'), cwd=source)
            archive, = (tmp / 'sdist').glob('*.tar.gz')
            with tarfile.open(archive) as bundle:
                bundle.extractall(tmp / 'unpacked')  # built just above from the copied tree
            unpacked, = (tmp / 'unpacked').iterdir()
            run(sys.executable, '-m', 'pip', 'wheel', '--no-index', '--no-build-isolation', '--no-deps', '-q',
                '-w', str(tmp / 'wheel'), str(unpacked), cwd=tmp)
            wheel, = (tmp / 'wheel').glob('*.whl')
            virtualenv = tmp / 'venv'
            venv.EnvBuilder(with_pip=True, symlinks=os.name != 'nt').create(virtualenv)
            install_reviewed_wheel(virtualenv / 'bin/python', wheel, sha256(wheel), env, tmp)
            # Launcher permissions come from the installing umask; the resolver accepts only what it can see is safe.
            for mask in (0o022, 0o002, 0o077):
                scoped = tmp / ('umask%03o' % mask)
                previous = os.umask(mask)
                try:
                    venv.EnvBuilder(with_pip=True, symlinks=os.name != 'nt').create(scoped)
                    install_reviewed_wheel(scoped / 'bin/python', wheel, sha256(wheel), env, tmp)
                finally:
                    os.umask(previous)
                mode = stat.S_IMODE((scoped / 'bin/kw').lstat().st_mode)
                self.assertEqual(bool(mode & 0o022), mask == 0o002, 'umask %03o gave mode %o' % (mask, mode))
                linked = tmp / ('links%03o' % mask)  # the shape `uv tool` uses: a bin directory of symlinks
                linked.mkdir()
                (linked / 'kw').symlink_to(scoped / 'bin/kw')
                for invoked in (scoped / 'bin/kw', linked / 'kw'):
                    report = subprocess.run([str(invoked), 'doctor'], cwd=tmp, env=env, capture_output=True,
                                            text=True, check=True).stdout
                    row, = [line for line in report.splitlines() if line.startswith('launcher:')]
                    expected = ('launcher: NOT_IDENTIFIED (bin/kw is writable by group or others, or owned by another '
                                'user)' if mask == 0o002 else 'launcher: OK (%s)' % (scoped / 'bin/kw'))
                    self.assertEqual(row, expected)

            shutil.rmtree(source)
            shutil.rmtree(unpacked)
            installed_product_checks(virtualenv / 'bin/python', virtualenv / 'bin/kw', tmp)
            installed_mcp_checks(virtualenv / 'bin/python', virtualenv / 'bin/kw', tmp, env)
            # The lifecycle runs from the installed package; only the test doubles are copied beside it.
            doubles = tmp / 'doubles'
            doubles.mkdir()
            for name in ('test_delivery_native_integration.py', 'test_mission_run.py'):
                shutil.copyfile(ROOT / 'tests' / name, doubles / name)
            cases = ['test_mission_run.LifecycleTests.' + name for name in (
                'test_grant_resume_accept_reaches_verified_closure_without_prompts_or_files',
                'test_unavailable_capability_hands_off_the_one_resume_command',
                'test_each_missing_retirement_prerequisite_retains_the_branch',
                'test_a_fresh_process_resumes_from_the_mission_directory_alone')]
            run(str(virtualenv / 'bin/python'), '-I', '-B', '-c',
                'import sys,sysconfig,unittest; sys.path.insert(0, sys.argv[1]); import kuwaken.mission_run as m; '
                'assert m.__file__.startswith(sysconfig.get_path("purelib")), m.__file__; '
                'r = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])); '
                'sys.exit(0 if r.wasSuccessful() and r.testsRun == len(sys.argv[2:]) else 1)',
                str(doubles), *cases, cwd=tmp)


class RepositoryPublicIdentityTest(unittest.TestCase):
    """Guard active public-facing repository files against obsolete identity regressions.

    Legitimate compatibility aliases (pyproject.toml, scripts/install_skill.py),
    frozen /1 schema identifiers, internal Python namespace (formerly ai_sdlc), and
    historical records (CHANGELOG.md, QUALIFICATION*.md, tasks/) are intentionally
    excluded from these active-surface checks.
    """

    ACTIVE_PUBLIC_DOCS = (
        '.github/ISSUE_TEMPLATE/config.yml',
        'README.md',
        'CONTRIBUTING.md',
        'SECURITY.md',
        'AGENTS.md',
        'WORKFLOW.md',
        'RESULT_CONTRACT.md',
        'VISION.md',
        'ARCHITECTURE.md',
        'docs/PUBLIC_ROADMAP.md',
        'docs/QUICKSTART.md',
        'docs/EXPERIENCE_CONTRACT.md',
        'docs/MEASUREMENT_CONTRACT.md',
        'docs/research/RESEARCH_AGENDA.md',
        'templates/RESULT.md',
        'adapters/README.md',
        'website/README.md',
        'website/scripts/brand-png.mjs',
        '.agents/skills/kuwaken/references/INDEX.md',
    )

    def test_active_public_surfaces_use_canonical_urls_and_cli(self):
        legacy_url = re.compile(
            r'https://(?:github\.com/mmontielpz/ai-sdlc-lite|mmontielpz\.github\.io/ai-sdlc-lite)\b'
        )
        legacy_cli = re.compile(
            r'\b(?:ai-sdlc|forgi)\s+(?:verify|init|baseline|doctor|result-template|status|delivery|measure|experience)\b'
        )
        legacy_heading = re.compile(
            r'^#\s+(?:Working with AI-SDLC Lite|AI-SDLC Lite\b|Agent operating contract \(FORGI\)|FORGI Contextual)',
            re.MULTILINE,
        )
        violations = []
        for rel in self.ACTIVE_PUBLIC_DOCS:
            text = (ROOT / rel).read_text(encoding='utf-8')
            for label, rx in (
                ('legacy repo/Pages URL', legacy_url),
                ('legacy primary CLI invocation', legacy_cli),
                ('obsolete public heading', legacy_heading),
            ):
                for m in rx.finditer(text):
                    line_no = text[:m.start()].count('\n') + 1
                    violations.append(f'{rel}:{line_no} [{label}] {m.group(0)!r}')
        self.assertEqual(violations, [], 'Obsolete public identity found:\n' + '\n'.join(violations))

    def test_github_security_and_readme_canonical_links(self):
        issue_cfg = (ROOT / '.github/ISSUE_TEMPLATE/config.yml').read_text(encoding='utf-8')
        self.assertIn('https://github.com/mmontielpz/kuwaken/security/advisories/new', issue_cfg)
        security = (ROOT / 'SECURITY.md').read_text(encoding='utf-8')
        self.assertIn('https://github.com/mmontielpz/kuwaken/security/advisories/new', security)
        self.assertIn('2.0.0a1', security)
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertIn('https://miguelmontiel.com/kuwaken/', readme)
        self.assertIn('kw verify --repo', readme)


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == '--verify-release-artifacts':
        verify_release_artifacts(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), sys.argv[4])
    else:
        unittest.main()
