"""Deterministic test runner, parallel by module. Standard library only; run from the repository root.

    python -B tests/run.py                       L2: full regression (before delivery, and in required CI)
    python -B tests/run.py --level 1 test_cli    L1: the named modules plus fixed invariants and the diff check
    python -B tests/run.py --level 3             L3: L2 plus release artifact and installation lifecycle verification
    python -B tests/run.py --release             release artifact and installation lifecycle verification alone
    python -B tests/run.py --level auto --base SHA   the least of these that covers the change from SHA

Run --level 3 or --release before delivery when a change touches bundled resources, the Skill, packaging, the
installer, delivery or mission code, the verifier, contracts or CI. When in doubt, run it. L3 certification also
needs Python 3.9, security review and provider qualification; this runner does not perform or claim them.

--ci applies the hosted policy: Copilot absent, UPDATE_GOLDEN unset and exactly the expected skips. Otherwise
only the expected skips are tolerated. There are no retries: any failure, crash or coverage difference fails.
"""
import argparse
import collections
import concurrent.futures
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

# Deleting or renaming a test module must be a reviewed change to this list.
# New modules need not be listed; they are reported and must still pass.
EXPECTED_MODULES = frozenset((
    'test_adapter_contract', 'test_autonomous_governance_dev3', 'test_cli', 'test_codex_adapter',
    'test_controlled_autonomy', 'test_delivery', 'test_delivery_execute_cli', 'test_delivery_executor',
    'test_delivery_native_integration', 'test_delivery_recover_cli', 'test_delivery_reporting',
    'test_distribution', 'test_experience_cli', 'test_experience_events', 'test_experience_journal',
    'test_experience_record', 'test_experience_record_verify', 'test_first_five_minutes', 'test_godot_adapter',
    'test_impact',
    'test_init', 'test_init_claude_target', 'test_init_journal', 'test_init_task_targets', 'test_install_skill',
    'test_installer_recovery', 'test_micro_cycles', 'test_native_git', 'test_result_template',
    'test_verify_contract', 'test_verify_foundation', 'test_verify_scope', 'test_verify_summary',
    'test_adaptive_methodology', 'test_forgi_migration', 'test_m04_onboarding', 'test_measurement',
    'test_mission', 'test_mission_run', 'test_knowledge_foundation', 'test_measurement_review',
    'test_verification_study', 'test_verify_cross_agent', 'test_runner',
))
EXPECTED_SKIPS = frozenset((
    'test_install_skill.InstallerTests.test_native_cli_discovery_and_rollback',
    'test_install_skill.InstallerTests.test_native_cli_recognizes_isolated_sandbox_settings',
))
INVARIANTS = ('test_experience_cli', 'test_verify_scope')
SLOW_FIRST = ('test_install_skill', 'test_cli', 'test_experience_journal', 'test_distribution',
              'test_result_template', 'test_mission_run', 'test_init_task_targets', 'test_verify_scope')
REFERENCE_SHA = 'ba2d5835b87fc568ffb5c4761710938fa6a8d25f'
MODULE_TIMEOUT = 600


def walk(items):
    for item in items:
        if isinstance(item, unittest.TestSuite):
            yield from walk(item)
        else:
            yield item


class RecordingResult(unittest.TextTestResult):
    # One clock per test around the existing result callbacks. setUp and tearDown stay inside that interval.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started, self.seconds = [], 0.0
        self._t0 = None

    def startTest(self, test):
        self.started.append(test.id())
        self._t0 = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        try:
            super().stopTest(test)
        finally:
            if self._t0 is not None:
                self.seconds += time.monotonic() - self._t0
                self._t0 = None


def worker(tests_dir, module, report):
    """Run one module in this process and write what actually ran."""
    suite = unittest.TestLoader().discover(tests_dir, pattern=module + '.py')
    result = unittest.TextTestRunner(verbosity=2, resultclass=RecordingResult).run(suite)
    usage = {}
    try:
        import resource
        own, children = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        usage = dict(cpu=own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime,
                     max_rss=max(own.ru_maxrss, children.ru_maxrss))
    except ImportError:
        pass
    value = dict(module=module, started=result.started, run=result.testsRun, seconds=result.seconds,
                 skipped=[test.id() for test, _ in result.skipped], successful=result.wasSuccessful(),
                 expected_failures=len(result.expectedFailures), usage=usage)
    partial = report + '.partial'
    with open(partial, 'w', encoding='utf-8') as stream:
        json.dump(value, stream)
    os.replace(partial, report)
    return 0 if result.wasSuccessful() else 1


def _run_module(tests_dir, module, folder):
    report = os.path.join(folder, module + '.json')
    command = [sys.executable, '-B', os.path.abspath(__file__), '--worker', module, '--report', report,
               '--tests-dir', tests_dir]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    try:
        done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=MODULE_TIMEOUT)
        code, output = done.returncode, done.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired as error:
        code, output = None, (error.output or b'').decode('utf-8', 'replace') + '\nMODULE TIMEOUT\n'
    try:
        with open(report, encoding='utf-8') as stream:
            value = json.load(stream)
    except (OSError, ValueError):
        value = None
    return module, code, output, value


def run_suite(tests_dir, jobs, expected_modules, expected_skips, exact_skips, only=None, out=None):
    """Return the list of problems; an empty list is the only success."""
    out = out or sys.stdout
    began = time.monotonic()
    cases = list(walk(unittest.TestLoader().discover(tests_dir)))
    if not cases:
        return ['No tests discovered']
    ids = collections.defaultdict(list)
    for case in cases:
        ids[case.id().split('.')[0]].append(case.id())
    missing = sorted(set(expected_modules) - set(ids))
    if missing:
        return ['Expected test modules contributing no tests: ' + ', '.join(missing)]
    silent = sorted({p.stem for p in pathlib.Path(tests_dir).glob('test_*.py')} - set(ids))
    if silent:
        return ['Test modules on disk contributing no tests: ' + ', '.join(silent)]
    broken = sorted(set(ids) - {p.stem for p in pathlib.Path(tests_dir).glob('test*.py')})
    if broken:
        return ['Discovery failed: ' + ', '.join(case for name in broken for case in ids[name])]
    extra = sorted(set(ids) - set(expected_modules))
    if extra and only is None:
        print('NOTICE: modules not in expected_modules (consider adding): ' + ', '.join(extra), file=out)
    if only is None:
        selected = set(ids)
    else:
        unknown = sorted(set(only) - set(ids))
        if unknown:
            return ['Unknown test modules: ' + ', '.join(unknown)]
        selected = set(only)
    order = sorted(selected, key=lambda name: (SLOW_FIRST.index(name) if name in SLOW_FIRST else len(SLOW_FIRST), name))
    problems, reports = [], {}
    with tempfile.TemporaryDirectory(prefix='kuwaken-run-') as folder:
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(_run_module, tests_dir, name, folder) for name in order]
            for future in concurrent.futures.as_completed(futures):
                name, code, output, value = future.result()
                out.write(output)
                out.flush()
                if value is None:
                    problems.append('worker produced no report: %s exit=%s' % (name, code))
                    continue
                reports[name] = value
                if code != 0 or not value['successful']:
                    problems.append('failures, errors or unexpected successes: %s exit=%s' % (name, code))
                if sorted(value['started']) != sorted(ids[name]) or value['run'] != len(ids[name]):
                    # A class-level skip reports without starting its tests; anything else is lost coverage.
                    absent = set(ids[name]) - set(value['started'])
                    problems.append('ran %d of %d discovered tests in %s (%d never started)'
                                    % (value['run'], len(ids[name]), name, len(absent)))
                if value['expected_failures']:
                    problems.append('expected failures are not allowed: ' + name)
    skipped = {test for value in reports.values() for test in value['skipped']}
    wanted = {test for test in expected_skips if test.split('.')[0] in selected}
    unexpected = (skipped ^ wanted) if exact_skips else (skipped - wanted)
    if unexpected:
        problems.append('unexpected skip set: %s' % sorted(unexpected))
    discovered = sum(len(ids[name]) for name in selected)
    ran = sum(value['run'] for value in reports.values())
    if ran != discovered:
        problems.append('ran %d of %d discovered tests' % (ran, discovered))
    print('Discovered=%d Run=%d Skipped=%d Modules=%d' % (discovered, ran, len(skipped), len(selected)), file=out)
    print('Native runtime qualification: NOT_RUN', file=out)
    print('MODULE_PROFILE_BEGIN', file=out)
    for name in sorted(reports):
        print('MODULE_SECONDS %s %.6f' % (name, reports[name]['seconds']), file=out)
    print('MODULE_PROFILE_END', file=out)
    slowest = sorted(reports, key=lambda name: (-reports[name]['seconds'], name))[:10]
    print('SLOWEST ' + ', '.join('%s=%.3fs' % (name, reports[name]['seconds']) for name in slowest), file=out)
    usage = [value['usage'] for value in reports.values() if value['usage']]
    print('RESOURCE jobs=%d wall_seconds=%.1f worker_cpu_seconds=%s max_process_rss_kib=%s'
          % (jobs, time.monotonic() - began,
             '%.1f' % sum(u['cpu'] for u in usage) if usage else 'UNKNOWN',
             max(u['max_rss'] for u in usage) if usage else 'UNKNOWN'), file=out)
    return problems


def _bytes(command, **kwargs):
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, **kwargs).stdout


def release(root):
    """Build wheel, sdist, rebuilt wheel and the reference wheel from this worktree and verify their lifecycle."""
    os.umask(0o022)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'PIP_', 'PYTHON'))}
    env.update(PYTHONDONTWRITEBYTECODE='1', PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX='1', PYTHONHASHSEED='0', TZ='UTC')
    git = ['git', '-C', str(root)]
    env['SOURCE_DATE_EPOCH'] = _bytes(git + ['show', '-s', '--format=%ct', 'HEAD'], env=env).decode().strip()
    with tempfile.TemporaryDirectory(prefix='kuwaken-l3-') as folder:
        folder = pathlib.Path(folder)
        source, reference, unpacked, out = (folder / n for n in ('source', 'reference', 'unpacked', 'dist'))
        for path in (source, reference, unpacked, out / 'wheel', out / 'sdist', out / 'rebuilt',
                     out / 'prospective-baseline'):
            path.mkdir(parents=True)
        listed = _bytes(git + ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], env=env)
        for name in listed.decode().split('\0'):
            if name and (root / name).is_file():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(root / name), str(source / name), follow_symlinks=False)
        archive = _bytes(git + ['archive', REFERENCE_SHA], env=env)
        subprocess.run(['tar', '-x', '-C', str(reference)], input=archive, check=True)

        def build(tree, kind, target):
            code = 'from setuptools.build_meta import build_%s as b; import sys; b(sys.argv[1])' % kind
            subprocess.run([sys.executable, '-B', '-c', code, str(target)], cwd=str(tree), env=env, check=True,
                           stdout=subprocess.DEVNULL)

        build(source, 'wheel', out / 'wheel')
        build(source, 'sdist', out / 'sdist')
        subprocess.run(['tar', '-xzf', str(next((out / 'sdist').iterdir())), '-C', str(unpacked)], check=True)
        build(next(unpacked.iterdir()), 'wheel', out / 'rebuilt')
        build(reference, 'wheel', out / 'prospective-baseline')
        code = ('import sys, pathlib; sys.path.insert(0, "tests"); import test_distribution as t; '
                'out = pathlib.Path(sys.argv[1]); w = next((out / "wheel").glob("*.whl")); '
                'print("wheel_sha256", t.sha256(w)); t.verify_release_artifacts(out, pathlib.Path(sys.argv[2]), t.sha256(w))')
        return subprocess.run([sys.executable, '-B', '-c', code, str(out), str(reference)], cwd=str(root),
                              env=env).returncode


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('modules', nargs='*', help='test modules, for --level 1')
    parser.add_argument('--level', type=lambda v: v if v == 'auto' else int(v), choices=(1, 2, 3, 'auto'), default=2)
    parser.add_argument('--base', help='with --level auto: the commit the change is measured from')
    parser.add_argument('--jobs', type=int, default=min(os.cpu_count() or 1, 8), help='parallel modules')
    parser.add_argument('--ci', action='store_true')
    parser.add_argument('--release', action='store_true')
    parser.add_argument('--tests-dir', default='tests', help=argparse.SUPPRESS)
    parser.add_argument('--worker', help=argparse.SUPPRESS)
    parser.add_argument('--report', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        return worker(args.tests_dir, args.worker, args.report)
    if args.jobs < 1:
        parser.error('--jobs must be at least 1')
    if args.level == 'auto':
        if not args.base or args.modules or args.ci or args.release:
            parser.error('--level auto needs --base and takes no modules, --ci or --release')
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        import impact
        choice = impact.select(args.base, args.tests_dir)
        print('SELECTED: level=%d modules=%s' % (choice['level'], ','.join(choice['modules']) or '-'))
        for line in choice['reasons'] + ['NOT RUN HERE: ' + a for a in choice['advisories']]:
            print('  ' + line)
        args.level, args.modules = choice['level'], choice['modules']
    elif args.base is not None:
        parser.error('--base is only for --level auto')
    if args.modules and args.level != 1:
        parser.error('naming modules selects part of the suite and requires --level 1')
    if args.ci and (args.level != 2 or args.release):
        parser.error('--ci runs the full suite only')
    root = pathlib.Path.cwd()
    if args.release:
        if args.modules:
            parser.error('--release takes no modules')
        return release(root)
    # No native-agent installation/authentication or inference in the hosted job.
    if args.ci and (shutil.which('copilot') or os.environ.get('UPDATE_GOLDEN')):
        print('Copilot must be absent and UPDATE_GOLDEN unset', file=sys.stderr)
        return 1
    only = None
    if args.level == 1:
        only = list(dict.fromkeys(list(INVARIANTS) + [m[:-3] if m.endswith('.py') else m
                                                      for m in (pathlib.Path(n).name for n in args.modules)]))
    problems = run_suite(args.tests_dir, args.jobs, EXPECTED_MODULES, EXPECTED_SKIPS, args.ci, only)
    if args.level == 1 and subprocess.run(['git', 'diff', '--check', 'HEAD']).returncode != 0:
        problems.append('git diff --check failed')
    sys.stdout.flush()
    if problems:
        print('RESULT: FAIL level=%d: %s' % (args.level, '; '.join(problems)), file=sys.stderr)
        return 1
    print('RESULT: PASS level=%d%s' % (args.level, ' (partial suite)' if only is not None else ''))
    if args.level == 3:
        return release(root)
    return 0


if __name__ == '__main__':
    # Match `python -` from the repository root, which is how the suite has always been imported.
    sys.path[0] = os.getcwd()
    sys.exit(main(sys.argv[1:]))
