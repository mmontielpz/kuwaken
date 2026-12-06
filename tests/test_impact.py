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


class DistributionArtifactSelection(Repository):
    SHA = 'c' * 40
    RUN = '123456'

    def setUp(self):
        super().setUp()
        self.root = self.tmp / 'runner' / 'distribution-comparison'
        self.root.mkdir(parents=True)
        self.script = script(CI, 'Select latest valid distribution artifacts for this run')

    def artifact(self, builder, attempt, run=None, run_attempt=None, sha=None):
        directory = self.root / ('distribution-%s-%s' % (builder, attempt))
        directory.mkdir()
        (directory / 'run.txt').write_text('run=%s\nattempt=%s\nbuilder=%s\n' % (
            run or self.RUN, run_attempt or attempt, builder), encoding='utf-8')
        (directory / 'source.txt').write_text((sha or self.SHA) + '\nmore\n', encoding='utf-8')
        (directory / 'build-inputs.txt').write_text('inputs\n', encoding='utf-8')
        (directory / 'artifacts.sha256').write_text('', encoding='utf-8')
        return directory

    def select(self, attempt, **override):
        env = dict(DISTRIBUTION='success', BUILD_SHA=self.SHA, GITHUB_RUN_ID=self.RUN, GITHUB_RUN_ATTEMPT=str(attempt),
                   RUNNER_TEMP=str(self.tmp / 'runner'))
        env.update(override)
        return self.run_script(self.script, **env)

    def accepted(self, attempt, first, second):
        code, values, log = self.select(attempt)
        self.assertEqual(code, 0, log)
        self.assertEqual(values, {'first': first, 'second': second})

    def refused(self, attempt, **override):
        code, values, log = self.select(attempt, **override)
        self.assertNotEqual(code, 0, log)
        self.assertEqual(values, {})

    def test_first_attempt(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.accepted(1, 'distribution-1-1', 'distribution-2-1')

    def test_partial_rerun_reuses_the_first_attempt(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.accepted(2, 'distribution-1-1', 'distribution-2-1')

    def test_mixed_builder_attempts(self):
        for builder, attempt in ((1, 1), (2, 1), (2, 2)):
            self.artifact(builder, attempt)
        self.accepted(2, 'distribution-1-1', 'distribution-2-2')

    def test_full_rerun_prefers_the_latest_attempt(self):
        for builder, attempt in ((1, 1), (2, 1), (1, 3), (2, 3)):
            self.artifact(builder, attempt)
        self.accepted(3, 'distribution-1-3', 'distribution-2-3')

    def test_numeric_not_lexical_attempt_order(self):
        for builder in (1, 2):
            self.artifact(builder, 9)
            self.artifact(builder, 10)
        self.accepted(10, 'distribution-1-10', 'distribution-2-10')

    def test_unsuccessful_distribution_is_refused(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.refused(1, DISTRIBUTION='failure')
        self.refused(1, DISTRIBUTION='skipped')

    def test_invalid_latest_artifact_never_falls_back(self):
        for builder, attempt in ((1, 1), (2, 1), (1, 2), (2, 2)):
            self.artifact(builder, attempt)
        (self.root / 'distribution-2-2' / 'run.txt').write_text('run=%s\nattempt=1\nbuilder=2\n' % self.RUN, encoding='utf-8')
        self.refused(2)
        (self.root / 'distribution-2-2' / 'run.txt').write_text('run=%s\nattempt=2\nbuilder=2\n' % self.RUN, encoding='utf-8')
        (self.root / 'distribution-1-2' / 'artifacts.sha256').unlink()
        self.refused(2)

    def test_missing_builder_is_refused(self):
        self.artifact(1, 1)
        self.refused(1)

    def test_identity_mismatches_are_refused(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.refused(1, GITHUB_RUN_ID='654321')
        self.refused(1, BUILD_SHA='d' * 40)
        self.refused(1, BUILD_SHA='C' * 40)
        self.refused(1, GITHUB_RUN_ID='0')
        self.refused(0)

    def test_metadata_mismatches_are_refused(self):
        for builder, attempt, run_attempt in ((1, 1, 2), (2, 1, 2)):
            with self.subTest(builder=builder):
                self.setUp()
                self.artifact(1, 1, run_attempt=run_attempt if builder == 1 else None)
                self.artifact(2, 1, run_attempt=run_attempt if builder == 2 else None)
                self.refused(1)
        self.setUp()
        self.artifact(1, 1)
        self.artifact(2, 1)
        (self.root / 'distribution-2-1' / 'run.txt').write_text('run=%s\nattempt=1\nbuilder=1\n' % self.RUN, encoding='utf-8')
        self.refused(1)
        (self.root / 'distribution-2-1' / 'run.txt').write_text('run=%s\nattempt=1\nbuilder=2\nextra\n' % self.RUN, encoding='utf-8')
        self.refused(1)

    def test_attempt_above_the_current_attempt_is_refused(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.artifact(2, 2)
        self.refused(1)

    def test_stray_or_malformed_entries_are_refused(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        for name in ('distribution-3-1', 'distribution-1-0', 'distribution-1-01', 'distribution-1-1x', 'stray'):
            with self.subTest(name=name):
                (self.root / name).mkdir()
                self.refused(1)
                (self.root / name).rmdir()
        (self.root / 'stray.txt').write_text('x', encoding='utf-8')
        self.refused(1)

    def test_symlinks_are_refused(self):
        self.artifact(1, 1)
        real = self.artifact(2, 1)
        self.accepted(1, 'distribution-1-1', 'distribution-2-1')
        for name in ('run.txt', 'source.txt', 'build-inputs.txt', 'artifacts.sha256'):
            with self.subTest(name=name):
                target = real / name
                saved = target.read_text(encoding='utf-8')
                target.unlink()
                (self.tmp / 'elsewhere').write_text(saved, encoding='utf-8')
                target.symlink_to(self.tmp / 'elsewhere')
                self.refused(1)
                target.unlink()
                target.write_text(saved, encoding='utf-8')
        real.rename(self.tmp / 'moved')
        real.symlink_to(self.tmp / 'moved', target_is_directory=True)
        self.refused(1)

    def test_symlinked_root_is_refused(self):
        self.artifact(1, 1)
        self.artifact(2, 1)
        self.root.rename(self.tmp / 'moved-root')
        self.root.symlink_to(self.tmp / 'moved-root', target_is_directory=True)
        self.refused(1)


if __name__ == '__main__':
    unittest.main()
