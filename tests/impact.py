"""Change-impact decisions for required CI. Standard library only; reads Git, writes GITHUB_OUTPUT.

  python -B tests/impact.py py39      py39=run|omit
  python -B tests/impact.py website   relevant=true|false, browser_candidate=true|false

select() chooses the local verification depth for `tests/run.py --level auto --base SHA`. It never narrows the
hosted checks: CI runs the full suite whatever it returns.

An unknown base selects everything. browser_candidate only allows the website job to *compare* builds;
the browser checks are omitted solely when base and head produce identical output (.github/workflows/ci.yml).
"""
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

    With worktree, paths changed in the working tree (staged, unstaged and untracked) are included."""
    if not base or base == '0' * 40:
        return None
    done = subprocess.run(['git', 'diff', '--name-only', '--no-renames', base] + ([] if worktree else ['HEAD']),
                          check=True, text=True, capture_output=True)
    paths = [line for line in done.stdout.splitlines() if line]
    if worktree:
        extra = subprocess.run(['git', 'ls-files', '--others', '--exclude-standard'],
                               check=True, text=True, capture_output=True)
        paths = sorted(set(paths) | {line for line in extra.stdout.splitlines() if line})
    return paths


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
RELEASE = (r'^(kuwaken/(delivery[a-z_]*|native_git|mission[a-z_]*)\.py|scripts/(verify_scope|install_skill)\.py'
           r'|\.agents/|adapters/|templates/|pyproject\.toml|setup\.py|distribution-manifest\.json|\.github/'
           r'|RESULT_CONTRACT\.md|docs/[A-Z_]+_CONTRACT\.md|docs/.*\.schema\.json)')
PERSISTENT = (r'^(kuwaken/(native_git|mission[a-z_]*|delivery[a-z_]*|experience[a-z_]*)\.py'
              r'|RESULT_CONTRACT\.md|docs/[A-Z_]+_CONTRACT\.md|docs/.*\.schema\.json)$')
GUARANTEE = r'^(kuwaken/(native_git|mission[a-z_]*|delivery[a-z_]*)\.py|scripts/verify_scope\.py)$'


def select(base, tests_dir='tests'):
    """The least verification that covers the change from base, including the working tree.

    Level 1 only for changed test modules and inert files; any other change is level 2; release-class changes are
    level 3; an unknown or failing base is level 3. A changed library module selects the full suite, not its
    importers, because tests also reach it through subprocesses and the command line."""
    try:
        paths = changed(base, worktree=True)
    except subprocess.CalledProcessError:
        paths = None
    if paths is None:
        return dict(level=3, modules=[], reasons=['impact unknown: full suite and release check'],
                    advisories=['historical compatibility reader: REQUIRED (impact unknown)',
                                'targeted mutations: REQUIRED for any changed guarantee predicate (impact unknown)'])
    if not paths:
        return dict(level=1, modules=[], reasons=['no changes since the base: invariants and diff check only'],
                    advisories=[])
    level, modules, reasons = 1, set(), []
    for path in paths:
        test = re.match(r'tests/(test_[A-Za-z0-9_]+)\.py$', path)
        if re.search(RELEASE, path):
            step, why = 3, 'release-class'
        elif test and os.path.isfile(os.path.join(tests_dir, test.group(1) + '.py')):
            step, why = 1, 'test module'
            modules.add(test.group(1))
        elif not sensitive(path) and (path.startswith('website/') or path.endswith('.md')):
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
