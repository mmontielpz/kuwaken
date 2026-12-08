"""Native, operator-authorized GitHub delivery over a sealed delivery plan."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

from . import delivery as d
from .delivery_executor import Executor, before_launch
from .native_git import GitAdapter, Journal

# Git's pre-push hook receives the old OID from receive-pack's push advertisement.
# A stale advertisement is independently rejected by the server's ref update.
PUSH_GUARD = """#!/bin/sh
set -eu
[ "$1" = "$KUWAKEN_REMOTE" ] && [ "$2" = "$KUWAKEN_REMOTE" ] || exit 1
IFS=' ' read -r source candidate target old extra || exit 1
[ -n "$source" ] && [ "$candidate" = "$KUWAKEN_CANDIDATE" ] &&
    [ "$target" = "$KUWAKEN_REF" ] && [ "$old" = "$KUWAKEN_OLD" ] &&
    [ -z "$extra" ] || exit 1
extra=''
if IFS= read -r extra || [ -n "$extra" ]; then exit 1; fi
"""
PR_FIELDS = ('number,url,state,isDraft,isCrossRepository,headRefName,headRefOid,'
             'headRepository,headRepositoryOwner,baseRefName,title,body')


class RemoteJournal:
    """Atomic sidecar for the existing executor. The local Journal holds the lock."""

    def __init__(self, local, binding):
        self.path = local.path.with_name(local.path.name + '.remote.json')
        self.binding = binding
        self.keys = {binding['plan_digest'] + ':' + step for step in ('push', 'pull_request')}
        self.state = {'binding': binding, 'steps': {}, 'pr_number': None, 'receipt': None}
        if d.present(self.path):
            info = d.safe_path(self.path).lstat()
            d.require(info.st_uid == os.geteuid() and info.st_nlink == 1
                      and not info.st_mode & 0o077, 'REMOTE_JOURNAL_UNSAFE')
            self.state = d.load(self.path)
            d.keys(self.state, 'binding steps pr_number receipt')
            d.require(self.state['binding'] == binding, 'REMOTE_JOURNAL_BINDING_MISMATCH')
            number = self.state['pr_number']
            d.require(number is None or (type(number) is int and number > 0), 'REMOTE_JOURNAL_INVALID')
            steps = self.state['steps']
            d.require(isinstance(steps, dict) and set(steps) <= self.keys
                      and all(v in ('pending', 'complete') for v in steps.values()),
                      'REMOTE_JOURNAL_INVALID')

    def save(self, state):
        fd, name = tempfile.mkstemp(prefix='.delivery-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(d.canonical(state) + b'\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            parent = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            Path(name).unlink(missing_ok=True)
        self.state = state

    def read(self, key):
        return self.state['steps'].get(key)

    def withdraw_unlaunched(self, key):
        """Withdraw a pending step whose mutation was never launched. The file format is unchanged."""
        d.require(self.read(key) == 'pending', 'REMOTE_JOURNAL_INVALID')
        self.save(dict(self.state, steps={k: v for k, v in self.state['steps'].items() if k != key}))

    def write(self, key, value):
        d.require(key in self.keys and value in ('pending', 'complete'), 'REMOTE_JOURNAL_INVALID')
        self.save(dict(self.state, steps=dict(self.state['steps'], **{key: value})))

    def observe_pr(self, number):
        recorded = self.state['pr_number']
        d.require(recorded is None or recorded == number, 'PR_IDENTITY_MISMATCH')

    def reconcile(self, step):
        key = self.binding['plan_digest'] + ':' + step
        if self.read(key) == 'pending':
            self.write(key, 'complete')


class NativeRemote:
    """Only public-form HTTPS GitHub destinations, via trusted Git and gh."""

    def __init__(self, repo, request, scratch_dir=None):
        self.repo = repo
        self.scratch_dir = scratch_dir
        self.request = request
        self.destination = request['remote']['destination']
        self.head = request['expected_branch']
        self.ref_name = 'refs/heads/' + self.head
        match = re.fullmatch(r'https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*)',
                             request['repository'])
        d.require(match is not None, 'NATIVE_DESTINATION_UNSUPPORTED')
        self.name = match[1]
        d.require(self.destination in (request['repository'], request['repository'] + '.git')
                  and request['remote']['expected_ref'] == self.ref_name, 'REMOTE_REF_MISMATCH')
        d.require(self.head != request['pull_request']['base'], 'NATIVE_BASE_IS_HEAD')
        d.require('pull_request' not in request['operations'] or request['pull_request']['draft'] is True,
                  'NATIVE_DRAFT_REQUIRED')
        d.require(not request['required_ci'] or 'pull_request' in request['operations'], 'CI_REQUIRES_PR')
        self.git, self.gh = shutil.which('git'), shutil.which('gh')
        d.require(self.git is not None, 'GIT_UNAVAILABLE')
        d.require(self.gh is not None, 'GH_UNAVAILABLE')
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith('GIT_') and key not in ('GH_REPO', 'GH_DEBUG', 'GH_FORCE_TTY')}
        self.env.update(LC_ALL='C', GH_HOST='github.com', GH_PROMPT_DISABLED='1',
                        GH_NO_UPDATE_NOTIFIER='1', GH_NO_EXTENSION_UPDATE_NOTIFIER='1')
        self.authority, self.requires_authority = None, False  # set by an owner whose grant must hold at launch

    def _authorize(self):
        """Ask the owner of this adapter whether its authorization still holds.

        Called immediately before the application creates a process that can change hosted state. It controls
        only that launch: a remote effect may happen later than the check, and a local clock cannot bound it."""
        if self.requires_authority:
            d.require(callable(self.authority), 'LAUNCH_AUTHORITY_MISSING')
        if self.authority is not None:
            self.authority()

    def run(self, tool, args, *, env=None, ok=(0,), input_data=None, mutates=False):
        argv, env = [tool, *args], self.env if env is None else env
        input_data = input_data if input_data is not None else b''
        if mutates:
            with before_launch(preparation=False):
                self._authorize()  # after everything is prepared, directly before the process is created
        try:
            result = subprocess.run(argv, cwd=self.repo, env=env, input=input_data, capture_output=True,
                                    timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            raise d.Rejected('NATIVE_COMMAND_OUTCOME_UNKNOWN') from None
        d.require(len(result.stdout) <= d.LIMIT and len(result.stderr) <= d.LIMIT, 'NATIVE_OUTPUT_LIMIT')
        d.require(result.returncode in ok, 'NATIVE_COMMAND_FAILED')
        return result

    def git_transport(self, *args, hooks=None, guard=None, mutates=False):
        env = dict(self.env, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
        argv = ['--no-optional-locks', '-c', 'http.followRedirects=false', '-c', 'credential.helper=',
                '-c', 'credential.https://github.com.helper=!' + shlex.quote(self.gh) + ' auth git-credential',
                '-c', 'push.followTags=false', '-c', 'push.recurseSubmodules=no']
        if hooks is not None:
            argv.extend(['-c', 'core.hooksPath=' + str(hooks)])
            env.update(guard)
        return self.run(self.git, [*argv, *args], env=env, mutates=mutates).stdout

    def gh_json(self, *args):
        data = self.run(self.gh, args).stdout
        try:
            return json.loads(data, object_pairs_hook=d.object_pairs)
        except (ValueError, UnicodeError):
            raise d.Rejected('GH_RESPONSE_INVALID') from None

    def check_hooks(self):
        # Do not silently replace a configured system, user or local hook path.
        result = self.run(self.git, ['config', '--get', 'core.hooksPath'], ok=(0, 1))
        d.require(result.returncode == 1 and not result.stdout and not result.stderr,
                  'NATIVE_CONFIGURED_HOOK')

    def preflight(self):
        self.check_hooks()
        value = self.gh_json('repo', 'view', 'github.com/' + self.name, '--json',
                             'nameWithOwner,url,defaultBranchRef,viewerPermission,isArchived')
        d.require(isinstance(value, dict) and value.get('nameWithOwner') == self.name
                  and value.get('url') == self.request['repository'], 'GH_REPOSITORY_MISMATCH')
        default = value.get('defaultBranchRef')
        d.require(isinstance(default, dict) and d.text(default.get('name'))
                  and self.head != default['name'], 'NATIVE_PROTECTED_DESTINATION')
        d.require(value.get('isArchived') is False and value.get('viewerPermission') in ('WRITE', 'MAINTAIN', 'ADMIN'),
                  'GH_WRITE_CAPABILITY_UNVERIFIED')

    def ref(self, destination, ref):
        d.require(destination == self.destination and d.ref(ref), 'REMOTE_REF_MISMATCH')
        data = self.git_transport('ls-remote', '--refs', '--', destination, ref)
        if not data:
            return None
        fields = d.decode_ref(data, 'ascii').splitlines()
        oid, sep, observed = fields[0].partition('\t')
        d.require(len(fields) == 1 and sep and observed == ref and d.oid(oid), 'REMOTE_REF_AMBIGUOUS')
        return oid

    def check_base(self, sha):
        target = 'refs/heads/' + self.request['pull_request']['base']
        tip = self.ref(self.destination, target)
        d.require(tip is not None, 'REMOTE_BASE_UNKNOWN')
        try:
            self.git_transport('merge-base', '--is-ancestor', tip, sha)
        except d.Rejected:
            raise d.Rejected('REMOTE_BASE_NOT_PROVEN') from None

    def _guarded_push(self, destination, ref, sha, expected):
        guard = dict(KUWAKEN_REMOTE=destination, KUWAKEN_REF=ref, KUWAKEN_CANDIDATE=sha,
                     KUWAKEN_OLD=expected or '0' * len(sha))
        delivery = set(sha) != {'0'}  # an all-zero object is a branch deletion, which closure owns
        with before_launch(preparation=delivery):
            scratch = tempfile.TemporaryDirectory(prefix='kuwaken-push-', dir=self.scratch_dir)
        with scratch as folder:
            with before_launch(preparation=delivery):
                hook = Path(folder) / 'pre-push'
                hook.write_text(PUSH_GUARD, encoding='ascii')
                hook.chmod(0o700)
                # An unusable hook filesystem must fail before contacting receive-pack.
                line = f"{sha} {sha} {ref} {guard['KUWAKEN_OLD']}\n".encode('ascii')
                self.run(str(hook), [destination, destination], env=dict(self.env, **guard), input_data=line)
            source = '' if set(sha) == {'0'} else sha  # an all-zero object is a deletion
            self.git_transport('push', '--porcelain', '--', destination, source + ':' + ref,
                               hooks=folder, guard=guard, mutates=True)

    def push(self, destination, ref, sha, expected):
        with before_launch():
            d.require(destination == self.destination and ref == self.ref_name and d.oid(sha)
                      and expected == self.request['remote']['expected_sha'], 'REMOTE_REF_MISMATCH')
            self.check_hooks()
            self.check_base(sha)
            if expected is not None:
                d.require(d.oid(expected) and len(expected) == len(sha), 'REMOTE_REF_MISMATCH')
                self.git_transport('merge-base', '--is-ancestor', expected, sha)
            if 'pull_request' in self.request['operations']:
                allowed = (expected,) if expected is not None else ()
                self.lookup_pr(self.identity(sha), allowed)
        self._guarded_push(destination, ref, sha, expected)

    # ---- closure of one accepted candidate (see mission_run) ----

    def api(self, path):
        return self.gh_json('api', 'repos/' + self.name + '/' + path)

    def pr_state(self, number):
        row = self.gh_json('pr', 'view', str(number), '-R', 'github.com/' + self.name, '--json',
                           PR_FIELDS + ',mergeCommit')
        d.require(isinstance(row, dict), 'GH_RESPONSE_INVALID')
        owner, repo = row.get('headRepositoryOwner'), row.get('headRepository')
        d.require(row.get('number') == number and row.get('url') == f"{self.request['repository']}/pull/{number}"
                  and row.get('isCrossRepository') is False and isinstance(owner, dict) and isinstance(repo, dict)
                  and owner.get('login') == self.name.split('/')[0] and repo.get('name') == self.name.split('/')[1]
                  and row.get('headRefName') == self.head
                  and row.get('baseRefName') == self.request['pull_request']['base']
                  and type(row.get('isDraft')) is bool and d.text(row.get('state')), 'PR_IDENTITY_MISMATCH')
        merged = row.get('mergeCommit')
        return {'state': row['state'], 'draft': row['isDraft'], 'head': row.get('headRefOid'),
                'merge_sha': merged.get('oid') if isinstance(merged, dict) else None}

    def mark_ready(self, number):
        self.run(self.gh, ['pr', 'ready', str(number), '-R', 'github.com/' + self.name], mutates=True)

    def merge(self, number, sha):
        d.require(d.oid(sha), 'INVALID_SHA')
        self.run(self.gh, ['pr', 'merge', str(number), '-R', 'github.com/' + self.name, '--merge',
                           '--match-head-commit', sha], mutates=True)

    def commit_object(self, sha):
        d.require(d.oid(sha), 'INVALID_SHA')
        value = self.api('git/commits/' + sha)
        try:
            result = {'tree': value['tree']['sha'], 'parents': [p['sha'] for p in value['parents']]}
        except (KeyError, TypeError):
            raise d.Rejected('GH_RESPONSE_INVALID') from None
        d.require(value.get('sha') == sha, 'GH_RESPONSE_INVALID')
        return result

    def contains(self, sha, base):
        """True only when the base branch is observed to contain the commit.

        The comparison `sha...tip` must be one coherent answer bound to this commit, or it is refused as contradictory
        evidence (never trusted, never read as a plain no). It is bound to the observed tip only where the answer lets
        that be checked: `identical` and `behind` through the merge base, a complete list through its last commit,
        and a cut-short `ahead` list through one reverse comparison. A cut-short `diverged` answer is not bound to the
        tip; it returns False, which can only reject, never accept:
          identical  sha == tip; no commits either way; merge base is sha
          ahead      sha != tip; only the tip side has commits; merge base is sha
          behind     sha != tip; only sha's side has commits; merge base is the tip
          diverged   sha != tip; both sides have commits; merge base is neither
        and always: the comparison starts at sha, counts are exact integers, total_commits equals ahead_by, and a
        complete commit list ends at the tip; listed commits are distinct, valid and never the candidate; a list never exceeds the 250-entry cap and
        is never empty while commits exist. GitHub caps the list at 250, so an `ahead` answer whose list is cut
        short cannot name the tip: it is confirmed by one reverse comparison of the same two immutable SHAs."""
        tip = self.ref(self.destination, 'refs/heads/' + base)
        d.require(tip is not None and d.oid(sha), 'REMOTE_BASE_UNKNOWN')
        value = self.api('compare/' + sha + '...' + tip)
        d.require(isinstance(value, dict), 'GH_RESPONSE_INVALID')
        status, origin, merge_base = value.get('status'), value.get('base_commit'), value.get('merge_base_commit')
        ahead, behind, total, commits = (value.get(k) for k in ('ahead_by', 'behind_by', 'total_commits', 'commits'))
        d.require(isinstance(status, str) and isinstance(origin, dict) and origin.get('sha') == sha
                  and isinstance(merge_base, dict) and d.oid(merge_base.get('sha'))
                  and all(type(n) is int and n >= 0 for n in (ahead, behind, total))
                  and type(commits) is list and all(isinstance(c, dict) for c in commits)
                  and len(commits) <= min(total, 250) and (total > 250 or len(commits) == total)
                  and (total == 0 or commits) and total == ahead,
                  'GH_RESPONSE_INVALID')
        base_sha = merge_base['sha']
        shapes = {'identical': (sha == tip, ahead == 0 and behind == 0 and base_sha == sha),
                  'ahead': (sha != tip, ahead > 0 and behind == 0 and base_sha == sha),
                  'behind': (sha != tip, ahead == 0 and behind > 0 and base_sha == tip),
                  'diverged': (sha != tip, ahead > 0 and behind > 0 and base_sha not in (sha, tip))}
        d.require(status in shapes and all(shapes[status]), 'GH_RESPONSE_INVALID')
        listed = [c.get('sha') for c in commits]  # head-side commits: distinct, valid, never the candidate itself
        d.require(all(d.oid(s) for s in listed) and len(set(listed)) == len(listed) and sha not in listed,
                  'GH_RESPONSE_INVALID')
        complete = len(commits) == total
        d.require(not (complete and commits) or commits[-1].get('sha') == tip, 'GH_RESPONSE_INVALID')
        if status == 'ahead' and not complete:
            back = self.api('compare/' + tip + '...' + sha)
            d.require(isinstance(back, dict), 'GH_RESPONSE_INVALID')
            origin, merge_base = back.get('base_commit'), back.get('merge_base_commit')
            numbers = (back.get('ahead_by'), back.get('behind_by'), back.get('total_commits'))
            d.require(type(back.get('commits')) is list and not back['commits'], 'GH_RESPONSE_INVALID')
            d.require(back.get('status') == 'behind' and isinstance(origin, dict) and origin.get('sha') == tip
                      and isinstance(merge_base, dict) and merge_base.get('sha') == sha
                      and all(type(n) is int for n in numbers) and numbers == (0, ahead, 0), 'GH_RESPONSE_INVALID')
        return status in ('identical', 'ahead')

    def commit_checks(self, sha, required, unique=False):
        """Each required check run on one commit as pass, fail or pending. A skipped required check fails.

        The default check-runs filter is `latest`, so a rerun replaces its earlier run. Only check runs are read:
        a legacy commit status is not seen and its name stays pending. `unique` refuses a name that two runs
        report (the owner named trunk checks), decided from this one response."""
        value = self.api('commits/' + sha + '/check-runs?per_page=100')
        try:
            rows = value['check_runs']
            d.require(type(rows) is list and len(rows) <= 100 and type(value['total_count']) is int,
                      'GH_RESPONSE_INVALID')  # per_page=100
            d.require(value['total_count'] == len(rows), 'CHECK_RUNS_INCOMPLETE')
            d.require(all(isinstance(r, dict) and r.get('head_sha') == sha for r in rows), 'GH_RESPONSE_INVALID')
            result = {}
            for name in required:
                found = [r for r in rows if r['name'] == name]
                d.require(not unique or len(found) <= 1, 'TRUNK_CHECK_AMBIGUOUS')
                if any(r['status'] == 'completed' and r['conclusion'] != 'success' for r in found):
                    result[name] = 'fail'
                else:
                    result[name] = ('pass' if found and all(r['status'] == 'completed' for r in found)
                                    else 'pending')
        except (KeyError, TypeError):
            raise d.Rejected('GH_RESPONSE_INVALID') from None
        return result

    def open_pull_requests(self):
        """Open pull requests that use the mission branch as head or base."""
        numbers = []
        for flag in ('--head=', '--base='):
            rows = self.gh_json('pr', 'list', '-R', 'github.com/' + self.name, '--state', 'open', '--limit', '5',
                                flag + self.head, '--json', 'number')
            d.require(isinstance(rows, list), 'GH_RESPONSE_INVALID')
            numbers.extend(rows)
        return numbers

    def delete_ref(self, expected):
        """A non-force deletion of the mission branch that the server rejects if the tip moved."""
        d.require(d.oid(expected) and self.head != self.request['pull_request']['base'], 'REMOTE_REF_MISMATCH')
        self.check_hooks()
        self._guarded_push(self.destination, self.ref_name, '0' * len(expected), expected)

    def identity(self, sha):
        return dict(self.request['pull_request'], repository=self.request['repository'],
                    head=self.head, head_sha=sha)

    def lookup_pr(self, identity, allowed_heads):
        result = self.gh_json('pr', 'list', '-R', 'github.com/' + self.name, '--state', 'all',
                              '--limit', '2', '--head=' + self.head, '--json', PR_FIELDS)
        d.require(isinstance(result, list) and len(result) <= 1, 'PR_AMBIGUOUS')
        if not result:
            return None
        row = result[0]
        d.require(isinstance(row, dict), 'GH_RESPONSE_INVALID')
        number, owner, repo = row.get('number'), row.get('headRepositoryOwner'), row.get('headRepository')
        d.require(type(number) is int and number > 0 and isinstance(owner, dict) and isinstance(repo, dict),
                  'PR_IDENTITY_MISMATCH')
        d.require(row.get('url') == f"{identity['repository']}/pull/{number}"
                  and row.get('state') == 'OPEN' and row.get('isDraft') is True
                  and row.get('isCrossRepository') is False
                  and owner.get('login') == self.name.split('/')[0] and repo.get('name') == self.name.split('/')[1]
                  and row.get('headRefName') == identity['head'] and row.get('headRefOid') in allowed_heads
                  and row.get('baseRefName') == identity['base'] and row.get('title') == identity['title']
                  and row.get('body') == identity['body'], 'PR_IDENTITY_MISMATCH')
        return number

    def find_pr(self, identity):
        number = self.lookup_pr(identity, (identity['head_sha'],))
        return identity if number is not None else None

    def create_pr(self, identity):
        with before_launch():
            self.check_base(identity['head_sha'])
            d.require(self.ref(self.destination, self.ref_name) == identity['head_sha'], 'REMOTE_HEAD_CHANGED')
            absent = self.find_pr(identity) is None
        # Explicit --head disables gh's own push and fork flow. The executor also reads back.
        if absent:
            self.run(self.gh, ['pr', 'create', '-R', 'github.com/' + self.name, '--draft',
                               '--head=' + self.head, '--base=' + identity['base'],
                               '--title=' + identity['title'], '--body=' + identity['body']], mutates=True)

    def ci(self, number):
        needed = set(self.request['required_ci'])
        if not needed:
            return 'NOT_REQUESTED'
        try:
            result = self.run(self.gh, ['pr', 'checks', str(number), '-R', 'github.com/' + self.name,
                                       '--required', '--json', 'name,bucket'], ok=(0, 1, 8))
            if result.returncode == 1 and not result.stdout:
                missing = ("no checks reported on the '%s' branch" % self.head,
                           "no required checks reported on the '%s' branch" % self.head)
                return 'CI_PENDING' if d.decode_ref(result.stderr).strip() in missing else 'CI_UNKNOWN'
            rows = json.loads(result.stdout, object_pairs_hook=d.object_pairs)
            d.require(isinstance(rows, list), 'GH_RESPONSE_INVALID')
            checks = {}
            for row in rows:
                name, bucket = row['name'], row['bucket']
                d.require(d.text(name) and name not in checks and bucket in
                          ('pass', 'fail', 'pending', 'skipping', 'cancel'), 'GH_RESPONSE_INVALID')
                checks[name] = bucket
            if {'fail', 'cancel'} & set(checks.values()):
                return 'CI_FAILED'
            if result.returncode == 8 or needed - checks.keys() or 'pending' in checks.values():
                return 'CI_PENDING'
            if result.returncode == 0 and all(bucket == 'pass' for bucket in checks.values()):
                return 'CI_PASS'
        except (d.Rejected, ValueError, TypeError, KeyError):
            pass
        return 'CI_UNKNOWN'


def _private_journal(repo, raw):
    from .result_template import _require_external, _vs

    path = Path(os.path.abspath(os.path.expanduser(raw)))
    parent = d.safe_path(path.parent)
    info = parent.stat()
    d.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
              and not info.st_mode & 0o077, 'NATIVE_PRIVATE_JOURNAL_REQUIRED')
    d.require(repo not in path.parents and path != repo, 'JOURNAL_INSIDE_REPOSITORY')
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_external(parent_fd)
    except _vs.Blocked:
        raise d.Rejected('JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED') from None
    finally:
        os.close(parent_fd)
    if d.present(path):
        info = d.safe_path(path).stat()
        d.require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, 'JOURNAL_PATH_INVALID')
    return path


def _execute(argv):
    candidate, directory = None, None
    while len(argv) >= 2 and ((argv[-2] == '--candidate' and candidate is None)
                              or (argv[-2] == '--mission' and directory is None)):
        if argv[-2] == '--candidate':
            candidate = argv[-1]
            d.require(d.oid(candidate), 'INVALID_SHA')
        else:
            directory = argv[-1]
        argv = argv[:-2]
    repo, source, raw_journal, name, email, attempt = d._parse_execute_args(argv)
    d.require(all(raw.strip() and '..' not in Path(raw).parts and not any(ord(c) < 32 for c in raw)
                  for raw in (repo, source, raw_journal)), 'UNSAFE_PATH')
    repo = d.safe_path(repo)
    path = _private_journal(repo, raw_journal)
    source = d.safe_path(source)
    d.require(source != repo and repo not in source.parents, 'NATIVE_INPUT_INSIDE_REPOSITORY')
    value = d.load(source)
    if isinstance(value, dict) and set(value) == {'plan', 'evidence'}:
        value = value['plan']
    request = value['request']
    d.validate_request(request)
    d.require('push' in request['operations'], 'REMOTE_OPERATIONS_REQUIRED')
    if directory is None:
        return _deliver(repo, path, source, value, name, email, attempt, candidate, None)
    from .mission import Mission

    d.keys(value, 'contract request snapshot authorized_state digest')
    d.require(value['digest'] == d.digest({k: v for k, v in value.items() if k != 'digest'}), 'DIGEST_MISMATCH')
    with Mission(repo, directory) as mission:
        try:
            mission.check_plan(value, attempt, path)
            return _deliver(repo, path, source, value, name, email, attempt, candidate, mission)
        except d.Rejected as error:
            mission.stop(str(error))
            raise


def _deliver(repo, path, source, value, name, email, attempt, candidate, mission):
    request = value['request']
    remote = NativeRemote(repo, request, path.parent)
    if mission is not None:  # the grant must still hold when each mutating process is created
        remote.requires_authority, remote.authority = True, mission._live
    expected = request['remote']['expected_sha']

    def settle():
        # A consumed operation is settled only by an observation made now; errors leave it unsettled.
        for entry in mission.unsettled():
            operation, sha = entry['operation'], entry['candidate']
            if operation == 'stage':
                if local.operation(executor._operation_id('stage'))[0] == 'applied':
                    mission.settle(operation, 'local-journal', 'applied')
            elif operation == 'commit':
                head = executor._head_from_disk()
                if head != request['base_sha']:
                    mission.settle(operation, 'local-git', executor.prove_commit(head))
            elif operation == 'push':
                if remote.ref(remote.destination, remote.ref_name) == sha:
                    mission.settle(operation, 'remote-readback', sha)
            else:
                number = remote.lookup_pr(remote.identity(sha), (sha,))
                if number is not None:
                    mission.settle(operation, 'remote-readback', str(number))

    def approve(intent):
        if mission is not None:
            # The executor asks only when it has no durable record of attempting this operation.
            settle()
            mission.consume(intent['operation'], intent['plan_digest'], intent['head_sha'])
            return True
        d.require(sys.stdin.isatty(), 'NON_INTERACTIVE_APPROVAL_REQUIRED')
        review = dict(intent, base=request['base_sha'], destination=remote.destination,
                      ref=remote.ref_name, expected_old=expected, authorization_ref=request['authorization_ref'])
        if intent['operation'] == 'pull_request':
            review['pull_request'] = request['pull_request']
        if intent['operation'] in ('stage', 'commit'):
            review.update(author=[name, email], message=request['commit']['message'])
        print(json.dumps(review, sort_keys=True), file=sys.stderr)
        print("Type YES to authorize this operation: ", end='', flush=True, file=sys.stderr)
        return sys.stdin.readline().rstrip('\r\n') == 'YES'

    with Journal(path, request['repository'], repo) as local:
        adapter = GitAdapter(repo, request['repository'], request['expected_branch'], (name, email), local,
                             authorizer=lambda intent: False if intent['operation'] not in ('stage', 'commit')
                             else 'native-tty' if mission is None else mission.authorization(intent['operation']),
                             allow=('stage', 'commit'))
        executor = Executor(repo, value, approve, local, remote, adapter, attempt)
        current = executor._state()
        base = request['head_sha']
        journal_sidecar = path.with_name(path.name + '.remote.json')
        if candidate is not None:
            d.require(current == candidate and current != base, 'COMMIT_IDENTITY_MISMATCH')
            if local.operation(executor._operation_id('commit'))[1] is None:
                executor = Executor(repo, value, approve, local, remote)
            else:
                executor._reconcile()
            executor.prove_commit(candidate)
        elif current != base:
            executor._reconcile()
            executor.prove_commit(current)
        else:
            d.require(not d.present(journal_sidecar), 'REMOTE_JOURNAL_BINDING_MISMATCH')
            d.require(request['base_sha'] == base and request['commit']['signing'] == 'forbidden',
                      'NATIVE_BASE_OR_SIGNING_UNSUPPORTED')

        def bind(sha):
            binding = dict(plan_digest=value['digest'], sha=sha, source=str(source), base=request['base_sha'],
                           repository=request['repository'], ref=remote.ref_name, expected_old=expected,
                           destination=remote.destination, pull_request=request['pull_request'])
            return RemoteJournal(local, binding)

        journal = bind(current) if current != base else None
        remote.preflight()
        observed = remote.ref(remote.destination, remote.ref_name)
        d.require(observed == expected or (current != base and observed == current), 'REMOTE_CHANGED')
        if observed != current:
            remote.check_base(current)
        if expected is not None and observed != current:
            # For an uncommitted change, only a fast forward from an ancestor of the base is possible.
            executor._git('merge-base', '--is-ancestor', expected, current)
        wants_pr = 'pull_request' in request['operations']
        if wants_pr:
            number = remote.lookup_pr(remote.identity(current), (observed,) if observed is not None else ())
            if journal is not None:
                journal.observe_pr(number)
        if mission is not None:
            untouched = (not d.present(journal_sidecar)
                         and local.operation(executor._operation_id('stage'))[0] is None)
            if current == base and untouched:
                d.verify(repo, value)  # never bind a mission to a stale plan
            mission.seal(value, current, path, untouched)
        sha = current if current != base else executor.commit()
        if journal is None:
            journal = bind(sha)
        executor.journal = journal
        executor._push_candidate(sha)
        journal.reconcile('push')
        number, ci = None, 'NOT_REQUESTED'
        if wants_pr:
            identity = remote.identity(sha)
            executor._pull_request_candidate(sha)
            number = remote.lookup_pr(identity, (sha,))
            d.require(number is not None, 'PR_IDENTITY_MISMATCH')
            journal.observe_pr(number)
            journal.reconcile('pull_request')
            if journal.state['pr_number'] is None:
                journal.save(dict(journal.state, pr_number=number))
            ci = remote.ci(number)
            d.require(remote.lookup_pr(identity, (sha,)) == number, 'PR_IDENTITY_MISMATCH')
        d.require(remote.ref(remote.destination, remote.ref_name) == sha, 'REMOTE_HEAD_CHANGED')
        if mission is not None:
            settle()
            d.require(not mission.unsettled(), 'MISSION_OUTCOME_UNRESOLVED')
            mission.observe(sha, number, ci)
        receipt = {'contract': d.CONTRACT, 'status': 'DELIVERED' if ci in ('CI_PASS', 'NOT_REQUESTED') else ci,
                   'ci': ci, 'plan_digest': value['digest'], 'commit_sha': sha, 'remote_sha': sha,
                   'branch': remote.head, 'pull_request': f"{request['repository']}/pull/{number}" if number else None,
                   'remote_journal': str(journal.path), 'acceptance': 'PENDING'}
        journal.save(dict(journal.state, receipt=receipt))
        print(json.dumps(receipt, sort_keys=True))
        return {'CI_PENDING': 1, 'CI_UNKNOWN': 3, 'CI_FAILED': 4}.get(ci, 0)


def execute(argv):
    try:
        return _execute(argv)
    except d.Rejected as error:
        result, code, reason = 'BLOCKED', 2, str(error)
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt):
        result, code, reason = 'UNKNOWN', 3, 'NATIVE_UNREADABLE_OR_INTERRUPTED'
    # A rejection can follow a mutation. The journal and fresh observations govern recovery.
    print(json.dumps({'contract': d.CONTRACT, 'status': result, 'reasons': [reason], 'mutations': 'UNKNOWN'}))
    return code
