"""Controls for change-impact decisions, browser omission and publication basis, run on the workflow's own scripts."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

import impact

ROOT = pathlib.Path(__file__).resolve().parents[1]
CI = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
PAGES = (ROOT / '.github/workflows/pages.yml').read_text(encoding='utf-8')
DIGEST = 'a' * 64


def script(workflow, name):
    """The `run: |` block of the named step, so the controls exercise the text CI executes."""
    step = workflow.split('      - name: %s\n' % name, 1)[1]
    lines = step.split('        run: |\n', 1)[1].split('\n')
    block = []
    for line in lines:
        if line and not line.startswith('          '):
            break
        block.append(line)
    return textwrap.dedent('\n'.join(block))


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'GITHUB_'))}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
    env.update(extra)
    return env


class Repository(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix='kuwaken-impact-'))
        self.addCleanup(shutil.rmtree, str(self.tmp))
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.base = self.commit({'README.md': 'rendered\n', 'docs/QUICKSTART.md': 'rendered\nnot rendered\n',
                                 'website/page.txt': 'page\n', '.gitignore': 'website/dist/\n'})

    def git(self, *args):
        done = subprocess.run(['git'] + list(args), cwd=str(self.repo), env=clean_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, files):
        for name, body in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding='utf-8')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'change')
        return self.git('rev-parse', 'HEAD')

    def run_script(self, text, cwd=None, **env):
        output = self.tmp / 'outputs'
        output.write_text('', encoding='utf-8')
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', text], cwd=str(cwd or self.repo),
                              env=clean_env(GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(self.tmp / 'summary'), **env),
                              capture_output=True, text=True, timeout=120)
        values = dict(line.split('=', 1) for line in output.read_text(encoding='utf-8').splitlines())
        return done.returncode, values, done.stdout + done.stderr


class Classification(Repository):
    def decide(self, kind, **env):
        previous = os.getcwd()
        os.chdir(str(self.repo))
        try:
            return getattr(impact, kind)(env)
        finally:
            os.chdir(previous)

    def test_website_relevance_and_browser_candidacy(self):
        self.commit({'docs/QUICKSTART.md': 'rendered\nedited\n'})
        self.assertEqual(self.decide('website', EVENT='pull_request', BASE_SHA=self.base),
                         {'relevant': 'true', 'browser_candidate': 'true'})
        for event in ('push', 'schedule', 'workflow_dispatch'):
            self.assertEqual(self.decide('website', EVENT=event, BASE_SHA=self.base)['browser_candidate'], 'false')
        for base in ('', '0' * 40):
            self.assertEqual(self.decide('website', EVENT='pull_request', BASE_SHA=base),
                             {'relevant': 'true', 'browser_candidate': 'false'})
        with self.assertRaises(subprocess.CalledProcessError):  # a failing diff fails the classification job
            self.decide('website', EVENT='pull_request', BASE_SHA='f' * 40)

    def test_guarded_paths_never_become_candidates(self):
        for name in ('website/page.txt', '.github/workflows/ci.yml', 'tests/impact.py'):
            base = self.git('rev-parse', 'HEAD')
            self.commit({name: 'changed %s\n' % name, 'README.md': 'also %s\n' % name})
            self.assertEqual(self.decide('website', EVENT='pull_request', BASE_SHA=base),
                             {'relevant': 'true', 'browser_candidate': 'false'}, name)
        base = self.git('rev-parse', 'HEAD')
        self.git('mv', 'website/page.txt', 'moved.md')  # --no-renames keeps the website side of a move visible
        self.git('commit', '-q', '-m', 'move')
        self.assertEqual(self.decide('website', EVENT='pull_request', BASE_SHA=base)['browser_candidate'], 'false')

    def test_python39_decisions(self):
        self.commit({'website/page.txt': 'x\n', 'notes.md': 'x\n'})
        self.assertEqual(self.decide('py39', EVENT='pull_request', BASE_SHA=self.base), {'py39': 'omit'})
        for env in ({'EVENT': 'schedule'}, {'CERTIFY': 'true'}, {'REF': 'refs/tags/v1'}, {'BASE_SHA': ''},
                    {'BASE_SHA': 'f' * 40}, {'BASE_SHA': self.git('rev-parse', 'HEAD')}):
            values = dict({'EVENT': 'pull_request', 'BASE_SHA': self.base}, **env)
            self.assertEqual(self.decide('py39', **values), {'py39': 'run'}, env)
        for name in ('kuwaken/x.py', 'tests/x.md', 'AGENTS.md', 'package.json', 'LICENSE'):
            base = self.git('rev-parse', 'HEAD')
            self.commit({name: 'y\n'})
            self.assertEqual(self.decide('py39', EVENT='pull_request', BASE_SHA=base), {'py39': 'run'}, name)

    def test_container_recheck_matches_the_classifier(self):
        found = re.findall(r"grep -qE '(\^\(website[^']+)'", CI)
        self.assertEqual(found, [impact.WEBSITE, impact.GUARDED])  # the static check reads the first one
        self.assertIn('run: python -B tests/impact.py py39\n', CI)
        self.assertIn('run: python3 -B tests/impact.py website\n', CI)


FAKE_NPM = '''#!/usr/bin/env bash
# Stands in for `npm run build` inside website/: renders the first line of two repository files.
test "$GITHUB_SHA" = 0000000000000000000000000000000000000000 || exit 9
test -z "${FAIL_BUILD:-}" || exit 1
mkdir -p dist
{ head -n1 ../README.md; head -n1 ../docs/QUICKSTART.md; test -z "${UNSTABLE:-}" || date +%N; } > dist/index.html
'''


class BrowserEquivalence(Repository):
    def decide(self, files, base=None, **env):
        head = self.commit(files)
        tools = self.tmp / 'bin'
        tools.mkdir(exist_ok=True)
        (tools / 'npm').write_text(FAKE_NPM, encoding='utf-8')
        (tools / 'npm').chmod(0o755)
        served = self.repo / 'website/dist'
        served.mkdir(exist_ok=True)
        (served / 'served').write_text('real build\n', encoding='utf-8')
        values = dict(CANDIDATE='true', EVENT='pull_request', BASE_SHA=base or self.base,
                      PATH='%s%s%s' % (tools, os.pathsep, os.environ['PATH']))
        values.update(env)
        code, outputs, log = self.run_script(script(CI, 'Decide whether the browser result can change'), **values)
        self.assertEqual(code, 0, log)
        # Whatever was decided, the checkout and the build the browser checks serve are the candidate's own.
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual((served / 'served').read_text(encoding='utf-8'), 'real build\n', log)
        return outputs, log

    def test_identical_output_omits_with_matching_digests(self):
        outputs, log = self.decide({'docs/QUICKSTART.md': 'rendered\nedited\n'})
        self.assertEqual(outputs['browser'], 'omitted-equivalent', log)
        self.assertEqual(outputs['base_digest'], outputs['head_digest'])
        self.assertRegex(outputs['head_digest'], '^[0-9a-f]{64}$')

    def expect_run(self, reason, files, **env):
        outputs, log = self.decide(files, **env)
        self.assertEqual(outputs, {'browser': 'run'}, log)
        self.assertIn('reason=' + reason, log)

    def test_rendered_change_runs(self):
        self.expect_run('output-differs', {'README.md': 'changed sentence\n'})

    def test_rendered_command_change_runs(self):
        self.expect_run('output-differs', {'docs/QUICKSTART.md': 'changed command\nnot rendered\n'})

    def test_guarded_paths_run(self):
        for name in ('website/page.txt', '.github/other.yml', 'tests/impact.py'):
            self.base = self.git('rev-parse', 'HEAD')
            self.expect_run('guarded-path', {name: 'z %s\n' % name})

    def test_unknown_base_and_diff_failure_run(self):
        self.expect_run('diff-failed', {'notes.md': 'a\n'}, base='f' * 40)
        self.expect_run('not-a-candidate', {'notes.md': 'b\n'}, BASE_SHA='')

    def test_other_events_and_non_candidates_run(self):
        self.expect_run('not-a-candidate', {'notes.md': 'a\n'}, EVENT='push')
        self.expect_run('not-a-candidate', {'notes.md': 'b\n'}, CANDIDATE='false')

    def test_unstable_or_failing_builds_run(self):
        self.expect_run('nondeterministic-build', {'notes.md': 'a\n'}, UNSTABLE='1')
        self.expect_run('build-failed', {'notes.md': 'b\n'}, FAIL_BUILD='1')


class Dispositions(Repository):
    def aggregate(self, **env):
        values = dict(CLASSIFY='success', RELEVANT='true', CHECKS='success', ACCEPT='skipped', EVENT='pull_request',
                      CANDIDATE='true', BROWSER='omitted-equivalent', BASE_DIGEST=DIGEST, HEAD_DIGEST=DIGEST)
        values.update(env)
        return self.run_script(script(CI, 'Aggregate an explicit website acceptance result'), **values)

    def test_authorized_dispositions(self):
        self.assertEqual(self.aggregate()[1], {'browser': 'omitted-equivalent'})
        self.assertEqual(self.aggregate(BROWSER='ran', BASE_DIGEST='', HEAD_DIGEST='')[1], {'browser': 'ran'})
        self.assertEqual(self.aggregate(RELEVANT='false', CHECKS='skipped', ACCEPT='success', BROWSER='')[1],
                         {'browser': 'not-relevant'})

    def test_forged_missing_or_inconsistent_dispositions_fail(self):
        for env in ({'EVENT': 'push'}, {'EVENT': 'schedule'}, {'CANDIDATE': 'false'}, {'HEAD_DIGEST': 'b' * 64},
                    {'BASE_DIGEST': '', 'HEAD_DIGEST': ''}, {'BROWSER': ''}, {'BROWSER': 'skipped'},
                    {'CHECKS': 'failure'}, {'CLASSIFY': 'failure'}, {'RELEVANT': 'false', 'CHECKS': 'skipped', 'ACCEPT': 'success'}):
            code, outputs, log = self.aggregate(**env)
            self.assertNotEqual(code, 0, env)
            self.assertEqual(outputs, {}, log)

    def test_required_gate_accepts_only_authorized_values(self):
        gate = script(CI, 'Single stable required check')

        def run(browser, event='pull_request', website='success'):
            return self.run_script(gate, TESTS='success', WEBSITE=website, DISTRIBUTION='success',
                                   WEBSITE_BROWSER=browser, EVENT=event)[0]
        for good in (('ran', 'push'), ('not-relevant', 'push'), ('omitted-equivalent', 'pull_request')):
            self.assertEqual(run(*good), 0, good)
        for bad in (('omitted-equivalent', 'push'), ('', 'pull_request'), ('run', 'pull_request')):
            self.assertNotEqual(run(*bad), 0, bad)
        for job in ('TESTS', 'WEBSITE', 'DISTRIBUTION'):
            values = dict(TESTS='success', WEBSITE='success', DISTRIBUTION='success', WEBSITE_BROWSER='ran', EVENT='push')
            values[job] = 'failure'
            self.assertNotEqual(self.run_script(gate, **values)[0], 0, job)


FAKE_GH = '''#!/usr/bin/env bash
case "$2" in
  */releases/tags/v1) printf 'false\\tv1\\n' ;;
  */releases/tags/annotated) printf 'false\\tannotated\\n' ;;
  */releases/tags/old) printf 'false\\told\\n' ;;
  */releases/tags/off) printf 'false\\toff\\n' ;;
  */releases/tags/draft) printf 'true\\tdraft\\n' ;;
  *) exit 1 ;;
esac
'''


class PublicationBasis(Repository):
    def setUp(self):
        super().setUp()
        self.git('tag', 'old')  # published, but main has moved past it
        main = self.commit({'notes.md': 'main\n'})
        for name in ('v1', 'draft', 'unpublished'):
            self.git('tag', name)
        self.git('tag', '-a', 'annotated', '-m', 'release')
        self.git('checkout', '-q', '--detach', self.base)
        self.commit({'notes.md': 'side\n'})
        self.git('tag', 'off')
        self.git('checkout', '-q', '--detach', main)
        self.main = main
        (self.tmp / 'bin').mkdir()
        (self.tmp / 'bin/gh').write_text(FAKE_GH, encoding='utf-8')
        (self.tmp / 'bin/gh').chmod(0o755)

    def authorize(self, tag='', reason=''):
        return self.run_script(script(PAGES, 'Require exactly one publication basis'), RELEASE_TAG=tag,
                               CORRECTION_REASON=reason, MAIN_SHA=self.main, REPOSITORY='o/r',
                               PATH='%s%s%s' % (self.tmp / 'bin', os.pathsep, os.environ['PATH']))

    def test_one_basis_publishes_the_dispatched_main_head(self):
        for request in ({'tag': 'v1'}, {'tag': 'annotated'}, {'reason': 'fix a wrong command'}):
            code, _, log = self.authorize(**request)
            self.assertEqual(code, 0, log)
            self.assertIn('Publication source %s (' % self.main, log)

    def test_every_other_request_is_refused(self):
        for request in ({}, {'reason': '   '}, {'tag': 'v1', 'reason': 'both'}, {'tag': 'draft'}, {'tag': 'unpublished'},
                        {'tag': 'old'}, {'tag': 'off'}, {'tag': '../v1'}):
            code, _, log = self.authorize(**request)
            self.assertNotEqual(code, 0, request)
            self.assertIn('publication refused', log)
            self.assertNotIn('Publication source', log)

    def test_only_the_dispatched_commit_is_checked_out(self):
        self.assertIsNone(re.search(r'^ +ref:', PAGES, re.M))
        self.assertIn('    needs: authorize\n', PAGES)


class Selection(Repository):
    """The local verification depth: deterministic, conservative, and aware of the working tree."""

    def setUp(self):
        super().setUp()
        self.base = self.commit({'tests/test_a.py': 'x\n', 'tests/test_b.py': 'x\n', 'tests/test_c.py': 'import test_a\n',
                                 'tests/helper.py': 'x\n', 'kuwaken/cli.py': 'x\n', 'kuwaken/delivery_native.py': 'x\n',
                                 'pyproject.toml': 'x\n', 'docs/NOTES.md': 'x\n', 'CHANGELOG.md': 'x\n',
                                 'examples/first/README.md': 'x\n', 'tests/test_distribution.py': 'x\n',
                                 'distribution-manifest.json': '{"wheel_framework": ["README.md", "LICENSE"]}\n'})
        cwd = os.getcwd()
        os.chdir(str(self.repo))
        self.addCleanup(os.chdir, cwd)

    def select(self, base=None):
        return impact.select(self.base if base is None else base, str(self.repo / 'tests'))

    def level(self, files, **kwargs):
        self.commit(files)
        choice = self.select(**kwargs)
        return choice['level'], choice['modules']

    def test_healthy_changes_select_the_least_covering_level(self):
        for label, files, expect in (
                ('a page', {'website/page.txt': 'y\n'}, (1, [])),
                ('inert markdown', {'docs/NOTES.md': 'y\n'}, (1, [])),
                ('one test module', {'tests/test_b.py': 'y\n'}, (1, ['test_b'])),
                ('two test modules', {'tests/test_b.py': 'y\n', 'tests/test_c.py': 'y\n'}, (1, ['test_b', 'test_c'])),
                ('markdown outside the wheel', {'CHANGELOG.md': 'y\n'}, (1, [])),
                ('a test module other tests import', {'tests/test_a.py': 'y\n'}, (2, [])),
                ('a test support file', {'tests/helper.py': 'y\n'}, (2, [])),
                ('a library module', {'kuwaken/cli.py': 'y\n'}, (3, [])),
                ('a script', {'scripts/other.py': 'y\n'}, (3, [])),
                ('a wheel resource', {'README.md': 'y\n'}, (3, [])),
                ('the distribution test', {'tests/test_distribution.py': 'y\n'}, (3, [])),
                ('a packaging input', {'MANIFEST.in': 'y\n'}, (3, [])),
                ('a path git would quote', {'.agents/caf\u00e9.md': 'y\n'}, (3, [])),
                ('delivery code', {'kuwaken/delivery_native.py': 'y\n'}, (3, [])),
                ('packaging', {'pyproject.toml': 'y\n'}, (3, [])),
                ('a workflow', {'.github/workflows/ci.yml': 'y\n'}, (3, [])),
                ('a contract', {'docs/DELIVERY_CONTRACT.md': 'y\n'}, (3, []))):
            with self.subTest(label):
                self.git('reset', '-q', '--hard', self.base)
                self.assertEqual(self.level(files), expect)

    def test_mixed_impact_takes_the_highest_level_and_modules_only_at_level_one(self):
        for label, files, expect in (
                ('markdown and a test', {'docs/NOTES.md': 'y\n', 'tests/test_b.py': 'y\n'}, (1, ['test_b'])),
                ('markdown and a support file', {'docs/NOTES.md': 'y\n', 'tests/helper.py': 'y\n'}, (2, [])),
                ('markdown and library', {'docs/NOTES.md': 'y\n', 'kuwaken/cli.py': 'y\n'}, (3, [])),
                ('a test and a support file', {'tests/test_b.py': 'y\n', 'tests/helper.py': 'y\n'}, (2, [])),
                ('a test and delivery', {'tests/test_b.py': 'y\n', 'kuwaken/delivery_native.py': 'y\n'}, (3, [])),
                ('inert and release-class', {'website/page.txt': 'y\n', 'pyproject.toml': 'y\n'}, (3, []))):
            with self.subTest(label):
                self.git('reset', '-q', '--hard', self.base)
                self.assertEqual(self.level(files), expect)

    def test_unknown_or_failing_impact_escalates_to_everything(self):
        for label, base in (('no base', ''), ('null base', '0' * 40), ('a commit that does not exist', 'f' * 40),
                            ('not a revision', 'not-a-revision'), ('a path, not a revision', 'README.md'),
                            ('an option', '--cached'), ('an option with a value', '--stat=1')):
            with self.subTest(label):
                choice = self.select(base)
                self.assertEqual((choice['level'], choice['modules']), (3, []))
                self.assertTrue(any('REQUIRED' in a and 'compatibility' in a for a in choice['advisories']))
                self.assertTrue(any('mutations' in a for a in choice['advisories']))

    def test_a_git_failure_while_listing_the_change_is_unknown_impact(self):
        real = impact.subprocess.run

        def failing(command, *args, **kwargs):
            if command[:2] == ['git', 'diff']:
                raise subprocess.CalledProcessError(128, command)
            return real(command, *args, **kwargs)
        with unittest.mock.patch.object(impact.subprocess, 'run', failing):
            choice = self.select()
        self.assertEqual((choice['level'], choice['modules']), (3, []))

    def test_no_change_runs_only_the_invariants(self):
        choice = self.select()
        self.assertEqual((choice['level'], choice['modules'], choice['advisories']), (1, [], []))

    def test_the_working_tree_is_part_of_the_change(self):
        (self.repo / 'docs/NOTES.md').write_text('y\n', encoding='utf-8')  # unstaged, tracked
        self.assertEqual(self.select()['level'], 1)
        (self.repo / 'tests/helper.py').write_text('y\n', encoding='utf-8')
        self.assertEqual(self.select()['level'], 2)
        self.git('add', 'tests/helper.py')  # staged
        self.assertEqual(self.select()['level'], 2)
        (self.repo / 'tests').joinpath('other_helper.py').write_text('y\n', encoding='utf-8')  # untracked
        self.assertIn('tests/other_helper.py: full suite', self.select()['reasons'])
        (self.repo / 'kuwaken/delivery_native.py').write_text('y\n', encoding='utf-8')
        self.assertEqual(self.select()['level'], 3)
        (self.repo / 'tests/test_b.py').unlink()  # a deleted test module cannot be selected: full suite
        self.assertIn('tests/test_b.py: full suite', self.select()['reasons'])
        self.assertEqual(impact.changed(self.base), [])  # the hosted decisions still read only commits

    def test_a_staged_change_survives_restoring_the_working_copy(self):
        (self.repo / 'kuwaken/cli.py').write_text('y\n', encoding='utf-8')
        self.git('add', 'kuwaken/cli.py')
        (self.repo / 'kuwaken/cli.py').write_text('x\n', encoding='utf-8')  # the working copy matches the base again
        self.assertEqual(self.select()['level'], 3)

    def test_a_deleted_inert_file_is_not_inert(self):
        for path in ('examples/first/README.md', 'docs/NOTES.md'):
            with self.subTest(path):
                self.git('reset', '-q', '--hard', self.base)
                (self.repo / path).unlink()
                self.assertEqual(self.select()['level'], 2)

    def test_an_unreadable_manifest_is_unknown_impact(self):
        (self.repo / 'distribution-manifest.json').write_text('not json', encoding='utf-8')
        choice = self.select()
        self.assertEqual((choice['level'], choice['modules']), (3, []))
        self.assertIn('impact unknown', choice['reasons'][0])

    def test_persistent_contracts_and_guarantee_predicates_are_reported_not_run(self):
        self.commit({'kuwaken/delivery_native.py': 'y\n'})
        advisories = ' '.join(self.select()['advisories'])
        self.assertIn('compatibility', advisories)
        self.assertIn('mutations', advisories)
        self.git('reset', '-q', '--hard', self.base)
        self.commit({'kuwaken/cli.py': 'y\n'})
        self.assertEqual(self.select()['advisories'], [])
        self.git('reset', '-q', '--hard', self.base)
        self.commit({'pyproject.toml': 'y\n'})
        self.assertEqual(self.select()['advisories'], [])  # packaging is not a persistent contract

    def test_the_hosted_decisions_are_unchanged_by_the_selection_code(self):
        self.commit({'kuwaken/cli.py': 'y\n'})
        env = {'BASE_SHA': self.base, 'EVENT': 'pull_request'}
        self.assertEqual(impact.py39(env), {'py39': 'run'})
        self.assertEqual(impact.website(env)['relevant'], 'false')


class AutoRunner(Repository):
    """`run.py --level auto --base SHA` executes exactly the selected existing verification."""

    def setUp(self):
        super().setUp()
        import run
        self.run_module = run
        self.base = self.commit({'tests/test_a.py': 'x\n', 'tests/helper.py': 'x\n', 'kuwaken/cli.py': 'x\n',
                                 'pyproject.toml': 'x\n', 'distribution-manifest.json': '{"wheel_framework": []}\n'})
        cwd = os.getcwd()
        os.chdir(str(self.repo))
        self.addCleanup(os.chdir, cwd)

    def main(self, *argv):
        calls = {'suite': [], 'release': 0}

        def suite(tests_dir, jobs, modules, skips, exact, only=None, out=None):
            calls['suite'].append(only)
            return []

        def release(root):
            calls['release'] += 1
            return 0
        with unittest.mock.patch.object(self.run_module, 'run_suite', suite), \
                unittest.mock.patch.object(self.run_module, 'release', release), \
                unittest.mock.patch('sys.stdout', new_callable=__import__('io').StringIO) as out:
            code = self.run_module.main(list(argv))
        return code, calls, out.getvalue()

    def test_each_selected_level_runs_the_existing_execution(self):
        self.commit({'tests/test_a.py': 'y\n'})
        code, calls, out = self.main('--level', 'auto', '--base', self.base, '--tests-dir', str(self.repo / 'tests'))
        self.assertEqual((code, calls['suite'], calls['release']), (0, [['test_experience_cli', 'test_verify_scope', 'test_a']], 0))
        self.assertIn('SELECTED: level=1 modules=test_a', out)
        self.commit({'tests/helper.py': 'y\n'})
        code, calls, out = self.main('--level', 'auto', '--base', self.base)
        self.assertEqual((code, calls['suite'], calls['release']), (0, [None], 0))
        self.commit({'pyproject.toml': 'y\n'})
        code, calls, out = self.main('--level', 'auto', '--base', self.base)
        self.assertEqual((code, calls['suite'], calls['release']), (0, [None], 1))
        self.assertIn('pyproject.toml: release-class', out)

    def test_unknown_impact_runs_everything_and_says_what_it_does_not_run(self):
        code, calls, out = self.main('--level', 'auto', '--base', 'f' * 40)
        self.assertEqual((code, calls['suite'], calls['release']), (0, [None], 1))
        self.assertIn('NOT RUN HERE: historical compatibility reader: REQUIRED', out)

    def test_a_failing_selected_suite_fails_and_the_explicit_levels_are_unchanged(self):
        with unittest.mock.patch.object(self.run_module, 'run_suite', lambda *a, **k: ['x failed']), \
                unittest.mock.patch('sys.stderr', new_callable=__import__('io').StringIO):
            self.assertEqual(self.run_module.main(['--level', 'auto', '--base', self.base]), 1)
        code, calls, _ = self.main('--level', '3')
        self.assertEqual((code, calls['suite'], calls['release']), (0, [None], 1))
        code, calls, _ = self.main()
        self.assertEqual((calls['suite'], calls['release']), ([None], 0))
        for spelling in ('02', '+2'):  # the explicit level keeps accepting every integer spelling
            self.assertEqual(self.main('--level', spelling)[1]['suite'], [None], spelling)

    def test_the_hosted_policy_flag_is_refused_even_when_the_selection_is_the_full_suite(self):
        self.commit({'tests/helper.py': 'y\n'})  # selects level 2, the only level --ci accepts
        with unittest.mock.patch('sys.stderr', new_callable=__import__('io').StringIO), \
                self.assertRaises(SystemExit) as caught:
            self.run_module.main(['--level', 'auto', '--base', self.base, '--ci'])
        self.assertEqual(caught.exception.code, 2)

    def test_invalid_combinations_are_refused(self):
        for argv in (['--level', 'auto'], ['--level', 'auto', '--base', self.base, 'test_a'],
                     ['--level', 'auto', '--base', self.base, '--ci'],
                     ['--level', 'auto', '--base', self.base, '--release'], ['--level', '2', '--base', self.base],
                     ['--level', '2', '--base='], ['--level', 'auto', '--base='], ['--level', 'four']):
            with self.subTest(argv=argv):
                with unittest.mock.patch('sys.stderr', new_callable=__import__('io').StringIO), \
                        self.assertRaises(SystemExit) as caught:
                    self.run_module.main(argv)
                self.assertEqual(caught.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
