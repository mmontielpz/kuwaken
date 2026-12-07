"""Change-impact decisions for required CI. Standard library only; reads Git, writes GITHUB_OUTPUT.

  python -B tests/impact.py py39      py39=run|omit
  python -B tests/impact.py website   relevant=true|false, browser_candidate=true|false

select() chooses the local verification depth for `tests/run.py --level auto --base SHA`. It never narrows the
hosted checks: CI runs the full suite whatever it returns.

An unknown base selects everything. browser_candidate only allows the website job to *compare* builds;
the browser checks are omitted solely when base and head produce identical output (.github/workflows/ci.yml).
"""
import json
import os
import re
import subprocess
import sys

# The website job repeats this expression inside its container; tests/test_impact.py holds the two equal.
WEBSITE = (r'^(website/|\.agents/skills/kuwaken/references/|docs/(QUICKSTART|PUBLIC_ROADMAP)\.md$|docs/research/'
           r'|examples/|adapters/|scripts/verify_scope\.py$|tests/impact\.py$'
           r'|(README|WORKFLOW|VISION|ARCHITECTURE|RESULT_CONTRACT|SECURITY|QUALIFICATION|QUALIFICATION_MATRIX'
           r'|CONTRIBUTING)\.md$|LICENSE$|pyproject\.toml$|\.github/workflows/(ci|pages)\.yml$)')
# Changes that always run the browser checks: their sources, tests, toolchain, workflows and this classifier.
GUARDED = r'^(website/|\.github/|tests/impact\.py$)'

MANIFESTS = {'pyproject.toml', 'setup.py', 'setup.cfg', 'Pipfile', 'poetry.lock', 'package.json',
             'package-lock.json', 'requirements.txt', 'requirements-dev.txt'}
GOVERNANCE = {'AGENTS.md', 'CLAUDE.md', 'WORKFLOW.md', 'RESULT_CONTRACT.md', 'SECURITY.md', 'QUALIFICATION.md',
              'QUALIFICATION_MATRIX.md', 'CONTRIBUTING.md', 'ARCHITECTURE.md', 'VISION.md', 'SKILL.md'}
SENSITIVE = ('.github/', '.agents/', 'scripts/', 'tests/', 'docs/release/', 'docs/product/')


def changed(base, worktree=False):
    """Changed paths from base to HEAD, or None when the base is unknown. A failing diff raises.

    With worktree, every change counts: committed, staged, unstaged and untracked; a base that is not a revision
    raises.
    Paths are NUL-delimited, so no name is quoted or escaped."""
    if not base or base == '0' * 40:
        return None
    if not worktree:
        done = subprocess.run(['git', 'diff', '--name-only', '--no-renames', base, 'HEAD'],
                              check=True, text=True, capture_output=True)
        return [line for line in done.stdout.splitlines() if line]
    if base.startswith('-'):
        return None
    paths = set()
    for command in (['diff', '--cached', '--name-only', '--no-renames', '-z', base, '--'],  # committed and staged
                    ['diff', '--name-only', '--no-renames', '-z', '--'],  # unstaged
                    ['ls-files', '--others', '--exclude-standard', '-z']):  # untracked
        done = subprocess.run(['git'] + command, check=True, capture_output=True)
        paths.update(name.decode('utf-8', 'surrogateescape') for name in done.stdout.split(b'\0') if name)
    return sorted(paths)


def sensitive(path):
    name = path.rsplit('/', 1)[-1]
    return (path.endswith(('.py', '.sh', '.bash')) or name in MANIFESTS or name.startswith('requirements')
            or name in GOVERNANCE or path.startswith(SENSITIVE))


def py39(env):
    """Python 3.9 is omitted only for a known, non-empty change made of website files and inert Markdown."""
    if (env.get('EVENT') == 'schedule' or env.get('CERTIFY') == 'true'
            or env.get('REF', '').startswith('refs/tags/')):
        return {'py39': 'run'}
    try:
        paths = changed(env.get('BASE_SHA', ''))
    except subprocess.CalledProcessError:
        paths = None
    omit = bool(paths) and all(not sensitive(p) and (p.startswith('website/') or p.endswith('.md')) for p in paths)
    return {'py39': 'omit' if omit else 'run'}


def website(env):
    paths = changed(env.get('BASE_SHA', ''))
    relevant = paths is None or any(re.search(WEBSITE, p) for p in paths)
    candidate = bool(env.get('EVENT') == 'pull_request' and relevant and paths
                     and not any(re.search(GUARDED, p) for p in paths))
    return {'relevant': str(relevant).lower(), 'browser_candidate': str(candidate).lower()}


# Local selection. Delivery, mission, verifier, installer, packaging, contract and CI changes need the release check
# (tests/run.py documents this). Persistent contracts also need the historical compatibility reader, and changed
# guarantee predicates need targeted mutations; this runner reports both and runs neither.
RELEASE = (r'^(kuwaken/|scripts/|\.agents/|adapters/|templates/|pyproject\.toml|setup\.(py|cfg)|MANIFEST\.in'
           r'|distribution-manifest\.json|\.github/|RESULT_CONTRACT\.md|docs/[A-Z_]+_CONTRACT\.md|docs/.*\.schema\.json'
           r'|tests/test_distribution\.py$)')
PERSISTENT = (r'^(kuwaken/(native_git|mission[a-z_]*|delivery[a-z_]*|experience[a-z_]*)\.py'
              r'|RESULT_CONTRACT\.md|docs/[A-Z_]+_CONTRACT\.md|docs/.*\.schema\.json)$')
GUARANTEE = (r'^(kuwaken/(native_git|mission[a-z_]*|delivery[a-z_]*|experience_(events|journal)|preflight)\.py'
             r'|scripts/verify_scope\.py)$')


def select(base, tests_dir='tests'):
    """The least verification that covers the change from base, including the working tree.

    Level 1 only for changed test modules nothing else imports and for inert files that still exist; any other
    change is level 2; release-class changes (every library and script file, anything in the wheel manifest, the
    distribution test) are level 3, which costs only the few seconds of the release check; an unknown or failing
    base, or an unreadable manifest, is level 3. A changed library module selects the full suite, not its
    importers, because tests also reach it through subprocesses and the command line."""
    try:
        paths = changed(base, worktree=True)
    except subprocess.CalledProcessError:
        paths = None
    try:
        with open('distribution-manifest.json', encoding='utf-8') as handle:
            wheel = set(json.load(handle)['wheel_framework'])
    except (OSError, ValueError, KeyError, TypeError):
        paths = None
    if paths is None:
        return dict(level=3, modules=[], reasons=['impact unknown: full suite and release check'],
                    advisories=['historical compatibility reader: REQUIRED (impact unknown)',
                                'targeted mutations: REQUIRED for any changed guarantee predicate (impact unknown)'])
    if not paths:
        return dict(level=1, modules=[], reasons=['no changes since the base: invariants and diff check only'],
                    advisories=[])
    shared = set()  # test modules that other test modules import: their callers need to run too
    for name in os.listdir(tests_dir) if os.path.isdir(tests_dir) else ():
        if name.endswith('.py'):
            with open(os.path.join(tests_dir, name), encoding='utf-8', errors='replace') as handle:
                shared.update(re.findall(r'^\s*(?:from|import) (test_\w+)', handle.read(), re.M))
    level, modules, reasons = 1, set(), []
    for path in paths:
        test = re.match(r'tests/(test_[A-Za-z0-9_]+)\.py$', path)
        exists = os.path.lexists(path)
        if re.search(RELEASE, path) or path in wheel:
            step, why = 3, 'release-class'
        elif test and test.group(1) not in shared and os.path.isfile(os.path.join(tests_dir, test.group(1) + '.py')):
            step, why = 1, 'test module'
            modules.add(test.group(1))
        elif exists and not sensitive(path) and (path.startswith('website/') or (
                path.endswith('.md') and (path.startswith('docs/') or '/' not in path))):
            step, why = 1, 'inert'
        else:
            step, why = 2, 'full suite'
        level = max(level, step)
        reasons.append('%s: %s' % (path, why))
    advisories = []
    if any(re.search(PERSISTENT, p) for p in paths):
        advisories.append('historical compatibility reader: REQUIRED (persistent contract changed)')
    if any(re.search(GUARANTEE, p) for p in paths):
        advisories.append('targeted mutations: REQUIRED for each changed guarantee predicate')
    return dict(level=level, modules=sorted(modules) if level == 1 else [], reasons=reasons, advisories=advisories)


def main(argv):
    if argv not in (['py39'], ['website']):
        print(__doc__, file=sys.stderr)
        return 2
    outputs = {'py39': py39, 'website': website}[argv[0]](os.environ)
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as handle:
        for name, value in outputs.items():
            handle.write('%s=%s\n' % (name, value))
            print('%s=%s' % (name, value))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
