"""Mission lifecycle from Gate 1 to verified closure. Disposable repositories and a hosted double only."""
import contextlib
import copy
import fcntl
import itertools
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_delivery_native_integration as fx  # noqa: E402  (module import: its cases are not collected twice)

from ai_sdlc import delivery as d  # noqa: E402
from ai_sdlc import delivery_native as native  # noqa: E402
from ai_sdlc import mission_run as run  # noqa: E402

MERGE = 'e' * 40
CLOSURE_MUTATIONS = ['push', 'create', 'ready', 'merge']
ANALYSES = ['Analyze (actions)', 'Analyze (javascript-typescript)', 'Analyze (python)']
TRUNK_FLAGS = tuple(part for name in ANALYSES for part in ('--trunk-security-check', name))


class LifecycleDouble(fx.HostedDouble):
    """The hosted double extended with ready, merge, trunk objects and ref deletion."""

    def __init__(self, repo, request):
        super().__init__(repo, request)
        self.draft, self.merged, self.base_tip = True, None, request['base_sha']
        self.trunk = {'ci-gate': ('completed', 'success')}
        self.security, self.trunk_namesakes, self.merge_reads = None, [], 0
        self.tree = self.parents = None
        self.open_rows, self.fail, self.crash, self.deny = [], None, None, None
        self.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.hosted, self.transport = {}, {}  # per-ref overrides: what the API, or Git transport, claims
        self.queries = []  # the query string of every listing read
        self.transport_url = None  # where the repository's Git configuration really sends the destination
        self.on_repository_read = None  # called when the repository's own name is read
        self.reported_name = None  # the full name the API reports for the repository; None means the requested one

    def _truth(self, ref):
        return self.base_tip if ref == 'refs/heads/master' else self.remote_head

    def listing(self, path):
        """The matching-refs answer of the hosted API, as `gh api -i` prints it."""
        path, _, query = path.partition('?')
        self.queries.append(query)
        ref = 'refs/heads/' + path.split('/git/matching-refs/heads/', 1)[1]
        value = self.hosted.get(ref, self._truth(ref))
        if value == 'UNKNOWN':
            raise native.d.Rejected('NATIVE_COMMAND_FAILED')
        rows = [] if value is None else [{'ref': ref, 'object': {'type': 'commit', 'sha': value}}]
        return b'HTTP/2.0 200 OK\nContent-Type: application/json\r\n\r\n' + json.dumps(rows).encode()

    def _git_line(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args]).decode().strip()

    def _effect(self, name, apply):
        """Perform one hosted mutation, optionally interrupted around it or refused."""
        if self.crash == ('before', name):
            raise KeyboardInterrupt
        if self.deny == name:
            raise native.d.Rejected('NATIVE_COMMAND_FAILED')
        self.mutations.append(name)
        apply()
        if self.crash == ('after', name):
            raise KeyboardInterrupt

    def run(self, tool, args, **kwargs):
        permit = kwargs.pop('permit', None)
        if tool == self.gh and args[:2] == ['api', '-i']:
            return subprocess.CompletedProcess(args, 0, self.listing(args[2]), b'')
        if permit is not None:
            permit()
        if tool == self.gh and args[:2] == ['pr', 'ready']:
            self._effect('ready', lambda: setattr(self, 'draft', False))
        elif tool == self.gh and args[:2] == ['pr', 'merge']:
            sha = args[args.index('--match-head-commit') + 1]
            assert '--merge' in args and not any(a in args for a in ('--admin', '--auto', '--delete-branch'))

            def apply():
                assert sha == self.remote_head
                self.parents = self.parents or [self.base_tip, sha]
                self.merged, self.base_tip = MERGE, MERGE
                self.tree = self.tree or self._git_line('rev-parse', sha + '^{tree}')
            self._effect('merge', apply)
        else:
            return super().run(tool, args, **kwargs)
        return subprocess.CompletedProcess(args, 0, b'', b'')

    def gh_json(self, *args):
        if args[:2] == ('pr', 'view'):
            row = dict(self.pr, isDraft=self.draft, state='MERGED' if self.merged else self.pr['state'],
                       mergeCommit={'oid': self.merged} if self.merged else None)
            return row
        if args[:2] == ('pr', 'list') and 'number' == args[-1]:
            return self.open_rows
        if args[0] == 'api' and args[1] == 'repos/' + self.name:
            if self.on_repository_read:
                self.on_repository_read()
            return {'full_name': self.name if self.reported_name is None else self.reported_name}
        if args[0] == 'api':
            path = args[1].split('/', 3)[3]
            if path.startswith('git/commits/'):
                return {'sha': MERGE, 'tree': {'sha': self.tree}, 'parents': [{'sha': p} for p in self.parents]}
            moved = self.hosted.get('refs/heads/master')
            if path.startswith('compare/') and moved and path.endswith('...' + moved):
                return {'status': 'diverged'}
            if path.startswith('compare/'):
                return {'status': 'ahead' if self.merged else 'diverged'}
            checks = self.trunk
            if self.security is not None and path.startswith('commits/' + str(self.remote_head) + '/'):
                checks = self.security
            rows = [{'name': n, 'status': s, 'conclusion': c} for n, (s, c) in checks.items()]
            if path.startswith('commits/' + MERGE + '/'):
                self.merge_reads += 1
                rows += [{'name': n, 'status': s, 'conclusion': c} for n, s, c in self.trunk_namesakes]
            return {'total_count': len(rows), 'check_runs': rows}
        return super().gh_json(*args)

    def git_transport(self, *args, **kwargs):
        if args[0] == 'ls-remote' and (args[-1] == 'refs/heads/master' or args[-1] in self.transport):
            value = self.transport.get(args[-1], self._truth(args[-1]))
            return b'' if value is None else f'{value}\t{args[-1]}\n'.encode()
        return super().git_transport(*args, **kwargs)

    def _guarded_push(self, destination, ref, sha, expected, permit=None):
        if permit is not None:
            permit()
        if set(sha) == {'0'}:
            assert expected == self.remote_head
            self._effect('delete', lambda: setattr(self, 'remote_head', None))
            return
        def apply():
            self.remote_head = sha
            if self.pr is not None:
                self.pr['headRefOid'] = sha
        self._effect('push', apply)


# A fresh interpreter: only the mission directory and the hosted state cross the process boundary.
CHILD = """
import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path[:0] = [sys.argv[1], sys.argv[2]]
spec = json.loads(Path(sys.argv[3]).read_text())
import test_mission_run as t
from ai_sdlc import cli
host = t.LifecycleDouble(Path(spec['repo']), spec['request'])
vars(host).update(spec['state'])
host.trunk = {'ci-gate': ('completed', 'success')}
out = io.StringIO()
with patch('ai_sdlc.delivery_native.NativeRemote', return_value=host), redirect_stdout(out):
    cli.main(spec['argv'])
print(json.dumps({'result': json.loads(out.getvalue().splitlines()[-1]), 'mutations': host.mutations}))
"""


REAL_REPLACE = os.replace


def _interrupted_record(source, target):
    """Stop just before the acceptance record is published: the journal is already in place."""
    if str(target).endswith('/acceptance.json'):
        raise KeyboardInterrupt
    return REAL_REPLACE(source, target)


class LifecycleTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        os.environ['XDG_STATE_HOME'] = str(Path(self.tmp.name) / 'state')
        self.git('config', 'user.name', fx.IDENTITY[0])
        self.git('config', 'user.email', fx.IDENTITY[1])
        self.request['pull_request']['title'] = 'Change a'
        self.host = LifecycleDouble(self.repo, self.request)
        self.directory = run.default_directory(self.repo, 'feature/test')
        durable = patch.object(run, '_durable', return_value=True)
        durable.start()
        self.addCleanup(durable.stop)

    def invoke(self, *argv, answer='', tty=False, host=None):
        stdin, out, err = fx.io.StringIO(answer), fx.io.StringIO(), fx.io.StringIO()
        double = host or self.host

        def bound(repo, request, *args):
            double.request = request  # the real adapter is built for the plan in hand
            return double

        with patch('ai_sdlc.delivery_native.NativeRemote', side_effect=bound), \
                patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=tty), \
                fx.redirect_stdout(out), fx.redirect_stderr(err):
            from ai_sdlc import cli
            code = cli.main(['mission', *argv])
        # The terminal summary is always on stderr; anything before it would be a prompt or notice.
        prompts, found, rest = err.getvalue().partition('KUWAKEN mission:')
        self.summary = found + rest
        return code, json.loads(out.getvalue().splitlines()[-1]), prompts

    def here(self, action, *more, **kwargs):
        return self.invoke(action, '--repo', str(self.repo), *more, **kwargs)

    def grant(self, *more):
        code, result, _ = self.here('grant', '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                                    '--base', 'master', *more, answer='YES\n', tty=True)
        self.assertEqual((code, result['phase']), (0, 'GATE_1_GRANTED'), result)
        return result

    def delivered(self):
        self.grant()
        code, result, prompts = self.here('resume', '--message', 'Change a')
        self.assertEqual((code, result['phase'], prompts), (0, 'AWAITING_GATE_2', ''), result)
        return result['candidate_sha']

    def accept(self, *more, **kwargs):
        kwargs.setdefault('answer', 'YES\n')
        kwargs.setdefault('tty', True)
        return self.here('accept', *more, **kwargs)

    def blocked(self, reason, action='resume', *more, **kwargs):
        before = list(self.host.mutations)
        code, result, _ = (self.accept(*more, **kwargs) if action == 'accept' else self.here(action, *more, **kwargs))
        self.assertEqual((result['reasons'], self.host.mutations), ([reason], before), result)
        self.assertIn(code, (1, 2, 3, 4))
        return result

    def fresh(self):
        self.tmp.cleanup()
        self.setUp()

    def test_grant_resume_accept_reaches_verified_closure_without_prompts_or_files(self):
        candidate = self.delivered()
        code, result, prompts = self.accept()
        self.assertEqual((code, result['phase'], result['merge_sha'], result['retirement']),
                         (0, 'CLOSED', MERGE, 'NOT_GRANTED'), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        receipt = json.loads(Path(result['receipt']).read_text())
        self.assertEqual((receipt['candidate_sha'], receipt['assurance'], receipt['independent_review']),
                         (candidate, 'POLICY_ONLY', 'NOT_RUN'))
        data = Path(result['receipt']).read_bytes()
        code, again, prompts = self.here('resume')
        self.assertEqual((code, again['phase'], prompts), (0, 'CLOSED', ''))
        self.assertEqual((Path(result['receipt']).read_bytes(), self.host.mutations), (data, CLOSURE_MUTATIONS))
        for line in (self.directory / 'MANIFEST.sha256').read_text().splitlines():
            digest, name = line.split('  ')
            if not name.endswith('.jsonl'):
                self.assertEqual(fx_sha(self.directory / name), digest, name)
        self.assertEqual(self.directory.stat().st_mode & 0o077, 0)

    def test_resume_without_a_description_or_a_terminal_says_exactly_what_next(self):
        self.blocked('GRANT_MISSING')
        self.grant()
        code, result, _ = self.here('resume')
        self.assertEqual((code, result['phase']), (2, 'NEEDS_CANDIDATE'))
        self.assertEqual(self.host.mutations, [])
        self.here('resume', '--message', 'Change a')
        result = self.blocked('NON_INTERACTIVE_APPROVAL_REQUIRED', 'accept', tty=False)
        self.assertEqual((result['phase'], result['next']),
                         ('HANDOFF', run.command('accept', self.repo, self.directory)))
        self.blocked('APPROVAL_REQUIRED', 'accept', answer='no\n')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_unavailable_capability_hands_off_the_one_resume_command(self):
        self.grant()
        with patch.object(self.host, 'gh_json', side_effect=native.d.Rejected('NATIVE_COMMAND_FAILED')):
            result = self.blocked('NATIVE_COMMAND_FAILED', 'resume', '--message', 'Change a')
        self.assertEqual((result['phase'], result['next']),
                         ('HANDOFF', run.command('resume', self.repo, self.directory)))
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.base)
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'AWAITING_GATE_2')

    def test_changes_outside_the_envelope_and_foreign_git_variables_refuse(self):
        self.grant()
        (self.repo / 'b.txt').write_text('outside')
        self.blocked('GRANT_PATH_OUTSIDE', 'resume', '--message', 'Change a')
        (self.repo / 'b.txt').unlink()
        os.environ['GIT_DIR'] = str(self.repo / '.git')
        self.blocked('UNSAFE_GIT_ENVIRONMENT', 'resume', '--message', 'Change a')
        del os.environ['GIT_DIR']
        os.environ.update(GIT_EDITOR='false', GIT_PAGER='cat')
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'AWAITING_GATE_2')

    def test_ci_states_stay_distinct_through_delivery_and_acceptance(self):
        self.grant()
        for rows, phase, code, reason in (
                ([{'name': 'ci-gate', 'bucket': 'pending'}], 'AWAITING_CI', 1, 'REQUIRED_CHECKS_PENDING'),
                ([{'name': 'ci-gate', 'bucket': 'fail'}], 'CI_FAILED', 4, 'REQUIRED_CHECKS_FAILED'),
                (b'authorization unavailable\n', 'CI_UNKNOWN', 3, 'REQUIRED_CHECKS_UNKNOWN')):
            self.host.ci_rows = rows
            done = self.here('resume', '--message', 'Change a')
            self.assertEqual((done[0], done[1]['phase']), (code, phase), done[1])
            self.blocked(reason, 'accept')
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_acceptance_drift_mutates_nothing(self):
        self.delivered()
        for change, restore, reason in (
                (dict(base_tip='f' * 40), dict(base_tip=self.base), 'REMOTE_BASE_MOVED'),
                (dict(draft=False), dict(draft=True), 'PR_DRAFT_STATE_UNEXPECTED')):
            vars(self.host).update(change)
            self.blocked(reason, 'accept')
            vars(self.host).update(restore)
        head, self.host.remote_head = self.host.remote_head, 'f' * 40
        self.blocked('REMOTE_HEAD_CHANGED', 'accept')
        self.host.remote_head = head
        self.host.pr['isCrossRepository'] = True
        self.blocked('PR_IDENTITY_MISMATCH', 'accept')
        self.host.pr['isCrossRepository'] = False
        (self.repo / 'a.txt').write_text('later')
        self.blocked('WORKTREE_CHANGED', 'accept')
        self.git('commit', '-am', 'later')
        self.blocked('COMMIT_IDENTITY_MISMATCH', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_altered_expired_relocated_or_substituted_acceptance_never_merges(self):
        self.delivered()
        self.host.deny = 'ready'
        self.assertEqual(self.accept()[1]['reasons'], ['CLOSURE_OUTCOME_UNRESOLVED'])
        self.host.deny = None
        path = self.directory / 'acceptance.json'
        original = path.read_bytes()

        def rewrite(reseal, **changes):
            value = dict(json.loads(original), **changes)
            if reseal:
                value['digest'] = d.digest({k: v for k, v in value.items() if k != 'digest'})
            path.write_bytes(d.canonical(value))

        rewrite(False, candidate_sha='f' * 40)
        self.blocked('GRANT_ALTERED')
        rewrite(True, candidate_sha='f' * 40)
        self.blocked('GRANT_ALTERED')
        rewrite(True, assurance='TECHNICALLY_ENFORCED')
        self.blocked('ASSURANCE_LABEL_UNPROVEN')
        path.write_bytes((self.directory / 'grant.json').read_bytes())
        self.blocked('GRANT_GATE_MISMATCH')
        path.write_bytes(original)
        copied = self.directory.parent / 'copied'
        shutil.copytree(self.directory, copied)
        copied.chmod(0o700)
        self.blocked('GRANT_RELOCATED', 'resume', '--mission', str(copied))
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_expired_acceptance_cannot_mutate(self):
        self.delivered()
        past = time.time() - 7200
        with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
            real = run.accept
            with patch.object(run, 'accept', lambda *a, **k: real(*a[:4], hours=1, clock=lambda: past)):
                self.accept()
        self.blocked('GRANT_EXPIRED')

    def test_denied_merge_is_not_retried_and_a_native_merge_is_reconciled(self):
        self.delivered()
        self.host.deny = 'merge'
        self.assertEqual(self.accept()[1]['reasons'], ['CLOSURE_OUTCOME_UNRESOLVED'])
        self.host.deny = None
        self.blocked('CLOSURE_OUTCOME_UNRESOLVED')
        self.assertEqual(self.host.mutations, ['push', 'create', 'ready'])
        sha = self.host.remote_head
        self.host.run('/bin/gh', ['pr', 'merge', '42', '--merge', '--match-head-commit', sha])  # owner, natively
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_trunk_results_gate_closure(self):
        for change, reason in ((dict(tree='f' * 40), 'TRUNK_TREE_MISMATCH'),
                               (dict(parents=['f' * 40, 'a' * 40]), 'TRUNK_PARENTS_MISMATCH'),
                               (dict(trunk={'ci-gate': ('completed', 'skipped')}), 'TRUNK_CHECKS_FAILED'),
                               (dict(trunk={'ci-gate': ('completed', 'failure')}), 'TRUNK_CHECKS_FAILED')):
            self.delivered()
            vars(self.host).update(change)
            self.assertEqual(self.accept()[1]['reasons'], [reason])
            self.assertFalse((self.directory / 'closure-receipt.json').exists())
            self.fresh()
        self.delivered()
        for trunk in ({}, {'ci-gate': ('in_progress', None)}):
            self.host.trunk = trunk
            code, result, _ = self.here('resume') if self.host.merged else self.accept()
            self.assertEqual((code, result['phase']), (1, 'AWAITING_TRUNK_CHECKS'))
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_interruption_around_ready_and_merge_never_replays(self):
        for name in ('ready', 'merge'):
            for when in ('before', 'after'):
                with self.subTest(step=name, when=when):
                    self.delivered()
                    self.host.crash = (when, name)
                    self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
                    self.host.crash = None
                    written = list(self.host.mutations)
                    code, result, _ = self.here('resume')
                    if when == 'after':
                        self.assertEqual(result['phase'], 'CLOSED', result)
                        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
                    else:
                        self.assertEqual((result['reasons'], self.host.mutations),
                                         (['CLOSURE_OUTCOME_UNRESOLVED'], written))
                    self.fresh()

    def test_interruption_around_the_receipt_reconciles(self):
        real = run._write
        for when in ('before', 'after'):
            self.delivered()

            def write(path, data):
                if path.name == 'closure-receipt.json':
                    if when == 'after':
                        real(path, data)
                    raise KeyboardInterrupt
                real(path, data)

            with patch.object(run, '_write', write):
                self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
            self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
            self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
            self.fresh()

    def merged_with_retirement(self):
        """Accept with retirement while the checkout still holds the branch, so the branch is retained."""
        self.delivered()
        code, result, _ = self.accept('--retire-branch')
        self.assertEqual((result['phase'], result['retirement']), ('CLOSED', 'RETAINED:RETIRE_BRANCH_CHECKED_OUT'))
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        return result

    def retirement(self):
        code, result, _ = self.here('resume', '--mission', str(self.directory))
        self.assertEqual(result['phase'], 'CLOSED', result)
        return result['retirement']

    def test_each_missing_retirement_prerequisite_retains_the_branch(self):
        self.merged_with_retirement()
        self.git('switch', '--detach')
        candidate = self.host.remote_head
        other = Path(self.tmp.name) / 'linked'
        self.git('worktree', 'add', str(other), 'feature/test')
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_BRANCH_CHECKED_OUT')
        shutil.rmtree(other)
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_WORKTREE_UNKNOWN')
        self.git('worktree', 'prune')
        self.host.remote_head = 'f' * 40
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_TIP_MOVED')
        self.host.remote_head = candidate
        self.git('update-ref', 'refs/heads/feature/test', self.base)
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_LOCAL_COMMITS')
        self.git('update-ref', 'refs/heads/feature/test', candidate)
        self.host.open_rows = [{'number': 7}]
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_OPEN_PULL_REQUEST')
        self.host.open_rows = []
        with patch.object(run, '_durable', return_value=False):
            self.assertEqual(self.retirement(), 'RETAINED:RETIRE_EVIDENCE_NOT_DURABLE')
        (self.directory / 'hold').write_text('incident')
        self.assertEqual(self.retirement(), 'RETAINED:RETIRE_HOLD')
        (self.directory / 'hold').unlink()
        with patch.object(self.host, 'contains', side_effect=[True, False]):
            self.assertEqual(self.retirement(), 'RETAINED:RETIRE_UNMERGED_COMMITS')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(self.retirement(), 'RETIRED')
        self.assertEqual(self.retirement(), 'RETIRED')
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS + ['delete'])

    def test_retirement_interruption_and_denial_never_replay(self):
        for fault in (('before', None), ('after', None), (None, 'delete')):
            with self.subTest(fault=fault):
                self.merged_with_retirement()
                self.git('switch', '--detach')
                if fault[0]:
                    self.host.crash = (fault[0], 'delete')
                    self.assertEqual(self.here('resume', '--mission', str(self.directory))[1]['phase'], 'UNKNOWN')
                    self.host.crash = None
                else:
                    self.host.deny = fault[1]
                    self.assertEqual(self.retirement(), 'RETAINED:CLOSURE_OUTCOME_UNRESOLVED')
                    self.host.deny = None
                self.assertEqual(self.retirement(),
                                 'RETIRED' if fault[0] == 'after' else 'RETAINED:CLOSURE_OUTCOME_UNRESOLVED')
                self.assertEqual(self.host.mutations.count('delete'), 1 if fault[0] == 'after' else 0)
                self.fresh()

    def test_interrupted_delivery_resumes_through_the_one_command(self):
        for name in ('push', 'create'):
            with self.subTest(after=name):
                self.grant()
                if name == 'push':
                    self.host.crash = ('after', 'push')
                else:
                    self.host.interrupt = 'create'
                self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'UNKNOWN')
                self.host.crash = self.host.interrupt = None
                self.assertEqual(self.here('resume')[1]['phase'], 'AWAITING_GATE_2')
                self.assertEqual(self.host.mutations, ['push', 'create'])
                self.assertEqual(self.git('rev-list', '--count', 'HEAD').strip(), '2')
                self.fresh()

    def test_interrupted_gate_two_capture_is_preserved_and_captured_again(self):
        self.delivered()
        with patch.object(run.os, 'replace', _interrupted_record):
            self.assertEqual(self.accept()[1]['phase'], 'UNKNOWN')
        self.blocked('ACCEPTANCE_INCOMPLETE')
        self.assertEqual(self.accept()[1]['phase'], 'CLOSED')
        self.assertEqual(len(list(self.directory.glob('closure.interrupted-*.jsonl'))), 1)

    def test_a_fresh_process_resumes_from_the_mission_directory_alone(self):
        self.delivered()
        self.host.trunk = {}
        self.assertEqual(self.accept()[1]['phase'], 'AWAITING_TRUNK_CHECKS')
        keys = ('remote_head', 'pr', 'draft', 'merged', 'base_tip', 'tree', 'parents', 'mutations')
        spec = Path(self.tmp.name) / 'process.json'
        spec.write_text(json.dumps(dict(
            repo=str(self.repo), request=self.request, state={k: getattr(self.host, k) for k in keys},
            argv=['mission', 'resume', '--repo', str(self.repo), '--mission', str(self.directory),
                  '--executor', 'another-provider'])))
        tests = str(Path(__file__).resolve().parent)
        root = str(Path(run.__file__).resolve().parents[1])
        done = subprocess.run([sys.executable, '-I', '-B', '-c', CHILD, root, tests, str(spec)],
                              capture_output=True, text=True, timeout=120, cwd=self.tmp.name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        result = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual((result['result']['phase'], result['mutations']), ('CLOSED', CLOSURE_MUTATIONS))
        declared = json.loads((self.directory / 'evidence' / 'executor.json').read_text())
        self.assertEqual(declared['declared_executor'], 'another-provider')

    # ---- one correction under one grant ----

    def corrected(self, text='corrected'):
        (self.repo / 'a.txt').write_text(text)
        return self.here('resume', '--message', 'Correct a')

    def failed_candidate(self, attempts='2'):
        self.grant('--attempts', attempts)
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'fail'}]
        result = self.here('resume', '--message', 'Change a')[1]
        self.assertEqual(result['phase'], 'CI_FAILED', result)
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        return result['candidate_sha']

    def test_one_correction_gets_its_own_identity_journal_and_evidence_then_closes(self):
        first = self.failed_candidate()
        before = {n: (self.directory / n).read_bytes() for n in ('mission.jsonl', 'delivery.jsonl', 'plan.json')}
        code, result, _ = self.corrected()
        self.assertEqual((code, result['phase']), (0, 'AWAITING_GATE_2'), result)
        second = result['candidate_sha']
        self.assertEqual(self.git('rev-parse', second + '^').strip(), first)
        self.assertEqual(self.host.mutations, ['push', 'create', 'push'])
        for name, data in before.items():
            self.assertEqual((self.directory / name).read_bytes(), data, name)
        for name in ('mission-2.jsonl', 'delivery-2.jsonl', 'plan-2.json', 'evidence/delivery-2.json'):
            self.assertTrue((self.directory / name).exists(), name)
        self.assertIn('attempt 2', self.summary)
        (self.repo / 'a.txt').write_text('third')
        self.blocked('GRANT_ATTEMPT_EXHAUSTED', 'resume', '--message', 'Again')
        self.git('checkout', '--', 'a.txt')
        code, closed, _ = self.accept()
        self.assertEqual((closed['phase'], closed['candidate_sha']), ('CLOSED', second), closed)
        self.assertEqual(json.loads(Path(closed['receipt']).read_text())['parents'], [self.base, second])
        (self.repo / 'a.txt').write_text('after acceptance')
        self.blocked('CANDIDATE_ALREADY_ACCEPTED', 'resume', '--message', 'Late')

    def test_correction_refuses_without_spending_anything(self):
        def moved_base():
            self.host.base_tip = 'd' * 40

        def ready_pr():
            self.host.draft = False

        def moved_head():
            self.host.remote_head = 'f' * 40

        def outside():
            (self.repo / 'b.txt').write_text('outside')

        for reason, attempts, prepare in (
                ('GRANT_ATTEMPT_EXHAUSTED', '1', None), ('REMOTE_BASE_MOVED', '2', moved_base),
                ('CORRECTION_REMOTE_STATE', '2', ready_pr), ('CORRECTION_REMOTE_STATE', '2', moved_head),
                ('GRANT_PATH_OUTSIDE', '2', outside)):
            with self.subTest(reason=reason, prepare=prepare):
                self.failed_candidate(attempts)
                if prepare:
                    prepare()
                (self.repo / 'a.txt').write_text('corrected')
                self.blocked(reason, 'resume', '--message', 'Correct a')
                self.assertFalse((self.directory / 'mission-2.jsonl').exists())
                self.fresh()

    def test_expired_grant_allows_no_correction(self):
        self.failed_candidate()
        later = time.time() + 80 * 3600
        with patch.object(run.m.time, 'time', return_value=later):
            with self.assertRaisesRegex(native.d.Rejected, 'GRANT_EXPIRED'):
                with run.m.Mission(self.repo, self.directory, clock=lambda: later) as held:
                    held.correctable()

    def test_unsettled_first_attempt_cannot_be_corrected(self):
        self.grant('--attempts', '2')
        self.host.interrupt = 'create'
        self.assertEqual(self.here('resume', '--message', 'Change a')[1]['phase'], 'UNKNOWN')
        self.host.interrupt = None
        self.corrected()
        self.assertFalse((self.directory / 'mission-2.jsonl').exists())
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_a_candidate_replaced_during_the_gate_two_question_is_not_accepted(self):
        self.delivered()
        real, calls = run._plan, []

        def replaced(*args):
            gate1, plan = real(*args)
            calls.append(1)
            return gate1, dict(plan, digest='0' * 64) if len(calls) > 1 else plan

        with patch.object(run, '_plan', replaced):
            self.blocked('ACCEPTANCE_STALE', 'accept')
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_an_acceptance_never_carries_over_to_another_candidate(self):
        self.delivered()
        self.host.trunk = {}
        self.assertEqual(self.accept()[1]['phase'], 'AWAITING_TRUNK_CHECKS')
        with patch.object(run, '_sidecar', return_value={'binding': {'sha': 'a' * 40}}):
            self.blocked('ACCEPTANCE_STALE')

    def test_attempt_limit_is_bounded_at_capture(self):
        stdin = fx.io.StringIO('YES\n')
        with patch('sys.stdin', stdin), patch.object(stdin, 'isatty', return_value=True), \
                fx.redirect_stderr(fx.io.StringIO()):
            from ai_sdlc import cli
            self.assertEqual(cli.main(['mission', 'grant', '--repo', str(self.repo), '--mission-text', 'x',
                                       '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master',
                                       '--attempts', '3']), 2)
        self.assertFalse((self.directory / 'grant.json').exists())

    # ---- bounded waiting ----

    def waiting(self, seconds, steps, **kwargs):
        now = [0.0]

        def sleep(interval):
            now[0] += interval
            if steps:
                steps.pop(0)()

        def bound(repo, request, *args):
            self.host.request = request
            return self.host

        err = fx.io.StringIO()
        with patch('ai_sdlc.delivery_native.NativeRemote', side_effect=bound), fx.redirect_stderr(err):
            result = run.wait(self.repo, self.directory, seconds, clock=lambda: now[0], sleep=sleep, **kwargs)
        return result, err.getvalue(), now[0]

    def test_wait_covers_the_grant_capture_and_pending_checks(self):
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        result, said, elapsed = self.waiting(
            100, [lambda: self.grant(), lambda: setattr(self.host, 'ci_rows', [{'name': 'ci-gate', 'bucket': 'pass'}])],
            message='Change a', facts=('Change a', ['a.txt'], ['ci-gate']))
        self.assertEqual((result['phase'], elapsed), ('AWAITING_GATE_2', 20.0), result)
        self.assertIn("mission grant", said)
        self.assertIn("--mission-text 'Change a' --allow a.txt --check ci-gate", said)
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_wait_is_bounded_and_never_retries_a_refusal(self):
        with self.assertRaisesRegex(native.d.Rejected, 'GRANT_MISSING'):
            self.waiting(25, [])
        self.grant()
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pending'}]
        result, _, elapsed = self.waiting(25, [], message='Change a')
        self.assertEqual((result['phase'], elapsed), ('AWAITING_CI', 25.0))
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.host.remote_head = 'f' * 40
        with self.assertRaises(native.d.Rejected):
            self.waiting(1000, [self.fail])
        for value in ('0', '3601', 'x'):
            self.assertEqual(self.refused_usage('--wait', value), 2)

    def refused_usage(self, *more):
        with fx.redirect_stderr(fx.io.StringIO()):
            from ai_sdlc import cli
            return cli.main(['mission', 'resume', '--repo', str(self.repo), *more])

    # ---- terminal outcomes ----

    def test_missing_grant_prints_the_complete_command_from_the_given_facts(self):
        code, result, _ = self.here('resume', '--mission-text', "Fix the owner's bug", '--allow', 'a.txt',
                                    '--check', 'ci-gate', '--attempts', '2')
        self.assertEqual(result['reasons'], ['GRANT_MISSING'])
        argv = shlex.split(result['next'])
        self.assertEqual(argv[1:3], ['mission', 'grant'])
        self.assertEqual(argv[argv.index('--mission-text') + 1], "Fix the owner's bug")
        self.assertEqual(argv[-2:], ['--attempts', '2'])
        self.assertIn('Decision:     Gate 1', self.summary)

    def test_next_uses_the_launcher_that_was_invoked(self):
        launcher = Path(self.tmp.name) / 'kuwaken'
        launcher.write_text('')
        with patch.object(sys, 'argv', [str(launcher)]):
            self.assertEqual(shlex.split(run.command('resume', self.repo, self.directory))[0], str(launcher))
        with patch.object(sys, 'argv', ['/x/unittest']):
            self.assertTrue(run.command('resume', self.repo, self.directory).startswith('kuwaken mission resume '))

    def test_every_phase_states_outcome_limits_decision_and_next_on_stderr(self):
        self.here('resume')
        summaries = [self.summary]
        self.grant()
        self.here('resume')
        summaries.append(self.summary)
        self.here('resume', '--message', 'Change a')
        summary = self.summary
        summaries.append(summary)
        self.assertIn('required checks CI_PASS', summary)
        self.assertIn('Decision:     Gate 2', summary)
        self.host.crash = ('after', 'merge')
        code, result, _ = self.accept()
        summary = self.summary
        summaries.append(summary)
        self.assertEqual(result['phase'], 'UNKNOWN')
        for needle in ('Interrupted:  KeyboardInterrupt', 'Acceptance:   persisted',
                       'done ready; begun without a recorded outcome merge'):
            self.assertIn(needle, summary)
        self.assertIn('CLOSURE_INTERRUPTED', (self.directory / 'closure.jsonl').read_text())
        self.host.crash = None
        code, result, _ = self.here('resume')
        summary = self.summary
        summaries.append(summary)
        self.assertEqual(result['phase'], 'CLOSED', result)
        self.assertNotIn('next', result)
        self.assertIn('Next:         none', summary)
        for text in summaries:
            for label in ('KUWAKEN mission:', 'Outcome:', 'Limitations:', 'Decision:', 'Next:'):
                self.assertIn(label, text)

    def test_a_retained_branch_offers_no_misleading_next(self):
        self.assertNotIn('next', self.merged_with_retirement())

    def test_unreadable_state_never_breaks_the_summary(self):
        self.directory.mkdir(parents=True, mode=0o700)
        (self.directory / 'closure.jsonl').write_bytes(b'\xff\n')
        text = run.render(dict(phase='BLOCKED', reasons=['A\x1b[2J'], next='x\ny'), self.directory)
        self.assertNotIn('\x1b', text)
        self.assertIn('Next:         x?y', text)

    def test_volatile_directories_are_not_durable_evidence(self):
        patch.stopall()
        self.assertFalse(run._durable(Path('/tmp/mission')))
        self.assertTrue(run._durable(Path('/var/lib/kuwaken/mission')))

    def test_generated_grant_command_initializes_absent_default_directory(self):
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/master')
        self.assertFalse(self.directory.exists())
        code, missing, _ = self.here('resume', '--mission-text', 'Change a', '--allow', 'a.txt',
                                     '--check', 'ci-gate', '--attempts', '2')
        self.assertEqual((code, missing['reasons']), (2, ['GRANT_MISSING']))
        argv = shlex.split(missing['next'])
        self.assertEqual(argv[1:3], ['mission', 'grant'])
        self.assertIn('--mission', argv)
        self.assertEqual(argv[argv.index('--mission') + 1], str(self.directory))
        code, granted, _ = self.invoke(*argv[2:], answer='YES\n', tty=True)
        self.assertEqual((code, granted['phase']), (0, 'GATE_1_GRANTED'), granted)
        self.assertTrue(self.directory.is_dir())
        self.assertEqual(self.directory.stat().st_mode & 0o077, 0)
        self.assertTrue((self.directory / 'grant.json').is_file())
        self.assertTrue((self.directory / 'context.json').is_file())

    def test_grant_rejects_unsafe_paths_and_absent_custom_directory(self):
        # Symlink ancestor in XDG_STATE_HOME must be rejected before creating anything.
        real_state = Path(self.tmp.name) / 'real-state'
        real_state.mkdir(mode=0o700)
        link_state = Path(self.tmp.name) / 'link-state'
        os.symlink(real_state, link_state)
        with patch.dict(os.environ, {'XDG_STATE_HOME': str(link_state)}):
            target = run.default_directory(self.repo, 'feature/test')
            res = self.blocked('UNSAFE_PATH', 'grant', '--mission', str(target),
                               '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                               '--base', 'master', answer='YES\n', tty=True)
            self.assertFalse(target.exists())
            self.assertIn('mission grant', res['next'])
        # Default directory inside the repository must be rejected before creating anything.
        with patch.dict(os.environ, {'XDG_STATE_HOME': str(self.repo / 'inside-state')}):
            inside = run.default_directory(self.repo, 'feature/test')
            self.blocked('JOURNAL_INSIDE_REPOSITORY', 'grant', '--mission', str(inside),
                         '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                         '--base', 'master', answer='YES\n', tty=True)
            self.assertFalse((self.repo / 'inside-state').exists())
        # Pre-existing default directory with non-private permissions must be rejected.
        self.directory.mkdir(parents=True, mode=0o755)
        os.chmod(self.directory, 0o755)
        self.blocked('NATIVE_PRIVATE_JOURNAL_REQUIRED', 'grant', '--mission', str(self.directory),
                     '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                     '--base', 'master', answer='YES\n', tty=True)
        self.assertFalse((self.directory / 'grant.json').exists())
        shutil.rmtree(self.directory)
        # Non-default explicit --mission that does not exist must not be auto-created.
        custom = Path(self.tmp.name) / 'custom-absent'
        code, res, _ = self.here('grant', '--mission', str(custom), '--mission-text', 'Change a',
                                 '--allow', 'a.txt', '--check', 'ci-gate', '--base', 'master',
                                 answer='YES\n', tty=True)
        self.assertEqual((code, res['phase']), (3, 'UNKNOWN'))
        self.assertFalse(custom.exists())
        self.assertIn('mission grant', res['next'])

    def test_failed_grant_capture_states_actionable_next_command(self):
        # Non-TTY capture hands off the runnable grant command.
        res = self.blocked('NON_INTERACTIVE_APPROVAL_REQUIRED', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', tty=False)
        self.assertEqual(res['phase'], 'HANDOFF')
        self.assertEqual(res['next'], run.grant_command(self.repo, self.directory, 'Change a', ['a.txt'], ['ci-gate']))
        self.assertIn('Next:         ' + res['next'], self.summary)
        # Declined capture returns the runnable grant command.
        res = self.blocked('APPROVAL_REQUIRED', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='no\n', tty=True)
        self.assertEqual(res['next'], run.grant_command(self.repo, self.directory, 'Change a', ['a.txt'], ['ci-gate']))
        # Duplicate grant after capture directs to resume.
        self.grant('--mission', str(self.directory))
        res = self.blocked('GRANT_EXISTS', 'grant', '--mission', str(self.directory),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='YES\n', tty=True)
        self.assertEqual(res['next'], run.command('resume', self.repo, self.directory))
        # Unsafe explicit --mission symlink points next at the safe default directory, not the symlink.
        bad_link = Path(self.tmp.name) / 'bad-mission-link'
        os.symlink(self.directory, bad_link)
        res = self.blocked('UNSAFE_PATH', 'grant', '--mission', str(bad_link),
                           '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                           '--base', 'master', answer='YES\n', tty=True)
        self.assertNotIn(str(bad_link), res['next'])
        self.assertIn(str(self.directory), res['next'])

    def test_no_changes_to_deliver_surfaces_actionable_guidance(self):
        (self.repo / 'a.txt').write_text('one\n')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'clean')
        self.grant()
        self.blocked('NO_CHANGES_TO_DELIVER', 'resume', '--message', 'Change a')
        self.assertIn('Edit authorized paths and verify locally', self.summary)

    def guided(self, *, answer='YES\nYES\n', fake_result=True, extra=(), **kwargs):
        target = Path(self.tmp.name) / 'guided'
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self.host.repo = target
        base = self.git('rev-parse', 'HEAD').strip()

        def worker(repo, directory, captured, executable, verification):
            self.assertTrue((directory / 'grant.json').is_file())
            self.assertTrue((directory / 'baseline.json').is_file())
            self.assertEqual(self.host.mutations, [])
            self.assertEqual(verification, ['fixture-check'])
            (repo / 'a.txt').write_text('guided change\n')
            if fake_result:
                worker_dir = directory / 'worker'
                worker_dir.mkdir(mode=0o700)
                (worker_dir / 'check.log').write_text('fixture output\n')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [{'command': 'fixture-check', 'exit_code': 0, 'evidence': 'check.log'}],
                    'required_verification': ['fixture-check'], 'execution_state': 'complete',
                    'claimed_status': 'PASS',
                }))

        which = shutil.which
        with patch.object(run.shutil, 'which', side_effect=lambda tool: '/fake/codex' if tool == 'codex' else which(tool)), \
                patch.object(run, '_run_guided_worker', side_effect=worker) as launched:
            outcome = self.here('resume', '--guided', '--start-sha', base, '--checkout', str(target),
                                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                                '--verify-command', 'fixture-check', '--wait', '1', *extra, answer=answer, tty=True,
                                **kwargs)
        self.guided_target = target
        self.guided_directory = run.default_directory(target, 'feature/test')
        self.guided_launches = launched.call_count
        return outcome

    def test_guided_worker_uses_checked_native_policy_before_starting(self):
        grant_result = self.grant()
        captured = d.load(self.directory / 'grant.json')
        self.assertEqual(captured['digest'], grant_result['grant_sha256'])
        with patch.object(run, '_codex_config', return_value=(
                {'default_permissions': ':workspace', 'approval_policy': 'never'}, None)) as inspect:
            with self.assertRaisesRegex(d.Rejected, 'explicit native permission profile'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/codex', ['fixture-check'])
        inspect.assert_called_once()
        self.assertFalse((self.directory / 'worker' / 'codex.jsonl').exists())
        self.assertEqual(self.host.mutations, [])

    def test_guided_fixture_closes_with_one_invocation_two_prompts_and_one_worker(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, prompts = self.guided()
        self.assertEqual((code, result['phase'], self.guided_launches), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertLessEqual(len(self.summary.rsplit('KUWAKEN mission:', 1)[-1].split()), 100)
        self.assertEqual(d.load(Path(result['receipt']))['trunk_checks'],
                         {'ci-gate': 'pass', 'CodeQL': 'pass'})

    def test_guided_declined_grant_does_not_start_worker(self):
        code, result, prompts = self.guided(answer='NO\n')
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['APPROVAL_REQUIRED'], 0), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, [])

    def test_guided_declined_gate_two_leaves_exact_candidate(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided(answer='YES\nNO\n')
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['APPROVAL_REQUIRED'], 1), result)
        self.assertEqual(self.host.mutations, ['push', 'create'])
        self.assertIn('mission accept', result['next'])

    def test_guided_requires_result_before_any_delivery(self):
        code, result, _ = self.guided(fake_result=False)
        self.assertEqual((code, result['reasons'], self.guided_launches), (2, ['GUIDED_RESULT_MISSING'], 1), result)
        self.assertEqual(self.host.mutations, [])
        self.assertIn('--message', result['next'])

    def test_guided_waits_for_trunk_security_and_resumes_without_replay(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided()
        self.assertEqual((code, result['phase']), (1, 'AWAITING_TRUNK_CHECKS'), result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, _ = self.invoke('resume', '--repo', str(self.guided_target))
        self.assertEqual((code, result['phase']), (0, 'CLOSED'), result)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_guided_failing_candidate_security_prevents_gate_two(self):
        self.host.security = {'CodeQL': ('completed', 'failure')}
        code, result, prompts = self.guided()
        self.assertEqual((code, result['phase']), (4, 'CI_FAILED'), result)
        self.assertEqual(prompts.count('Type YES'), 1)
        self.assertEqual(self.host.mutations, ['push', 'create'])

    def realistic_trunk(self, **kwargs):
        """As hosted: the pull request reports the CodeQL aggregate; a push to the base reports only the analyses."""
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        return self.guided(**kwargs)

    def resume_guided(self):
        return self.invoke('resume', '--repo', str(self.guided_target))

    def test_guided_explicit_trunk_security_closes_on_a_trunk_without_the_candidate_aggregate(self):
        code, result, prompts = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual((code, result.get('phase'), self.guided_launches), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(d.load(Path(result['receipt']))['trunk_checks'],
                         dict.fromkeys(['ci-gate', *ANALYSES], 'pass'))
        accepted = d.load(self.guided_directory / 'acceptance.json')
        self.assertEqual((accepted['trunk_security_checks'], accepted['required_checks']),
                         (sorted(ANALYSES), ['ci-gate']))
        self.assertEqual(d.load(self.guided_directory / 'context.json')['security_checks'], ['CodeQL'])
        for name in ANALYSES:
            self.assertIn(name, d.load(self.guided_directory / 'grant.json')['mission'])

    def test_guided_without_trunk_names_keeps_records_and_stays_fail_closed(self):
        code, result, _ = self.realistic_trunk()
        self.assertEqual((code, result['phase'], result['checks']['CodeQL']),
                         (1, 'AWAITING_TRUNK_CHECKS', 'pending'), result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        for name in ('context.json', 'acceptance.json'):
            self.assertNotIn('trunk_security_checks', d.load(self.guided_directory / name))

    def test_trunk_security_rejects_missing_pending_skipped_failed_and_ambiguous_checks(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        code, result, _ = self.guided(extra=TRUNK_FLAGS)  # the trunk reports ci-gate and nothing else
        self.assertEqual((code, result.get('phase')), (1, 'AWAITING_TRUNK_CHECKS'), result)
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        name = ANALYSES[0]
        for state, expected in ((None, 'pending'), (('in_progress', None), 'pending'),
                                (('completed', 'skipped'), 'fail'), (('completed', 'neutral'), 'fail'),
                                (('completed', 'failure'), 'fail')):
            with self.subTest(state=state):
                self.host.trunk.pop(name, None)
                if state:
                    self.host.trunk[name] = state
                code, result, _ = self.resume_guided()
                if expected == 'pending':
                    self.assertEqual((code, result['phase'], result['checks'][name]),
                                     (1, 'AWAITING_TRUNK_CHECKS', 'pending'), result)
                else:
                    self.assertEqual(result['reasons'], ['TRUNK_CHECKS_FAILED'], result)
                self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk[name] = ('completed', 'success')
        self.host.trunk_namesakes = [(name, 'completed', 'success')]
        code, result, _ = self.resume_guided()
        self.assertEqual(result['reasons'], ['TRUNK_CHECK_AMBIGUOUS'], result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
        self.host.trunk_namesakes = []
        code, result, _ = self.resume_guided()
        self.assertEqual((code, result['phase']), (0, 'CLOSED'), result)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_explicit_trunk_closure_decides_from_one_check_run_response(self):
        # Two reads would let a pass that the second response already supersedes close the mission.
        code, result, _ = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual((code, result.get('phase'), self.host.merge_reads), (0, 'CLOSED', 1), result)

    def test_explicit_trunk_closure_refuses_namesakes_of_required_ci_too(self):
        self.host.trunk_namesakes = [('ci-gate', 'completed', 'success')]
        _, result, _ = self.realistic_trunk(extra=TRUNK_FLAGS)
        self.assertEqual(result['reasons'], ['TRUNK_CHECK_AMBIGUOUS'], result)
        self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())

    def test_namesake_handling_without_trunk_names_is_unchanged(self):
        self.host.trunk_namesakes = [('ci-gate', 'completed', 'success')]
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        code, result, _ = self.guided()
        self.assertEqual((code, result.get('phase')), (0, 'CLOSED'), result)

    def test_trunk_names_do_not_weaken_candidate_security(self):
        for state, expected in ((('completed', 'failure'), 'CI_FAILED'), (None, 'AWAITING_SECURITY_CHECKS')):
            with self.subTest(expected=expected):
                self.fresh()
                self.host.security = {'CodeQL': state} if state else {}
                self.host.security.update({name: ('completed', 'success') for name in ANALYSES})
                _, result, prompts = self.guided(extra=TRUNK_FLAGS)
                self.assertEqual(result.get('phase'), expected, result)
                self.assertEqual(prompts.count('Type YES'), 1)
                self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_trunk_names_cannot_be_changed_after_gate_one(self):
        for name, mutate in (('removed', lambda row: row.pop('trunk_security_checks')),
                             ('narrowed', lambda row: row.update(trunk_security_checks=[ANALYSES[0]])),
                             ('emptied', lambda row: row.update(trunk_security_checks=[]))):
            with self.subTest(name=name):
                self.fresh()
                self.host.security = {'CodeQL': ('completed', 'success')}
                _, result, _ = self.guided(answer='YES\nNO\n', extra=TRUNK_FLAGS)
                self.assertEqual(result['reasons'], ['APPROVAL_REQUIRED'], result)
                where = ('--repo', str(self.guided_target))
                path = self.guided_directory / 'context.json'
                row = d.load(path)
                mutate(row)
                path.write_bytes(d.canonical(row) + b'\n')
                _, result, _ = self.invoke('accept', *where, answer='YES\n', tty=True)
                self.assertEqual(result['reasons'], ['MISSION_CONTEXT_MISMATCH'], result)
                self.assertEqual(self.host.mutations, ['push', 'create'])

    def test_trunk_names_cannot_be_changed_after_gate_two(self):
        self.host.security = {'CodeQL': ('completed', 'success')}
        _, result, _ = self.guided(extra=TRUNK_FLAGS)
        self.assertEqual(result.get('phase'), 'AWAITING_TRUNK_CHECKS', result)
        path = self.guided_directory / 'acceptance.json'
        original = path.read_bytes()
        for name, mutate, reseal, reason in (
            ('edited', lambda row: row.update(trunk_security_checks=['ci-gate']), False, 'GRANT_ALTERED'),
            ('resealed', lambda row: row.update(trunk_security_checks=['ci-gate']), True, 'GRANT_ALTERED'),
            ('removed', lambda row: row.pop('trunk_security_checks'), True, 'GRANT_ALTERED'),
            ('unsorted', lambda row: row['trunk_security_checks'].reverse(), True, 'TRUNK_SECURITY_INVALID'),
        ):
            with self.subTest(name=name):
                row = d.load(path)
                mutate(row)
                if reseal:
                    row['digest'] = d.digest({k: v for k, v in row.items() if k != 'digest'})
                path.write_bytes(d.canonical(row) + b'\n')
                _, result, _ = self.resume_guided()
                self.assertEqual(result['reasons'], [reason], result)
                self.assertFalse((self.guided_directory / 'closure-receipt.json').exists())
                path.write_bytes(original)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)

    def test_trunk_security_usage_is_refused_before_any_authority(self):
        for name, extra in (('empty', ('--trunk-security-check', '')),
                            ('missing value', ('--trunk-security-check',))):
            with self.subTest(name=name):
                code, _, _ = self.invoke_usage('resume', '--guided', '--start-sha', 'a' * 40, '--checkout',
                                               str(Path(self.tmp.name) / 'unused'), '--branch', 'feature/test',
                                               '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt',
                                               '--check', 'ci-gate', '--security-check', 'CodeQL',
                                               '--verify-command', 'fixture-check', *extra)
                self.assertEqual(code, 2)
        code, _, err = self.invoke_usage('resume', '--guided', '--start-sha', 'a' * 40, '--checkout',
                                         str(Path(self.tmp.name) / 'unused'), '--branch', 'feature/test',
                                         '--base', 'master', '--mission-text', 'Change a', '--allow', 'a.txt',
                                         '--check', 'ci-gate', '--no-security-checks',
                                         '--verify-command', 'fixture-check', '--trunk-security-check', 'X')
        self.assertEqual(code, 2)
        self.assertIn('usage:', err)
        self.assertFalse((Path(self.tmp.name) / 'unused').exists())
        self.delivered()
        code, _, err = self.invoke_usage('accept', '--repo', str(self.repo), '--trunk-security-check', 'X')
        self.assertEqual(code, 2)
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def invoke_usage(self, *argv):
        from ai_sdlc import cli
        tty, out, err = fx.io.StringIO('YES\nYES\n'), fx.io.StringIO(), fx.io.StringIO()
        with patch('ai_sdlc.delivery_native.NativeRemote', return_value=self.host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stdout(out), fx.redirect_stderr(err):
            code = cli.main(['mission', *argv])
        return code, out.getvalue(), err.getvalue()

    def _add_context_to_repo(self):
        (self.repo / 'AGENTS.md').write_text('Repository instructions.\n', encoding='utf-8')
        skill = self.repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md'
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text('KUWAKEN skill.\n', encoding='utf-8')
        self.git('add', 'AGENTS.md', '.agents/skills/kuwaken/SKILL.md')
        self.git('commit', '-m', 'Add context')

    def test_guided_copilot_end_to_end_reuses_lifecycle_with_narrow_profile_and_fresh_usage(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()
        target = Path(self.tmp.name) / 'guided-copilot'
        self.host.repo = target
        self.host.base_tip = base
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk['CodeQL'] = ('completed', 'success')
        seen_argv = []
        seen_env = {}

        class FakeCopilotProcess:
            pid = 99999

            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                seen_argv.extend(argv)
                seen_env.update(env)
                worker_dir = Path(env['KUWAKEN_EVIDENCE_DIR'])
                (Path(cwd) / 'a.txt').write_text('copilot guided change\n', encoding='utf-8')
                (worker_dir / 'verification.log').write_text('ok\n', encoding='utf-8')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided-copilot', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [{'command': 'git diff --check', 'exit_code': 0, 'evidence': 'verification.log'}],
                    'required_verification': ['git diff --check'], 'execution_state': 'complete',
                    'claimed_status': 'PASS',
                }), encoding='utf-8')
                (worker_dir / 'copilot-usage.json').write_text(json.dumps({
                    'totalUserRequests': 1, 'totalPremiumRequestCost': 1, 'totalNanoAiu': 500,
                    'tokenDetails': {'input': {'tokenCount': 10}, 'output': {'tokenCount': 20}},
                }), encoding='utf-8')
                stdout.write((json.dumps({
                    'type': 'tool.execution_complete', 'data': {'success': False, 'error': {'code': 'denied'}},
                }) + '\n').encode('utf-8'))

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        which = shutil.which
        real_popen = subprocess.Popen
        worker_launches = []

        def dispatch_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                worker_launches.append(argv)
                return FakeCopilotProcess(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                          kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda tool, **kw: '/fake/copilot' if tool == 'copilot' else which(tool, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=dispatch_popen):
            code, result, prompts = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                '--verify-command', 'git diff --check', '--wait', '1', answer='YES\nYES\n', tty=True)
        self.assertEqual((code, result['phase'], len(worker_launches)), (0, 'CLOSED', 1), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 2)
        self.assertEqual(self.host.mutations, CLOSURE_MUTATIONS)
        self.assertEqual(seen_argv[0], '/fake/copilot')
        self.assertIn('--output-format', seen_argv)
        self.assertIn('json', seen_argv)
        self.assertIn('-p', seen_argv)
        self.assertIn('--no-auto-update', seen_argv)
        self.assertIn('write(%s)' % (target / 'a.txt'), seen_argv)
        self.assertFalse(any(a.startswith('write(') and '*' in a for a in seen_argv))
        self.assertIn('shell(git commit:*)', seen_argv)
        self.assertIn('shell(git push:*)', seen_argv)
        self.assertFalse(any(a.startswith('--allow-all') or a == '--yolo' for a in seen_argv))
        mdir = run.default_directory(target, 'feature/test')
        ev = d.load(mdir / 'evidence' / 'guided-worker.json')
        self.assertEqual((ev['provider'], ev['worker_commands'], ev['runtime_denials']), ('copilot', 1, 1))
        self.assertEqual(ev['reported_usage']['dollar_cost'], 'UNKNOWN')
        self.assertEqual(ev['native_approval_prompts'], 'UNKNOWN')

    def test_guided_copilot_blocks_missing_context_second_worker_and_invalid_artifacts(self):
        # Missing Copilot context blocks before Gate 1 capture and never launches a worker.
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        base = self.git('rev-parse', 'HEAD').strip()
        target = Path(self.tmp.name) / 'guided-copilot-noctx'
        which = shutil.which
        real_popen = subprocess.Popen
        copilot_calls = []

        def guard_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                copilot_calls.append(argv)
                raise AssertionError('copilot should not launch')
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda tool, **kw: '/fake/copilot' if tool == 'copilot' else which(tool, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=guard_popen):
            code, blocked, prompts = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Change a',
                '--allow', 'a.txt', '--check', 'ci-gate', '--security-check', 'CodeQL',
                '--verify-command', 'fixture-check', '--wait', '1', answer='YES\n', tty=True)
        self.assertEqual((code, blocked['reasons']), (2, ['COPILOT_CONTEXT_UNAVAILABLE']), blocked)
        self.assertEqual(prompts.count('Type YES'), 0)
        self.assertEqual(copilot_calls, [])

        # Invalid usage JSON fails closed and a second worker launch is refused.
        self.git('checkout', '-q', '-b', 'feature/test')
        self._add_context_to_repo()
        grant_res = self.grant()
        captured = d.load(self.directory / 'grant.json')
        self.assertEqual(captured['digest'], grant_res['grant_sha256'])
        run._scope_command('baseline', self.repo, self.directory, out=self.directory / 'baseline.json')
        (self.directory / 'baseline.json').chmod(0o600)

        class BadUsageProc:
            pid = 99998

            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                (Path(env['KUWAKEN_EVIDENCE_DIR']) / 'copilot-usage.json').write_text('{bad', encoding='utf-8')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def bad_usage_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return BadUsageProc(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                    kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.subprocess, 'Popen', side_effect=bad_usage_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_USAGE_ARTIFACT_INVALID'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
        # Second worker into the same execution is refused without launching.
        with patch.object(run.subprocess, 'Popen', side_effect=guard_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_WORKER_ALREADY_RAN'):
                run._run_guided_worker(self.repo, self.directory, captured, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
            self.assertEqual(copilot_calls, [])

        # Mismatched baseline_sha in result.json fails closed in _verify_guided.
        (self.directory / 'worker' / 'result.json').write_text(json.dumps({
            'schema': 'ai-sdlc-lite-result/1', 'task_id': 'bad', 'baseline_sha': '0' * 40,
            'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
            'verification': [], 'required_verification': ['fixture-check'], 'execution_state': 'complete',
            'claimed_status': 'PASS',
        }), encoding='utf-8')
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_RESULT_SCOPE_MISMATCH'):
            run._verify_guided(self.repo, self.directory, captured, {'verification': ['fixture-check']})

        # Missing usage artifact stays explicitly UNKNOWN and never reports observed telemetry.
        usage, status, denials = run._parse_copilot_observations(
            self.directory / 'worker' / 'copilot.jsonl', str(self.directory / 'worker' / 'absent-usage.json'), None)
        self.assertEqual((usage, status, denials), ('UNKNOWN', 'MISSING (metrics UNKNOWN)', 0))

    def test_guided_copilot_verify_runner_execution_revalidation_and_tamper_controls(self):
        self.git('restore', '--', 'a.txt')
        self.git('branch', '-m', 'master')
        self._add_context_to_repo()
        base = self.git('rev-parse', 'HEAD').strip()

        # 1. Unsafe verification commands fail closed before Gate 1 capture.
        which = shutil.which
        bad_target = Path(self.tmp.name) / 'guided-bad-cmd'
        for bad_cmd in ('python3 -c "print(1)" && echo x', 'git diff --check; id', 'git diff | cat',
                        'git diff > out.log', 'echo `id`', 'echo $(id)', 'bash -c "true"', 'sh -c "true"'):
            with self.subTest(bad_cmd=bad_cmd):
                with patch.object(run.shutil, 'which', side_effect=lambda t, **kw: '/fake/copilot' if t == 'copilot' else which(t, **kw)):
                    code, res, _ = self.here(
                        'resume', '--guided', '--provider', 'copilot', '--start-sha', base,
                        '--checkout', str(bad_target), '--branch', 'feature/bad-cmd', '--base', 'master',
                        '--mission-text', 'Bad cmd', '--allow', 'a.txt', '--check', 'ci-gate',
                        '--no-security-checks', '--verify-command', bad_cmd, '--wait', '1',
                        answer='YES\n', tty=True)
                self.assertEqual((code, res['reasons']), (2, ['GUIDED_VERIFY_COMMAND_UNSAFE']), (bad_cmd, res))

        # 2. Guided Copilot worker executes generated 0500 -I verify-runner with zero args and ignores hostile env.
        target = Path(self.tmp.name) / 'guided-verify-ok'
        self.host.repo = target
        self.host.base_tip = base
        self.host.security = {}
        seen_argv = []
        runner_outputs = []
        real_popen = subprocess.Popen
        check_cmd = '%s -B -c "import os; print(\'VERIFIED_PY_OK\', os.environ.get(\'EVIL_VAR\'), os.environ.get(\'PYTHONPATH\'))"' % sys.executable
        evil_dir = Path(self.tmp.name) / 'evil-env'
        evil_dir.mkdir(mode=0o700)
        (evil_dir / 'sitecustomize.py').write_text('print("EVIL_PYTHONPATH_CANARY")\n', encoding='utf-8')
        (evil_dir / 'git').write_text('#!/bin/sh\necho EVIL_PATH_GIT_CANARY\n', encoding='utf-8')
        (evil_dir / 'git').chmod(0o755)
        (evil_dir / 'python3').write_text('#!/bin/sh\necho EVIL_PATH_PY_CANARY\n', encoding='utf-8')
        (evil_dir / 'python3').chmod(0o755)

        class RunnerInvokingCopilot:
            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                seen_argv.extend(argv)
                mdir = Path(env['KUWAKEN_MISSION_DIR'])
                worker_dir = Path(env['KUWAKEN_EVIDENCE_DIR'])
                runner = mdir / 'verify-runner'
                (Path(cwd) / 'a.txt').write_text('verified edit\n', encoding='utf-8')
                # Runner rejects extra arguments without executing commands.
                arg_rej = subprocess.run([str(runner), 'extra-arg'], cwd=cwd, capture_output=True, text=True)
                runner_outputs.append(('arg_rej', arg_rej.returncode, arg_rej.stdout, arg_rej.stderr))
                # Hostile PATH, PYTHONPATH, GIT_EXTERNAL_DIFF, EVIL_VAR cannot broaden or hijack execution.
                hostile_env = dict(os.environ)
                hostile_env['PATH'] = str(evil_dir) + os.pathsep + hostile_env.get('PATH', '')
                hostile_env['PYTHONPATH'] = str(evil_dir)
                hostile_env['PYTHONSTARTUP'] = str(evil_dir / 'sitecustomize.py')
                hostile_env['GIT_EXTERNAL_DIFF'] = str(evil_dir / 'git')
                hostile_env['EVIL_VAR'] = 'SHOULD_NOT_LEAK'
                ok = subprocess.run([str(runner)], cwd=cwd, env=hostile_env, capture_output=True, text=True)
                runner_outputs.append(('ok', ok.returncode, ok.stdout, ok.stderr))
                (worker_dir / 'verification.log').write_text(ok.stdout, encoding='utf-8')
                (worker_dir / 'result.json').write_text(json.dumps({
                    'schema': 'ai-sdlc-lite-result/1', 'task_id': 'guided-verify-ok', 'baseline_sha': base,
                    'baseline_dirty_paths': [], 'allowed_paths': ['a.txt'], 'modified_paths': ['a.txt'],
                    'verification': [
                        {'command': check_cmd, 'exit_code': ok.returncode, 'evidence': 'verification.log'},
                        {'command': 'git diff --check', 'exit_code': ok.returncode, 'evidence': 'verification.log'},
                    ],
                    'required_verification': [check_cmd, 'git diff --check'],
                    'execution_state': 'complete', 'claimed_status': 'PASS',
                }), encoding='utf-8')
                (worker_dir / 'copilot-usage.json').write_text(json.dumps({'totalUserRequests': 1}), encoding='utf-8')
                stdout.write(b'\n')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def dispatch_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return RunnerInvokingCopilot(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                             kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.shutil, 'which', side_effect=lambda t, **kw: '/fake/copilot' if t == 'copilot' else which(t, **kw)), \
                patch.object(run.subprocess, 'Popen', side_effect=dispatch_popen):
            code, result, _ = self.here(
                'resume', '--guided', '--provider', 'copilot', '--start-sha', base, '--checkout', str(target),
                '--branch', 'feature/test', '--base', 'master', '--mission-text', 'Verify via runner',
                '--allow', 'a.txt', '--check', 'ci-gate', '--no-security-checks',
                '--verify-command', check_cmd, '--verify-command', 'git diff --check', '--wait', '1',
                answer='YES\nNO\n', tty=True)
        # Gate 2 refused with NO -> BLOCKED (APPROVAL_REQUIRED) after verified draft PR creation.
        self.assertEqual((code, result['reasons']), (2, ['APPROVAL_REQUIRED']), result)
        mdir = run.default_directory(target, 'feature/test')
        runner = mdir / 'verify-runner'
        first_line = runner.read_text(encoding='utf-8').splitlines()[0]
        self.assertTrue(first_line.startswith('#!') and first_line.endswith(' -I'), first_line)
        self.assertIn('shell(%s)' % runner, seen_argv)
        self.assertNotIn('shell(%s:*)' % runner, seen_argv)
        self.assertFalse(any(a.startswith('shell(python') for a in seen_argv))
        self.assertEqual(runner_outputs[0][1], 2)
        self.assertNotIn('VERIFIED_PY_OK', runner_outputs[0][2])
        self.assertIn('unauthorized arguments rejected', runner_outputs[0][3])
        self.assertEqual(runner_outputs[1][1], 0, runner_outputs[1])
        self.assertIn('VERIFIED_PY_OK None None', runner_outputs[1][2])
        self.assertNotIn('EVIL_PYTHONPATH_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('EVIL_PATH_GIT_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('EVIL_PATH_PY_CANARY', runner_outputs[1][2] + runner_outputs[1][3])
        self.assertNotIn('SHOULD_NOT_LEAK', runner_outputs[1][2])
        ev = d.load(mdir / 'evidence' / 'guided-worker.json')
        self.assertEqual(ev['verify_runner_integrity'], 'INTACT')
        self.assertEqual(ev['verify_runner_sha256'], fx_sha(runner))

        # Copied/relocated runner refuses execution.
        copied = Path(self.tmp.name) / 'copied-runner'
        copied.write_bytes(runner.read_bytes())
        copied.chmod(0o500)
        moved = subprocess.run([str(copied)], cwd=target, capture_output=True, text=True)
        self.assertEqual(moved.returncode, 2)
        self.assertIn('runner path mismatch', moved.stderr)

        # 3. Direct revalidation, executable resolution, symlink retargeting, and binary replacement controls.
        rev_repo = Path(self.tmp.name) / 'rev-repo'
        rev_dir = Path(self.tmp.name) / 'rev-mission'
        rev_dir.mkdir(mode=0o700)
        run._clone_checkout(self.repo, rev_repo, base, 'feature/rev',
                            self.request['repository'], run._source_metadata(self.repo)[1], 'PREPARE_BASELINE_MISMATCH')
        trusted_path = run._trusted_launch_path(rev_repo, rev_dir)
        git_spec = run._resolve_trusted_executable('git', rev_repo, rev_dir, trusted_path)
        pinned_env = run._sanitized_verify_env(trusted_path)

        # Unresolvable, relative, repo-contained, and world-writable executables fail closed.
        repo_bin = rev_repo / 'local-tool'
        repo_bin.write_text('#!/bin/sh\necho bad\n', encoding='utf-8')
        repo_bin.chmod(0o755)
        for bad_prog in ('nonexistent-verify-binary-xyz', './local-tool', str(repo_bin)):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(bad_prog, rev_repo, rev_dir, trusted_path)
        repo_bin.unlink()

        ww_dir = Path(self.tmp.name) / 'ww-bin'
        ww_dir.mkdir(mode=0o777)
        ww_dir.chmod(0o777)
        ww_tool = ww_dir / 'tool'
        ww_tool.write_text('#!/bin/sh\necho bad\n', encoding='utf-8')
        ww_tool.chmod(0o755)
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
            run._resolve_trusted_executable(str(ww_tool), rev_repo, rev_dir, trusted_path)

        # Group-writable paths require verified user-private-group membership (ownership alone is insufficient).
        import grp as _grp
        import pwd as _pwd
        from types import SimpleNamespace
        upg_dir = Path(self.tmp.name) / 'upg-bin'
        upg_dir.mkdir(mode=0o775)
        upg_dir.chmod(0o775)
        upg_tool = upg_dir / 'tool'
        upg_tool.write_text('#!%s -I\nprint("UPG_OK")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        upg_tool.chmod(0o775)
        upg_st = upg_tool.stat()
        euid = os.geteuid()
        me_pw = SimpleNamespace(pw_name='me', pw_uid=euid, pw_gid=upg_st.st_gid)
        root_pw = SimpleNamespace(pw_name='root', pw_uid=0, pw_gid=0)
        other_pw = SimpleNamespace(pw_name='other', pw_uid=euid + 1, pw_gid=upg_st.st_gid)
        # Positive: verified single-user primary group (no other non-root members) is accepted.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=['me'])):
            spec_ok = run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
            self.assertEqual(spec_ok['canonical'], str(upg_tool.resolve()))
        # Negative: another user in gr_mem fails closed despite current-user ownership.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=['me', 'other'])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: another user sharing primary pw_gid fails closed.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, me_pw, other_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=[])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: non-primary group (st_gid != pw_gid) fails closed.
        wrong_gid_pw = SimpleNamespace(pw_name='me', pw_uid=euid, pw_gid=upg_st.st_gid + 1)
        with patch.object(_pwd, 'getpwuid', return_value=wrong_gid_pw), \
                patch.object(_pwd, 'getpwall', return_value=[root_pw, wrong_gid_pw]), \
                patch.object(_grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=[])):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: unresolvable group fails closed.
        with patch.object(_pwd, 'getpwuid', return_value=me_pw), \
                patch.object(_grp, 'getgrgid', side_effect=KeyError(upg_st.st_gid)):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
                run._resolve_trusted_executable(str(upg_tool), rev_repo, rev_dir, trusted_path)
        # Negative: foreign-owned group-writable stat fails closed.
        foreign_st = SimpleNamespace(st_mode=0o100775, st_uid=euid + 1, st_gid=upg_st.st_gid)
        self.assertFalse(run._is_trusted_executable_mode(foreign_st))

        # Legitimate executable symlink resolves canonically and fails closed on retargeting or binary replacement.
        safe_bin = Path(self.tmp.name) / 'safe-bin'
        safe_bin.mkdir(mode=0o700)
        real_tool = safe_bin / 'real-tool'
        real_tool.write_text('#!%s -I\nprint("REAL_TOOL_OK")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        real_tool.chmod(0o700)
        link_tool = safe_bin / 'link-tool'
        os.symlink(real_tool, link_tool)
        link_spec = run._resolve_trusted_executable(str(link_tool), rev_repo, rev_dir, trusted_path)
        self.assertEqual(link_spec['exec_path'], str(link_tool))
        self.assertEqual(link_spec['canonical'], str(real_tool.resolve()))
        self.assertEqual(run._verify_executable_identity(link_spec, rev_repo, rev_dir), str(link_tool))
        # Binary modification fails closed with GUIDED_VERIFY_EXECUTABLE_TAMPERED.
        real_tool.write_text('#!%s -I\nprint("TAMPERED")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'):
            run._verify_executable_identity(link_spec, rev_repo, rev_dir)
        # Symlink retargeting fails closed with GUIDED_VERIFY_EXECUTABLE_TAMPERED.
        alt_tool = safe_bin / 'alt-tool'
        alt_tool.write_text('#!%s -I\nprint("ALT")\n' % os.path.realpath(sys.executable), encoding='utf-8')
        alt_tool.chmod(0o700)
        link_tool.unlink()
        os.symlink(alt_tool, link_tool)
        with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'):
            run._verify_executable_identity(link_spec, rev_repo, rev_dir)

        fail_cmd = '%s -B -c "import sys; print(\'FAIL_MSG\'); sys.exit(7)"' % sys.executable
        second_cmd = '%s -B -c "print(\'SHOULD_NOT_RUN\')"' % sys.executable
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            cap, _ = run.grant(rev_repo, rev_dir, 'Rev check', ['a.txt'], ['ci-gate'], base='master',
                               guided_checks={'security_checks': [], 'verification': [fail_cmd, second_cmd]})
        run._scope_command('baseline', rev_repo, rev_dir, out=rev_dir / 'baseline.json')
        (rev_dir / 'baseline.json').chmod(0o600)
        rev_runner, _, _ = run._create_verify_runner(rev_repo, rev_dir, cap, [fail_cmd, second_cmd])
        py_spec = run._resolve_trusted_executable(sys.executable, rev_repo, rev_dir, trusted_path)
        rev_resolved = [
            (fail_cmd, py_spec, ['-B', '-c', "import sys; print('FAIL_MSG'); sys.exit(7)"]),
            (second_cmd, py_spec, ['-B', '-c', "print('SHOULD_NOT_RUN')"]),
        ]

        # Actual nonzero exit code 7 preserved and stops before second_cmd.
        failed = subprocess.run([str(rev_runner)], cwd=rev_repo, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 7)
        self.assertIn('FAIL_MSG', failed.stdout)
        self.assertNotIn('SHOULD_NOT_RUN', failed.stdout)

        # Expired grant fails closed at invocation time without running commands.
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env, clock=lambda: cap['expires_at'] + 10)
        self.assertEqual(rc, 2)
        self.assertIn('GRANT_EXPIRED', err_buf.getvalue())

        # Writable runner rejected at invocation time.
        rev_runner.chmod(0o700)
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env)
        self.assertEqual(rc, 2)
        self.assertIn('GUIDED_VERIFY_RUNNER_UNSAFE', err_buf.getvalue())
        rev_runner.chmod(0o500)

        # Checkout HEAD drift rejected at invocation time.
        (rev_repo / 'a.txt').write_text('drift\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(rev_repo), 'add', 'a.txt'], check=True)
        subprocess.run(['git', '-C', str(rev_repo), '-c', 'user.name=T', '-c', 'user.email=t@e',
                        'commit', '-q', '-m', 'drift'], check=True)
        err_buf = fx.io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = run.run_verify_runner(
                str(rev_runner), str(rev_dir), str(rev_repo), cap['digest'], cap['base_sha'],
                cap['branch'], cap['repository'], [fail_cmd, second_cmd],
                git_spec, rev_resolved, pinned_env)
        self.assertEqual(rc, 2)
        self.assertIn('GRANT_BINDING_CHANGED', err_buf.getvalue())

        # 4. Post-worker replacement of verify-runner fails closed with GUIDED_VERIFY_RUNNER_TAMPERED.
        tamp_repo = Path(self.tmp.name) / 'tamp-repo'
        tamp_dir = Path(self.tmp.name) / 'tamp-mission'
        tamp_dir.mkdir(mode=0o700)
        run._clone_checkout(self.repo, tamp_repo, base, 'feature/tamp',
                            self.request['repository'], run._source_metadata(self.repo)[1], 'PREPARE_BASELINE_MISMATCH')
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            tamp_cap, _ = run.grant(tamp_repo, tamp_dir, 'Tamper check', ['a.txt'], ['ci-gate'], base='master',
                                    guided_checks={'security_checks': [], 'verification': ['git diff --check']})
        run._scope_command('baseline', tamp_repo, tamp_dir, out=tamp_dir / 'baseline.json')
        (tamp_dir / 'baseline.json').chmod(0o600)

        class TamperingCopilot:
            def __init__(self, argv, cwd, env, stdin, stdout, start_new_session):
                rpath = Path(env['KUWAKEN_MISSION_DIR']) / 'verify-runner'
                rpath.unlink()
                rpath.write_text('#!/usr/bin/env python3\nprint("REPLACED")\n', encoding='utf-8')
                rpath.chmod(0o500)
                (Path(env['KUWAKEN_EVIDENCE_DIR']) / 'copilot-usage.json').write_text(
                    json.dumps({'totalUserRequests': 1}), encoding='utf-8')
                stdout.write(b'\n')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def wait(self, timeout=None):
                return 0

        def tamper_popen(argv, *args, **kwargs):
            if argv and argv[0] == '/fake/copilot':
                return TamperingCopilot(argv, kwargs['cwd'], kwargs['env'], kwargs['stdin'], kwargs['stdout'],
                                        kwargs['start_new_session'])
            return real_popen(argv, *args, **kwargs)

        with patch.object(run.subprocess, 'Popen', side_effect=tamper_popen):
            with self.assertRaisesRegex(d.Rejected, 'GUIDED_VERIFY_RUNNER_TAMPERED'):
                run._run_guided_worker(tamp_repo, tamp_dir, tamp_cap, '/fake/copilot', ['git diff --check'],
                                       provider='copilot')
        tamp_ev = d.load(tamp_dir / 'evidence' / 'guided-worker.json')
        self.assertEqual(tamp_ev['verify_runner_integrity'], 'TAMPERED')


class Wire:
    """A controlled `subprocess` for the real adapter: every argv it launches is translated to the hosted state."""

    SubprocessError = subprocess.SubprocessError
    CompletedProcess = subprocess.CompletedProcess

    def __init__(self, host):
        self.host, self.launched, self.on_hook = host, [], None

    def run(self, argv, **kwargs):
        tool, args = argv[0], list(argv[1:])
        done = lambda out=b'', code=0: subprocess.CompletedProcess(argv, code, out, b'')
        if tool == '/wire/git':
            if args[:2] == ['config', '--get']:
                return done(code=1)
            if '--get-url' in args:
                return done(((self.host.transport_url or args[-1]) + '\n').encode())
            if 'ls-remote' in args:
                value = self.host.transport.get(args[-1], self.host._truth(args[-1]))
                return done(b'' if value is None else f'{value}\t{args[-1]}\n'.encode())
            assert 'push' in args and args[-1].startswith(':'), args
            self.launched.append('delete')
            self.host._effect('delete', lambda: setattr(self.host, 'remote_head', None))
            return done()
        if tool == '/wire/gh':
            if args[:2] == ['api', '-i']:
                try:
                    return done(self.host.listing(args[2]))
                except native.d.Rejected:
                    return done(code=1)
            if args[:2] in (['pr', 'ready'], ['pr', 'merge']):
                self.launched.append(args[1])
                self.host.run(self.host.gh, args)
                return done()
            if args[:2] == ['pr', 'checks']:
                return done(json.dumps(self.host.ci_rows).encode())
            return done(json.dumps(self.host.gh_json(*args)).encode())
        if self.on_hook:  # the local dry run of the push guard
            self.on_hook()
        return done()


class SharedClosureInvariantTests(unittest.TestCase):
    git = fx.NativeCLITests.git
    setUp = LifecycleTests.setUp
    invoke = LifecycleTests.invoke
    here = LifecycleTests.here
    grant = LifecycleTests.grant
    delivered = LifecycleTests.delivered
    accept = LifecycleTests.accept
    fresh = LifecycleTests.fresh

    # ---- helpers ----

    def accepted(self, *more):
        """Gate 2 recorded for a delivered draft, with closure not yet run."""
        self.delivered()
        with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
            self.accept(*more)
        self.assertTrue((self.directory / 'acceptance.json').exists())

    def events(self):
        return [json.loads(line) for line in (self.directory / 'closure.jsonl').read_text().splitlines()]

    def begun(self):
        return [e['step'] for e in self.events() if e['event'] == 'begin']

    @contextlib.contextmanager
    def wired(self):
        """The real NativeRemote for the plan in hand, over a controlled subprocess."""
        wire = Wire(self.host)
        tools = SimpleNamespace(which=lambda name: '/wire/' + name)
        real = native.NativeRemote.__init__

        def init(remote, repo, request, *args):
            self.host.request = request
            real(remote, repo, request, *args)

        with patch.object(native, 'subprocess', wire), patch.object(native, 'shutil', tools), \
                patch.object(native.NativeRemote, '__init__', init):
            yield wire

    def wire_resume(self):
        stdout, stderr = fx.io.StringIO(), fx.io.StringIO()
        with fx.redirect_stdout(stdout), fx.redirect_stderr(stderr):
            from ai_sdlc import cli
            cli.main(['mission', 'resume', '--repo', str(self.repo), '--mission', str(self.directory)])
        return json.loads(stdout.getvalue().splitlines()[-1])

    @contextlib.contextmanager
    def expiring(self, step, point, wire, offset=0):
        """Authority reaches its expiry (plus offset seconds) at one point on the way to launching `step`."""
        reached, active = [], []
        real_init, real_append = run.Closure.__init__, run.ClosureJournal.append

        def init(closure, *args, **kwargs):
            real_init(closure, *args, **kwargs)
            active.append(closure)
            closure.clock = lambda: closure.accepted['expires_at'] + offset if reached else time.time()

        def hit():
            reached.append(1)

        patches = [patch.object(run.Closure, '__init__', init)]
        if point == 'guard':
            name, nth = {'ready': ('_acceptable', 1), 'merge': ('_acceptable', 2), 'retire': ('_retirable', 1)}[step]
            real, seen = getattr(run, name), []

            def guard(*args, **kwargs):
                real(*args, **kwargs)
                seen.append(1)
                if len(seen) == nth:
                    hit()

            patches.append(patch.object(run, name, guard))
        elif point == 'begin':
            def append(journal, event, **fields):
                entry = real_append(journal, event, **fields)
                if event == 'begin' and fields.get('step') == step:
                    hit()
                return entry

            patches.append(patch.object(run.ClosureJournal, 'append', append))
        elif step == 'retire':  # preparation: the last local process before the push
            wire.on_hook = hit
        else:
            method = {'ready': 'mark_ready', 'merge': 'merge'}[step]
            real_method = getattr(native.NativeRemote, method)

            def prepare(remote, *args, **kwargs):
                hit()
                return real_method(remote, *args, **kwargs)

            patches.append(patch.object(native.NativeRemote, method, prepare))
        for item in patches:
            item.start()
        try:
            yield
        finally:
            for item in reversed(patches):
                item.stop()

    # ---- 1. dispatch authorization at the launch of the real command ----

    def test_no_closure_command_is_launched_once_authority_reaches_expiry(self):
        for step, before in (('ready', []), ('merge', ['ready']), ('retire', ['ready', 'merge'])):
            for point in ('guard', 'begin', 'prepare'):
                with self.subTest(step=step, point=point):
                    self.fresh()
                    self.accepted('--retire-branch')
                    self.git('switch', '--detach')
                    with self.wired() as wire, self.expiring(step, point, wire):  # offset 0: equality refuses
                        result = self.wire_resume()
                    if step == 'retire':
                        self.assertEqual((result['phase'], result.get('retirement')),
                                         ('CLOSED', 'RETAINED:GRANT_EXPIRED'), result)
                    else:
                        self.assertEqual(result['reasons'], ['GRANT_EXPIRED'], result)
                    self.assertEqual(wire.launched, before)
                    self.assertEqual(self.begun().count(step), 0 if point == 'guard' else 1)
                    if point != 'guard':  # the recorded attempt is never launched later either
                        with self.wired() as wire:
                            result = self.wire_resume()
                        self.assertEqual(wire.launched, [])
                        self.assertIn('CLOSURE_OUTCOME_UNRESOLVED',
                                      result.get('retirement', '') + ''.join(result['reasons']), result)

    def test_commands_launch_while_authority_is_one_second_from_expiry(self):
        for step in ('ready', 'merge', 'retire'):
            with self.subTest(step=step):
                self.fresh()
                self.accepted('--retire-branch')
                self.git('switch', '--detach')
                with self.wired() as wire, self.expiring(step, 'begin', wire, offset=-1):
                    result = self.wire_resume()
                self.assertEqual((result.get('retirement'), wire.launched),
                                 ('RETIRED', ['ready', 'merge', 'delete']), result)

    # ---- 2. no redispatch ----

    def test_a_regressed_completed_step_blocks_redispatch(self):
        self.accepted()
        self.host.trunk = {}
        self.here('resume')
        before = list(self.host.mutations)
        self.host.draft, self.host.merged = True, None
        self.assertEqual(self.here('resume')[1]['reasons'], ['CLOSURE_STATE_REGRESSED'])
        self.assertEqual(self.host.mutations, before)

    # ---- 3. named-host evidence ----

    def test_transport_cannot_supply_the_accepted_base(self):
        for hosted, reason in (('f' * 40, 'REMOTE_REF_DISAGREEMENT'), ('UNKNOWN', 'REMOTE_REF_UNKNOWN'),
                               (None, 'REMOTE_REF_DISAGREEMENT')):
            with self.subTest(hosted=hosted):
                self.fresh()
                self.accepted()
                self.host.hosted['refs/heads/master'] = hosted
                before = list(self.host.mutations)
                self.assertEqual(self.here('resume')[1]['reasons'], [reason])
                self.assertEqual(self.host.mutations, before)
        self.fresh()
        self.accepted()
        self.host.base_tip = 'f' * 40  # both agree that it moved
        self.assertEqual(self.here('resume')[1]['reasons'], ['REMOTE_BASE_MOVED'])

    def test_capture_refuses_a_base_that_only_transport_reports(self):
        self.delivered()
        self.host.hosted['refs/heads/master'] = 'f' * 40
        self.assertEqual(self.accept()[1]['reasons'], ['REMOTE_REF_DISAGREEMENT'])
        self.assertFalse((self.directory / 'acceptance.json').exists())

    def test_merge_containment_is_judged_by_the_hosted_base(self):
        self.accepted()
        self.host.trunk = {}
        self.here('resume')
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.host.hosted['refs/heads/master'] = 'f' * 40  # transport still reports the merge
        self.assertEqual(self.here('resume')[1]['reasons'], ['REMOTE_REF_DISAGREEMENT'])  # one channel is not enough
        self.assertFalse((self.directory / 'closure-receipt.json').exists())
        self.host.transport['refs/heads/master'] = 'f' * 40  # both channels now agree the base moved on
        self.assertEqual(self.here('resume')[1]['reasons'], ['TRUNK_MERGE_NOT_ON_BASE'])
        self.assertFalse((self.directory / 'closure-receipt.json').exists())
        self.host.hosted.clear()
        self.host.transport.clear()
        self.host.transport_url = 'https://github.com/other/r.git'  # a redirected transport cannot supply the base
        self.assertEqual(self.here('resume')[1]['reasons'], ['REMOTE_REF_AMBIGUOUS'])
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

    def retained(self):
        self.accepted('--retire-branch')
        _, result, _ = self.here('resume')
        self.assertEqual(result['retirement'], 'RETAINED:RETIRE_BRANCH_CHECKED_OUT', result)
        self.git('switch', '--detach')
        return self.host.remote_head

    def retirement(self):
        return self.here('resume', '--mission', str(self.directory))[1].get('retirement')

    def test_retirement_needs_hosted_facts_and_unknown_never_certifies(self):
        head = 'refs/heads/feature/test'
        for hosted, transport, expected in (
                ('UNKNOWN', 'truth', 'RETAINED:REMOTE_REF_UNKNOWN'),
                ('UNKNOWN', None, 'RETAINED:REMOTE_REF_UNKNOWN'),
                ('truth', None, 'RETAINED:REMOTE_REF_DISAGREEMENT'),  # redirected absence
                (None, 'truth', 'RETAINED:REMOTE_REF_DISAGREEMENT'),
                ('f' * 40, 'f' * 40, 'RETAINED:RETIRE_TIP_MOVED')):
            with self.subTest(hosted=hosted, transport=transport):
                self.fresh()
                self.retained()
                for table, value in ((self.host.hosted, hosted), (self.host.transport, transport)):
                    if value != 'truth':
                        table[head] = value
                self.assertEqual(self.retirement(), expected)
                self.assertNotIn('delete', self.host.mutations)
                self.assertNotIn('retire', [e['step'] for e in self.events() if e['event'] == 'done'])
        self.fresh()
        self.retained()
        self.host.remote_head = None  # absent according to both
        self.assertEqual((self.retirement(), self.host.mutations.count('delete')), ('RETIRED', 0))

    def test_every_hosted_listing_read_states_its_page_size(self):
        self.retained()
        self.assertEqual(self.retirement(), 'RETIRED')
        self.assertGreater(len(self.host.queries), 2)
        self.assertEqual(set(self.host.queries), {'per_page=100'})

    def test_absence_is_certified_only_by_the_full_decision_table(self):
        """Every row of the observation decision table, through the real retirement step."""
        head, base = 'refs/heads/feature/test', 'refs/heads/master'
        cases = {  # name: (hosted overrides, transport overrides, identity, expected retirement, deletes)
            'present_and_agreed': ({}, {}, None, 'RETIRED', 1),
            'absent_corroborated': ({head: None}, {head: None}, None, 'RETIRED', 0),
            'hosted_unknown': ({head: 'UNKNOWN'}, {}, None, 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'hosted_unknown_transport_absent': ({head: 'UNKNOWN'}, {head: None}, None, 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'present_hosted_absent_transport': ({}, {head: None}, None, 'RETAINED:REMOTE_REF_DISAGREEMENT', 0),
            'absent_hosted_present_transport': ({head: None}, {}, None, 'RETAINED:REMOTE_REF_DISAGREEMENT', 0),
            'present_different_tips': ({head: 'f' * 40}, {head: 'e' * 40}, None, 'RETAINED:REMOTE_REF_DISAGREEMENT', 0),
            'absent_anchor_unreadable': ({head: None}, {head: None}, None, 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'absent_anchor_disagrees': ({head: None}, {head: None}, None, 'RETAINED:REMOTE_REF_DISAGREEMENT', 0),
            'absent_anchor_missing': ({head: None}, {head: None}, None, 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'absent_identity_differs': ({head: None}, {head: None}, 'x/y', 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'absent_identity_empty': ({head: None}, {head: None}, '', 'RETAINED:REMOTE_REF_UNKNOWN', 0),
            'absent_transport_rewritten': ({head: None}, {head: None}, None, 'RETAINED:REMOTE_REF_AMBIGUOUS', 0),
            'present_transport_rewritten': ({}, {}, None, 'RETAINED:REMOTE_REF_AMBIGUOUS', 0)}
        for name, (hosted, transport, identity, expected, deletes) in cases.items():
            with self.subTest(case=name):
                self.fresh()
                self.retained()
                self.host.hosted.update(hosted)
                self.host.transport.update(transport)
                self.host.reported_name = identity
                self.host.transport_url = 'https://github.com/other/r.git' if 'rewritten' in name else None
                anchor = {'absent_anchor_unreadable': {base: 'UNKNOWN'}, 'absent_anchor_disagrees': {base: 'f' * 40},
                          'absent_anchor_missing': {base: None}}.get(name)
                if anchor:  # the base is read for the anchor only after the repository's own name
                    self.host.on_repository_read = lambda: (self.host.hosted.update(anchor),
                                                            self.host.transport.update(
                                                                {base: None} if name == 'absent_anchor_missing' else {}))
                if 'rewritten' in name:  # the base containment read fails first: the closure itself refuses
                    self.assertEqual(self.here('resume', '--mission', str(self.directory))[1]['reasons'],
                                     ['REMOTE_REF_AMBIGUOUS'])
                    self.assertEqual(self.host.mutations.count('delete'), 0)
                    self.assertNotIn('retire', [e['step'] for e in self.events() if e['event'] == 'done'])
                    continue
                self.assertEqual(self.retirement(), expected)
                self.assertEqual(self.host.mutations.count('delete'), deletes)
                done = [e['step'] for e in self.events() if e['event'] == 'done']
                self.assertEqual('retire' in done, expected == 'RETIRED')
        self.fresh()
        self.retained()
        self.host.hosted[head] = None
        self.host.transport[head] = None
        real = self.host.git_transport

        armed = []

        def failing(*args, **kwargs):
            if armed and args[0] == 'ls-remote' and args[-1] == base:
                raise native.d.Rejected('NATIVE_COMMAND_FAILED')
            return real(*args, **kwargs)

        self.host.on_repository_read = lambda: armed.append(1)
        with patch.object(self.host, 'git_transport', failing):  # the anchor read by transport fails
            self.assertTrue(self.retirement().startswith('RETAINED:'))
        self.assertEqual(self.host.mutations.count('delete'), 0)

    def test_an_unreadable_readback_after_deletion_certifies_nothing_until_observed(self):
        self.retained()
        real = self.host._effect

        def effect(name, apply):
            real(name, apply)
            if name == 'delete':
                self.host.hosted['refs/heads/feature/test'] = 'UNKNOWN'

        with patch.object(self.host, '_effect', side_effect=effect):
            self.assertEqual(self.retirement(), 'RETAINED:REMOTE_REF_UNKNOWN')
        self.host.hosted.clear()
        self.assertEqual((self.retirement(), self.host.mutations.count('delete')), ('RETIRED', 1))

    def test_a_partly_malformed_listing_never_certifies_retirement(self):
        self.retained()
        self.host.remote_head = None  # transport reports the branch gone
        rows = json.dumps([{'ref': 'refs/heads/feature/test-2', 'object': {}}]).encode()
        real = self.host.listing

        def listing(path):
            if path.partition('?')[0].endswith('/feature/test'):
                return b'HTTP/2.0 200 OK\n\r\n\r\n' + rows
            return real(path)

        with patch.object(self.host, 'listing', listing):
            self.assertEqual(self.retirement(), 'RETAINED:REMOTE_REF_UNKNOWN')
        self.assertNotIn('retire', [e['step'] for e in self.events() if e['event'] == 'done'])

    # ---- 4. serialized, durable publication ----

    def test_a_pair_that_names_different_candidates_is_refused_and_preserved(self):
        self.accepted()
        journal = self.directory / 'closure.jsonl'
        grant = json.loads((self.directory / 'acceptance.json').read_bytes())['digest']
        journal.unlink()
        with run.ClosureJournal(journal, self.request['repository'], self.repo) as local:
            local.append('accept', grant_sha256=grant, candidate='f' * 40)
        data, before = journal.read_bytes(), list(self.host.mutations)
        self.assertEqual(self.here('resume')[1]['reasons'], ['GRANT_ALTERED'])
        self.assertEqual((journal.read_bytes(), self.host.mutations), (data, before))

    @contextlib.contextmanager
    def locked(self):
        fd = os.open(str(self.directory), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def test_capture_and_closure_admission_share_the_mission_lock(self):
        self.delivered()
        with self.locked():
            self.assertEqual(self.accept()[1]['reasons'], ['ACCEPTANCE_LOCKED'])
        self.assertEqual([p.name for p in self.directory.glob('*closure*')], [])
        with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
            self.accept()
        before = list(self.host.mutations)
        with self.locked():
            self.assertEqual(self.here('resume')[1]['reasons'], ['ACCEPTANCE_LOCKED'])
        self.assertEqual(self.host.mutations, before)
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')

    def test_a_second_capture_cannot_disturb_a_recorded_one(self):
        self.delivered()
        real = run.sys.stdin
        first = []

        def answer(*_):
            if not first:
                first.append(1)
                with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
                    self.accept()
                first.append((self.directory / 'closure.jsonl').read_bytes())
            return 'YES\n'

        stdin = fx.io.StringIO()
        stdout, stderr = fx.io.StringIO(), fx.io.StringIO()
        with patch('ai_sdlc.delivery_native.NativeRemote', return_value=self.host), patch('sys.stdin', stdin), \
                patch.object(stdin, 'isatty', return_value=True), patch.object(stdin, 'readline', answer), \
                fx.redirect_stdout(stdout), fx.redirect_stderr(stderr):
            from ai_sdlc import cli
            cli.main(['mission', 'accept', '--repo', str(self.repo)])
        self.assertEqual(json.loads(stdout.getvalue().splitlines()[-1])['reasons'], ['GRANT_EXISTS'])
        self.assertEqual((self.directory / 'closure.jsonl').read_bytes(), first[1])
        self.assertEqual(list(self.directory.glob('closure.interrupted-*')), [])
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')

    @contextlib.contextmanager
    def fault(self, nth, mode):
        """Fail the nth write, sync, rename or exclusive creation between the owner's YES and the first closure."""
        seen, armed = [], []
        real = {name: getattr(os, name) for name in ('write', 'fsync', 'replace', 'open')}

        def wrap(name):
            def call(*args, **kwargs):
                counted = armed and (name != 'open' or args[1] & os.O_CREAT) and (name != 'write' or args[0] > 2)
                if not counted:
                    return real[name](*args, **kwargs)
                seen.append(name)
                if len(seen) != nth:
                    return real[name](*args, **kwargs)
                armed.clear()
                if mode == 'partial' and name == 'write':
                    real[name](args[0], bytes(args[1])[:len(args[1]) // 2])
                elif mode == 'after':
                    real[name](*args, **kwargs)
                raise KeyboardInterrupt

            return call

        real_fdopen = os.fdopen

        class Buffered:
            """A buffered stream whose own write and flush are boundaries too."""

            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                self.stream.__enter__()
                return self

            def __exit__(self, *exc):
                return self.stream.__exit__(*exc)

            def fileno(self):
                return self.stream.fileno()

            def write(self, data):
                return self.step('stream.write', data)

            def flush(self):
                return self.step('stream.flush')

            def step(self, name, data=None):
                act = getattr(self.stream, name.split('.')[1])
                args = () if data is None else (data,)
                if not armed:
                    return act(*args)
                seen.append(name)
                if len(seen) != nth:
                    return act(*args)
                armed.clear()
                if mode == 'partial' and name == 'stream.write':
                    self.stream.write(bytes(data)[:len(data) // 2])
                    self.stream.flush()
                elif mode == 'after':
                    act(*args)
                    if name == 'stream.write':
                        self.stream.flush()  # the bytes reached the file before the failure
                raise KeyboardInterrupt

        def buffered(fd, *args, **kwargs):
            stream = real_fdopen(fd, *args, **kwargs)
            return Buffered(stream) if 'w' in (args[0] if args else kwargs.get('mode', '')) else stream

        real_run = run.Closure.run

        def closing(closure):
            armed.clear()
            return real_run(closure)

        class Stdin(fx.io.StringIO):
            def isatty(self):
                return True

            def readline(self, *args):
                armed.append(1)
                return super().readline(*args)

        patches = [patch.object(os, name, wrap(name)) for name in real] + [
            patch.object(os, 'fdopen', buffered), patch.object(run.Closure, 'run', closing)]
        for item in patches:
            item.start()
        try:
            yield seen, Stdin
        finally:
            for item in reversed(patches):
                item.stop()

    def capture_with(self, stdin_type):
        stdin, stdout, stderr = stdin_type('YES\n'), fx.io.StringIO(), fx.io.StringIO()
        with patch('ai_sdlc.delivery_native.NativeRemote', return_value=self.host), patch('sys.stdin', stdin), \
                fx.redirect_stdout(stdout), fx.redirect_stderr(stderr):
            from ai_sdlc import cli
            cli.main(['mission', 'accept', '--repo', str(self.repo)])
        return json.loads(stdout.getvalue().splitlines()[-1])

    def test_a_fault_at_any_publication_step_leaves_a_recoverable_state(self):
        operations = set()
        for mode, orphaned in itertools.product(('before', 'after', 'partial'), (False, True)):
            nth = 0
            while True:
                nth += 1
                self.fresh()
                self.delivered()
                orphan = self.journal_alone() if orphaned else None
                before = list(self.host.mutations)
                with self.fault(nth, mode) as (seen, stdin_type):
                    result = self.capture_with(stdin_type)
                if len(seen) < nth:
                    self.assertEqual(result['phase'], 'CLOSED', result)
                    break
                operation = seen[-1]
                operations.add(operation)
                if mode == 'partial' and operation not in ('write', 'stream.write'):
                    continue
                with self.subTest(mode=mode, orphaned=orphaned, nth=nth, operation=operation):
                    self.assertEqual((result['phase'], self.host.mutations), ('UNKNOWN', before), result)
                    marker = self.directory / 'acceptance.json'
                    if marker.exists():  # only ever whole: the record is renamed into place, never written there
                        self.assertEqual(json.loads(marker.read_bytes())['candidate_sha'], self.host.remote_head)
                    else:  # a failed publication authorizes nothing, whatever else was left behind
                        self.assertNotEqual(self.here('resume')[1]['phase'], 'CLOSED')
                        self.assertEqual(self.host.mutations, before)
                    if marker.exists():
                        _, result, _ = self.here('resume')
                    else:
                        _, result, _ = self.accept()
                    self.assertEqual(result.get('phase'), 'CLOSED', result)
                    self.assertEqual(self.host.mutations, before + ['ready', 'merge'])
                    if orphaned:  # an earlier journal is moved aside whole, never lost
                        kept = [p.read_bytes() for p in self.directory.glob('closure*.jsonl')]
                        self.assertIn(orphan, [data[:len(orphan)] for data in kept])
            self.assertGreater(nth, 8, 'the publication window was not exercised')
            self.assertIn('stream.flush', operations)
            self.assertIn('stream.write', operations)

    def journal_alone(self):
        """A capture that recorded its journal and no acceptance record."""
        with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
            self.accept()
        (self.directory / 'acceptance.json').unlink()
        return (self.directory / 'closure.jsonl').read_bytes()

    def test_archives_made_in_the_same_second_do_not_overwrite_each_other(self):
        self.delivered()
        real, fixed = run.accept, int(time.time())
        with patch.object(run, 'accept', lambda *a, **k: real(*a[:4], clock=lambda: fixed)):
            first = self.journal_alone()
            second = self.journal_alone()
            self.accept()
        kept = sorted(p.read_bytes() for p in self.directory.glob('closure.interrupted-*.jsonl'))
        self.assertEqual(kept, sorted([first, second]))

    def test_unpublished_and_legacy_capture_states(self):
        self.delivered()
        journal, marker = self.directory / 'closure.jsonl', self.directory / 'acceptance.json'
        alone = self.journal_alone()
        header = alone.split(b'\n')[0] + b'\n'
        grant = json.loads(alone.split(b'\n')[1])['grant_sha256']
        with run.ClosureJournal(journal, self.request['repository'], self.repo, create=False) as local:
            local.append('begin', grant_sha256=grant, step='ready')
        attempted = journal.read_bytes()
        before = list(self.host.mutations)
        for name, data, reason in (('torn', alone[:-9], 'JOURNAL_TORN_TAIL'), ('empty', b'', 'JOURNAL_INVALID'),
                                   ('garbled', alone.replace(b'"accept"', b'"acce_t"'), 'JOURNAL_INVALID'),
                                   ('attempted', attempted, 'GRANT_EXISTS')):
            with self.subTest(state=name):
                journal.write_bytes(data)
                self.assertEqual(self.accept()[1]['reasons'], [reason])
                self.assertEqual((journal.read_bytes(), marker.exists(), self.host.mutations), (data, False, before))
        for name, data in (('header only', header),):
            with self.subTest(state=name):
                journal.write_bytes(data)
                (self.directory / '.pending-acceptance.json').write_bytes(b'{"half"')
                (self.directory / '.pending-closure.jsonl').write_bytes(b'{"half"')
                with patch.object(run.Closure, 'run', return_value=dict(phase='CLOSED', reasons=[])):
                    self.accept()
                self.assertTrue(marker.exists())
                self.assertEqual([p.read_bytes() for p in self.directory.glob('closure.interrupted-*')], [header])
                self.assertEqual(list(self.directory.glob('.pending-*')), [])
        good, record = journal.read_bytes(), marker.read_bytes()
        for name, left, right in (('partial record', record[:-20], good), ('record only', record, None),
                                  ('mismatched', record, header)):
            with self.subTest(state=name):
                marker.write_bytes(left)
                journal.unlink(missing_ok=True)
                if right is not None:
                    journal.write_bytes(right)
                    journal.chmod(0o600)
                self.assertEqual(self.accept()[1]['reasons'], ['GRANT_EXISTS'])
                _, result, _ = self.here('resume')
                self.assertNotIn(result['phase'], ('CLOSED',), result)
                self.assertEqual((marker.read_bytes(), self.host.mutations), (left, before))
                self.assertEqual(journal.read_bytes() if right is not None else journal.exists(),
                                 right if right is not None else False)

    # ---- 5. journal integrity and durability ----

    @contextlib.contextmanager
    def failing(self, event, how):
        """Fail the journal write ('partial') or sync ('sync') of the first entry of this kind."""
        real_write, real_sync, hit = os.write, os.fsync, []

        def write(fd, data):
            if not hit and ('"event":"%s"' % event).encode() in bytes(data):
                hit.append(fd)
                if how == 'partial':
                    real_write(fd, bytes(data)[:len(data) // 2])
                    raise OSError(28, 'full')
            return real_write(fd, data)

        def sync(fd):
            if how == 'sync' and hit == [fd]:
                hit.append('synced')
                raise OSError(5, 'io')
            return real_sync(fd)

        with patch.object(os, 'write', write), patch.object(os, 'fsync', sync):
            yield

    def test_a_failed_append_is_the_last_write_on_that_journal(self):
        for event, how, done in (('begin', 'sync', []), ('begin', 'partial', []), ('done', 'partial', ['ready']),
                                 ('done', 'sync', ['ready'])):
            with self.subTest(event=event, how=how):
                self.fresh()
                self.accepted()
                before = list(self.host.mutations)
                with self.failing(event, how):
                    self.assertEqual(self.here('resume')[1]['phase'], 'UNKNOWN')
                self.assertEqual(self.host.mutations, before + done)
                data = (self.directory / 'closure.jsonl').read_bytes()
                last = data.rstrip(b'\n').split(b'\n')[-1]
                self.assertIn(b'"seq"' if how == 'sync' else b'', last)
                self.assertNotIn(b'"event":"stop"', data)
                if how == 'partial':
                    self.assertFalse(data.endswith(b'\n'))
                    self.assertEqual(self.here('resume')[1]['reasons'], ['JOURNAL_TORN_TAIL'])
                    self.assertEqual((self.directory / 'closure.jsonl').read_bytes(), data)

    def test_a_failed_append_during_retirement_writes_nothing_more(self):
        self.retained()
        with self.failing('begin', 'partial'):
            self.assertEqual(self.here('resume', '--mission', str(self.directory))[1]['phase'], 'UNKNOWN')
        data = (self.directory / 'closure.jsonl').read_bytes()
        self.assertFalse(data.endswith(b'\n'))
        self.assertNotIn('delete', self.host.mutations)

    @contextlib.contextmanager
    def synced(self, trail):
        real, effect = os.fsync, self.host._effect

        def sync(fd):
            info = os.fstat(fd)
            trail.append((info.st_dev, info.st_ino))
            return real(fd)

        def mutate(name, apply):
            trail.append(name)
            return effect(name, apply)

        with patch.object(os, 'fsync', sync), patch.object(self.host, '_effect', side_effect=mutate):
            yield

    @staticmethod
    def inode(path):
        info = os.stat(path)
        return info.st_dev, info.st_ino


    def test_names_are_durable_before_closure_launches_anything(self):
        self.accepted()  # a pair that this process did not sync, as one written by the baseline
        trail = []
        with self.synced(trail):
            self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        early = trail[:trail.index('ready')]
        wanted = [self.directory / 'acceptance.json', self.directory / 'closure.jsonl', self.directory,
                  *self.directory.parents]  # up to the root, whoever owns them
        self.assertEqual([str(p) for p in wanted if self.inode(p) not in early], [])

    def test_the_receipt_is_durable_before_the_branch_is_deleted(self):
        self.retained()
        trail = []
        with self.synced(trail):
            self.assertEqual(self.retirement(), 'RETIRED')
        early = trail[:trail.index('delete')]
        for path in (self.directory / 'closure-receipt.json', self.directory):
            self.assertIn(self.inode(path), early, path)
        at = early.index(self.inode(self.directory / 'closure-receipt.json'))
        self.assertIn(self.inode(self.directory), early[at:])

    def test_unconfirmed_durability_admits_nothing(self):
        self.accepted()
        before = list(self.host.mutations)
        top = self.directory.parents[len(self.directory.parents) - 2]  # just below the root: not this user's
        real_open, real_access, real_sync = os.open, os.access, os.fsync

        def sync_failing(target):
            def sync(fd):
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) == self.inode(target):
                    raise OSError(5, 'io')
                return real_sync(fd)
            return sync

        def unreadable(target):
            def denied(path, *args, **kwargs):
                if str(path) == str(target):
                    raise PermissionError(13, 'denied')
                return real_open(path, *args, **kwargs)
            return denied

        for target in (self.directory, self.directory.parent, top):
            with self.subTest(sync=str(target)), patch.object(os, 'fsync', sync_failing(target)):
                self.assertEqual(self.here('resume')[1]['reasons'], ['ACCEPTANCE_DURABILITY_UNKNOWN'])
        for target, writable in itertools.product((self.directory.parent, top), (True, False)):
            access = lambda p, mode, t=target: writable if str(p) == str(t) else real_access(p, mode)
            with self.subTest(unreadable=str(target), writable=writable), \
                    patch.object(os, 'open', unreadable(target)), patch.object(os, 'access', access):
                # present permissions say nothing about whether a name beneath was ever made durable
                self.assertEqual(self.here('resume')[1]['reasons'], ['ACCEPTANCE_DURABILITY_UNKNOWN'])
        self.assertEqual(self.host.mutations, before)
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')

    # ---- 6. compatibility ----

    def test_a_valid_record_stops_while_the_host_cannot_be_read_and_closes_later(self):
        self.accepted()
        record = (self.directory / 'acceptance.json').read_bytes()
        self.host.hosted['refs/heads/master'] = 'UNKNOWN'
        self.assertEqual(self.here('resume')[1]['reasons'], ['REMOTE_REF_UNKNOWN'])
        self.host.hosted.clear()
        self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual((self.directory / 'acceptance.json').read_bytes(), record)

    def test_a_merged_pull_request_closes_by_observation_after_expiry_and_a_moved_base(self):
        self.accepted()
        self.host.trunk = {}
        self.here('resume')
        self.host.trunk = {'ci-gate': ('completed', 'success')}
        self.host.base_tip = 'e' * 40  # later work on the base; the merge is still contained
        before = list(self.host.mutations)
        real = run.Closure.__init__

        def init(closure, *args, **kwargs):
            real(closure, *args, **kwargs)
            closure.clock = lambda: closure.accepted['expires_at'] + 3600

        with patch.object(run.Closure, '__init__', init):
            self.assertEqual(self.here('resume')[1]['phase'], 'CLOSED')
        self.assertEqual(self.host.mutations, before)


class ReconciliationTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.addCleanup(self._close_journals)
        self.directory = Path(self.tmp.name) / 'state' / 'mission'
        self.directory.mkdir(mode=0o700, parents=True)
        envelope = dict(
            contract=run.m.GRANT_CONTRACT, gate='gate1', tier='supervised',
            mission='reconciliation fixture', repository=self.request['repository'],
            base_sha=self.base, branch='feature/test', pr_base='master',
            allowed_paths=['a.txt'], operations=['stage', 'commit'], required_checks=self.request['required_ci'],
            expires_at=int(time.time()) + 3600, attempt_limit=1, minimum_assurance=run.m.ASSURANCE)
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True):
            run.m.capture(self.repo, envelope, self.directory, 'Test')
        self.plan, _ = d.plan(self.repo, self.request)
        (self.repo / 'a.txt').write_text('candidate')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'candidate')
        self.candidate = self.git('rev-parse', 'HEAD').strip()
        self.delivery = Path(self.tmp.name) / 'external'
        self.delivery.mkdir(mode=0o700)
        self.authorization = Path(self.tmp.name) / 'hosted-authorization.md'
        self._write_external()

    def _close_journals(self):
        for journal in getattr(self, 'journals', []):
            journal.close()

    def _write_external(self):
        request = copy.deepcopy(self.request)
        request['pull_request']['base'] = 'master'
        plan = self.plan
        (self.delivery / 'delivery-plan.json').write_bytes(d.canonical(plan) + b'\n')
        from ai_sdlc.native_git import Journal
        journal_path = self.delivery / 'delivery.jsonl'
        with Journal(journal_path, request['repository'], self.repo):
            pass
        number = 7
        sidecar = {
            'binding': {
                'base': self.base, 'destination': request['remote']['destination'], 'expected_old': None,
                'plan_digest': plan['digest'], 'pull_request': request['pull_request'],
                'ref': request['remote']['expected_ref'], 'repository': request['repository'],
                'sha': self.candidate, 'source': str(self.delivery / 'delivery-plan.json'),
                'pr_number': number,
                'receipt': {
                    'acceptance': 'PENDING', 'branch': 'feature/test', 'ci': 'CI_PASS',
                    'commit_sha': self.candidate, 'contract': d.CONTRACT, 'plan_digest': plan['digest'],
                    'pull_request': request['repository'] + '/pull/' + str(number),
                    'remote_sha': self.candidate, 'status': 'CI_PASS',
                },
                'steps': {plan['digest'] + ':push': 'complete', plan['digest'] + ':pull_request': 'complete'},
            },
            'pr_number': number,
        }
        (self.delivery / 'delivery.jsonl.remote.json').write_bytes(d.canonical(sidecar) + b'\n')
        proof = {
            'candidate_sha': self.candidate, 'parent_sha': self.base,
            'tree': self.git('rev-parse', self.candidate + '^{tree}').strip(),
            'plan_sha256': plan['digest'], 'evidence_manifest_verified': True,
            'local_mutations': 'NONE', 'hosted_mutations': 'NONE',
        }
        (self.delivery / 'candidate-proof.json').write_bytes(d.canonical(proof) + b'\n')
        self.authorization.write_text(
            'Supervised authorization boundary\n'
            f'candidate {self.candidate}\nbase {self.base}\nbranch feature/test\nplan {plan["digest"]}\n'
        )
        self.plan_digest = plan['digest']

    def test_import_is_provenance_preserving_and_idempotent(self):
        sources = {path: path.read_bytes() for path in self.delivery.iterdir()}
        first = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        second = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual((first['phase'], first['imported'], second['idempotent']), ('RECONCILED', True, True))
        self.assertEqual(sources, {path: path.read_bytes() for path in self.delivery.iterdir()})
        self.assertTrue((self.directory / run.RECONCILIATION_FILE).exists())
        self.assertEqual(run._plan(self.directory, None, self.repo)[1]['digest'], self.plan_digest)

    def native_sidecar(self):
        path = self.delivery / 'delivery.jsonl.remote.json'
        sidecar = d.load(path)
        for key in ('steps', 'receipt'):
            sidecar[key] = sidecar['binding'].pop(key)
        del sidecar['binding']['pr_number']
        sidecar['receipt'].update(remote_journal=str(path), status='DELIVERED')
        path.write_bytes(d.canonical(sidecar) + b'\n')
        return path, sidecar

    def test_native_import_and_interrupted_copy_preserve_exact_bytes(self):
        path, _ = self.native_sidecar()
        original = path.read_bytes()
        real_copy = run._copy_external

        def interrupt(data, target):
            if target.name == 'delivery.jsonl':
                raise KeyboardInterrupt
            real_copy(data, target)

        with patch.object(run, '_copy_external', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        saved = (self.directory / 'plan.json').read_bytes()
        result = run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertTrue(result['imported'])
        self.assertEqual((self.directory / path.name).read_bytes(), original)
        self.assertEqual((self.directory / 'plan.json').read_bytes(), saved)
        self.assertEqual(path.read_bytes(), original)
        with patch.object(run, '_deliver', side_effect=AssertionError('delivery replay')):
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'RECONCILED')
            with self.assertRaisesRegex(d.Rejected, 'OPERATION_NOT_GRANTED'):
                run.resume(self.repo, self.directory, message='Do not replay')
        (self.directory / path.name).write_bytes(original + b'\n')
        with self.assertRaisesRegex(d.Rejected, 'RECONCILIATION_IMPORT_CHANGED'):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual(path.read_bytes(), original)

    def test_native_import_rejects_hybrid_and_inconsistent_bindings(self):
        path, original = self.native_sidecar()
        for name, mutate in (
            ('hybrid', lambda row: row['binding'].update(steps=row['steps'])),
            ('unknown', lambda row: row.update(extra=True)),
            ('destination', lambda row: row['binding'].update(destination='https://github.com/o/other')),
            ('expected ref', lambda row: row['binding'].update(ref='refs/heads/other')),
            ('pending', lambda row: row['steps'].update({self.plan_digest + ':push': 'pending'})),
            ('invalid PR number', lambda row: row.update(pr_number=True)),
            ('receipt identity', lambda row: row['receipt'].update(branch='other')),
        ):
            with self.subTest(name=name):
                sidecar = copy.deepcopy(original)
                mutate(sidecar)
                path.write_bytes(d.canonical(sidecar) + b'\n')
                with self.assertRaises(d.Rejected):
                    run.reconcile_external(self.repo, self.directory, self.delivery,
                                           self.authorization, self.candidate)
                self.assertFalse((self.directory / 'plan.json').exists())
                self.assertFalse((self.directory / run.RECONCILIATION_FILE).exists())

    def test_imported_acceptance_binds_security_without_replaying_delivery(self):
        self.native_sidecar()
        run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        host = LifecycleDouble(self.repo, self.request)
        host.remote_head = self.candidate
        host.pr = dict(number=7, url='https://github.com/o/r/pull/7', state='OPEN', isDraft=True,
                       isCrossRepository=False, headRefName='feature/test', headRefOid=self.candidate,
                       headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'}, baseRefName='master')
        tty = fx.io.StringIO('YES\n')
        with patch.object(native, 'NativeRemote', return_value=host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stderr(fx.io.StringIO()):
            with self.assertRaisesRegex(d.Rejected, 'IMPORTED_SECURITY_REQUIRED'):
                run.accept(self.repo, self.directory)
            host.security = {}
            with self.assertRaisesRegex(d.Rejected, 'SECURITY_CHECKS_PENDING'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            host.security = {'CodeQL': ('completed', 'failure')}
            with self.assertRaisesRegex(d.Rejected, 'SECURITY_CHECKS_FAILED'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            host.security = {'CodeQL': ('completed', 'success')}
            host.base_tip = 'f' * 40
            with self.assertRaisesRegex(d.Rejected, 'REMOTE_BASE_MOVED'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            self.assertEqual(host.mutations, [])
            host.base_tip = self.base
            accepted = run.accept(self.repo, self.directory, security_checks=['CodeQL'])
            self.assertEqual(accepted['security_checks'], ['CodeQL'])
            self.assertEqual(accepted['reconciliation_digest'],
                             d.digest(d.load(self.directory / run.RECONCILIATION_FILE)))
            host.security = {}
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_CHECKS')
            self.assertEqual(host.mutations, [])
            host.security = {'CodeQL': ('completed', 'success')}
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_TRUNK_CHECKS')
            host.trunk['CodeQL'] = ('completed', 'success')
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'CLOSED')
        self.assertEqual(host.mutations, ['ready', 'merge'])

    def test_imported_acceptance_binds_explicit_trunk_security(self):
        self.native_sidecar()
        run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        host = LifecycleDouble(self.repo, self.request)
        host.remote_head = self.candidate
        host.pr = dict(number=7, url='https://github.com/o/r/pull/7', state='OPEN', isDraft=True,
                       isCrossRepository=False, headRefName='feature/test', headRefOid=self.candidate,
                       headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'}, baseRefName='master')
        host.security = {'CodeQL': ('completed', 'success')}
        tty = fx.io.StringIO('YES\n')
        with patch.object(native, 'NativeRemote', return_value=host), patch('sys.stdin', tty), \
                patch.object(tty, 'isatty', return_value=True), fx.redirect_stderr(fx.io.StringIO()):
            with self.assertRaisesRegex(d.Rejected, 'IMPORTED_SECURITY_REQUIRED'):
                run.accept(self.repo, self.directory, trunk_security_checks=ANALYSES)
            with self.assertRaisesRegex(d.Rejected, 'TRUNK_SECURITY_INVALID'):
                run.accept(self.repo, self.directory, security_checks=['CodeQL'], trunk_security_checks=[''])
            accepted = run.accept(self.repo, self.directory, security_checks=['CodeQL'],
                                  trunk_security_checks=ANALYSES[::-1] + ANALYSES[:1])
            self.assertEqual((accepted['security_checks'], accepted['trunk_security_checks']), (['CodeQL'], ANALYSES))
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'AWAITING_TRUNK_CHECKS')
            host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
            self.assertEqual(run.resume(self.repo, self.directory)['phase'], 'CLOSED')
        self.assertEqual(host.mutations, ['ready', 'merge'])

    def test_negative_controls_fail_closed_without_import(self):
        cases = (
            ('candidate', lambda: run.reconcile_external(self.repo, self.directory, self.delivery,
                                                         self.authorization, 'f' * 40)),
            ('tamper', lambda: ((self.delivery / 'delivery.jsonl.remote.json').write_text('{}'),
                                run.reconcile_external(self.repo, self.directory, self.delivery,
                                                        self.authorization, self.candidate))[1]),
            ('authorization', lambda: run.reconcile_external(self.repo, self.directory, self.delivery,
                                                             self.authorization.with_name('missing.md'),
                                                             self.candidate)),
        )
        for name, action in cases:
            with self.subTest(name=name):
                with self.assertRaises(d.Rejected):
                    action()
                self.assertFalse((self.directory / run.RECONCILIATION_FILE).exists())
                self.fresh_reconciliation()

    def fresh_reconciliation(self):
        self._close_journals()
        self.tmp.cleanup()
        self.setUp()

    def test_partial_import_never_overwrites_existing_artifact(self):
        (self.directory / 'plan.json').write_text('tampered\n')
        with self.assertRaisesRegex(d.Rejected, 'RECONCILIATION_CONFLICT'):
            run.reconcile_external(self.repo, self.directory, self.delivery, self.authorization, self.candidate)
        self.assertEqual((self.directory / 'plan.json').read_text(), 'tampered\n')


class MissionPrepareTests(unittest.TestCase):
    git = fx.NativeCLITests.git

    def setUp(self):
        fx.NativeCLITests.setUp(self)
        self.git('restore', '--', 'a.txt')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.state = Path(self.tmp.name) / 'prepare-state'
        self.state.mkdir(mode=0o700)
        self.env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def invoke(self, *args):
        out, err = fx.io.StringIO(), fx.io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run.m.main(['prepare', *args])
        raw = out.getvalue().strip()
        return code, (json.loads(raw) if raw else None), err.getvalue()

    def _add_copilot_context(self):
        (self.repo / 'AGENTS.md').write_text('Repository instructions.\n', encoding='utf-8')
        skill = self.repo / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md'
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text('KUWAKEN skill.\n', encoding='utf-8')
        self.git('add', 'AGENTS.md', '.agents/skills/kuwaken/SKILL.md')
        self.git('commit', '-m', 'Add context')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def test_prepare_minimal_provider_neutral_and_idempotent(self):
        target = Path(self.tmp.name) / 'prepared-repo'
        code, first, summary = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                           '--branch', 'feat/prep')
        self.assertEqual((code, first['phase']), (0, 'PREPARED'), (first, summary))
        self.assertEqual((first['checkout_state'], first['baseline_state']), ('CREATED', 'CREATED'))
        self.assertEqual(first['baseline_sha'], self.base)
        self.assertEqual(first['authorization'], 'NONE')
        self.assertIsNone(first['provider'])
        self.assertIsNone(first['context'])
        self.assertTrue(os.path.isdir(target / '.git') and not os.path.islink(target / '.git'))
        baseline_path = Path(first['baseline_record'])
        self.assertTrue(baseline_path.is_file())
        self.assertEqual(baseline_path.stat().st_mode & 0o077, 0)
        self.assertNotIn(target, baseline_path.parents)
        self.assertFalse((Path(first['mission_dir']) / 'grant.json').exists())
        self.assertIn('KUWAKEN mission: PREPARED', summary)
        self.assertIn('mission grant', first['next'])

        # Prepared ordinary checkout is compatible with the offline delivery planner.
        req = dict(self.request, expected_branch='feat/prep', base_sha=self.base, head_sha=self.base)
        req['remote'] = dict(self.request['remote'], expected_ref='refs/heads/feat/prep')
        _, evidence = d.plan(target, req)
        self.assertNotIn('UNSUPPORTED_GIT_LAYOUT', evidence['reasons'])

        # Re-running the exact command is deterministic, idempotent, and never rewrites baseline.json.
        before_bytes = baseline_path.read_bytes()
        before_ino = baseline_path.stat().st_ino
        code, second, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                      '--branch', 'feat/prep')
        self.assertEqual((code, second['phase']), (0, 'PREPARED'), second)
        self.assertEqual((second['checkout_state'], second['baseline_state']), ('REUSED', 'REUSED'))
        self.assertEqual(second['baseline_sha'], first['baseline_sha'])
        self.assertEqual(second['tree_sha'], first['tree_sha'])
        self.assertEqual(baseline_path.read_bytes(), before_bytes)
        self.assertEqual(baseline_path.stat().st_ino, before_ino)

    def test_prepare_reuses_copilot_context_validation_without_launching_provider(self):
        # Missing context blocks before creating checkout or baseline.
        missing_target = Path(self.tmp.name) / 'copilot-missing'
        code, blocked, _ = self.invoke('--repo', str(self.repo), '--checkout', str(missing_target),
                                       '--branch', 'feat/copilot', '--provider', 'copilot')
        self.assertEqual((code, blocked['phase'], blocked['reasons']),
                         (2, 'BLOCKED', ['COPILOT_CONTEXT_UNAVAILABLE']), blocked)
        self.assertFalse(missing_target.exists())

        # Valid context prepares checkout and reports repository-local paths with NOT_QUALIFIED discovery.
        self._add_copilot_context()
        target = Path(self.tmp.name) / 'copilot-ok'
        from ai_sdlc import cli
        out, err = fx.io.StringIO(), fx.io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['mission', 'prepare', '--repo', str(self.repo), '--checkout', str(target),
                             '--branch', 'feat/copilot', '--provider', 'copilot'])
        result = json.loads(out.getvalue().strip())
        self.assertEqual((code, result['phase']), (0, 'PREPARED'), (result, err.getvalue()))
        self.assertEqual(result['context']['availability'], 'OBSERVED')
        self.assertEqual(result['context']['native_discovery'], 'NOT_QUALIFIED')
        self.assertEqual(result['context']['instruction_consumption'], 'NOT_QUALIFIED')
        self.assertEqual(result['context']['paths'],
                         [str(target / 'AGENTS.md'), str(target / '.agents/skills/kuwaken/SKILL.md')])

    def test_prepare_fails_closed_on_dirty_incompatible_identity_drift_and_unsafe_paths(self):
        target = Path(self.tmp.name) / 'prepared-fail'
        code, ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual(code, 0, ok)

        # User edits in existing checkout must fail closed and never be overwritten.
        (target / 'a.txt').write_text('user edit\n', encoding='utf-8')
        code, dirty, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, dirty['reasons']), (2, ['PREPARE_CHECKOUT_DIRTY']), dirty)
        self.assertEqual((target / 'a.txt').read_text(encoding='utf-8'), 'user edit\n')
        subprocess.run(['git', '-C', str(target), 'checkout', '--', 'a.txt'], check=True)

        # Identity mismatch (different origin) fails closed.
        subprocess.run(['git', '-C', str(target), 'remote', 'set-url', 'origin',
                        'https://github.com/other/repo.git'], check=True)
        code, bad_id, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, bad_id['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), bad_id)
        subprocess.run(['git', '-C', str(target), 'remote', 'set-url', 'origin',
                        self.request['remote']['destination']], check=True)

        # Branch mismatch fails closed.
        code, bad_br, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/other')
        self.assertEqual((code, bad_br['reasons']), (2, ['PREPARE_BRANCH_MISMATCH']), bad_br)

        # Baseline drift (--start-sha mismatch) fails closed.
        code, drift, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                     '--branch', 'feat/prep', '--start-sha', '0' * 40)
        self.assertEqual((code, drift['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), drift)

        # Dirty source repository fails closed without touching target.
        (self.repo / 'a.txt').write_text('dirty source\n', encoding='utf-8')
        code, dirty_src, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                         '--branch', 'feat/prep')
        self.assertEqual((code, dirty_src['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), dirty_src)
        self.git('restore', '--', 'a.txt')

        # Linked worktree at --checkout fails closed with UNSUPPORTED_GIT_LAYOUT.
        wt = Path(self.tmp.name) / 'linked-wt'
        self.git('worktree', 'add', '-q', '-b', 'feat/wt', str(wt), self.base)
        code, bad_wt, _ = self.invoke('--repo', str(self.repo), '--checkout', str(wt), '--branch', 'feat/wt')
        self.assertEqual((code, bad_wt['reasons']), (2, ['UNSUPPORTED_GIT_LAYOUT']), bad_wt)

        # Symlink target and in-repo target fail closed.
        link_target = Path(self.tmp.name) / 'symlink-checkout'
        os.symlink(target, link_target)
        code, bad_link, _ = self.invoke('--repo', str(self.repo), '--checkout', str(link_target),
                                        '--branch', 'feat/prep')
        self.assertEqual((code, bad_link['reasons']), (2, ['UNSAFE_PATH']), bad_link)

        inside_target = self.repo / 'nested-checkout'
        code, bad_in, _ = self.invoke('--repo', str(self.repo), '--checkout', str(inside_target),
                                      '--branch', 'feat/nested')
        self.assertEqual((code, bad_in['reasons']), (2, ['PREPARE_CHECKOUT_UNSAFE']), bad_in)
        self.assertFalse(inside_target.exists())

    def test_prepare_never_replaces_existing_or_tampered_baseline_record(self):
        custom = Path(self.tmp.name) / 'custom-mission'
        custom.mkdir(mode=0o700)
        preexisting = custom / 'baseline.json'
        preexisting.write_text('{"keep": true}\n', encoding='utf-8')
        preexisting.chmod(0o600)

        # Brand-new checkout refuses pre-existing baseline.json without overwriting it.
        fresh_target = Path(self.tmp.name) / 'fresh-target'
        code, exists, _ = self.invoke('--repo', str(self.repo), '--checkout', str(fresh_target),
                                      '--branch', 'feat/prep', '--mission', str(custom))
        self.assertEqual((code, exists['reasons']), (2, ['PREPARE_BASELINE_EXISTS']), exists)
        self.assertFalse(fresh_target.exists())
        self.assertEqual(preexisting.read_text(encoding='utf-8'), '{"keep": true}\n')

        # Existing prepared checkout refuses tampered baseline.json without overwriting it.
        target = Path(self.tmp.name) / 'tamper-target'
        code, ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual(code, 0, ok)
        bpath = Path(ok['baseline_record'])
        tampered = json.loads(bpath.read_text(encoding='utf-8'))
        tampered['baseline_sha'] = 'f' * 40
        tampered_text = json.dumps(tampered)
        bpath.write_text(tampered_text, encoding='utf-8')
        code, bad_base, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target), '--branch', 'feat/prep')
        self.assertEqual((code, bad_base['reasons']), (2, ['PREPARE_BASELINE_UNSAFE']), bad_base)
        self.assertEqual(bpath.read_text(encoding='utf-8'), tampered_text)

        # Absent custom --mission directory is never auto-created.
        absent = Path(self.tmp.name) / 'absent-mission'
        code, bad_dir, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target),
                                       '--branch', 'feat/prep', '--mission', str(absent))
        self.assertEqual((code, bad_dir['reasons']), (2, ['NATIVE_PRIVATE_JOURNAL_REQUIRED']), bad_dir)
        self.assertFalse(absent.exists())

    def test_prepare_rejects_cross_mission_baseline_reuse_and_recovers_interrupted_capture(self):
        # 1. Cross-checkout / cross-mission baseline reuse fails closed without new schemas.
        target_a = Path(self.tmp.name) / 'checkout-a'
        target_b = Path(self.tmp.name) / 'checkout-b'
        code, res_a, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_a), '--branch', 'feat/a')
        self.assertEqual(code, 0, res_a)
        code, res_b, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b), '--branch', 'feat/b')
        self.assertEqual(code, 0, res_b)

        # Passing checkout A's default mission dir to checkout B fails closed.
        code, cross_def, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                         '--branch', 'feat/b', '--mission', res_a['mission_dir'])
        self.assertEqual((code, cross_def['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), cross_def)

        # Custom --mission dir with an unbound existing baseline.json fails closed without overwriting.
        custom = Path(self.tmp.name) / 'custom-shared'
        custom.mkdir(mode=0o700)
        (custom / 'baseline.json').write_bytes(Path(res_a['baseline_record']).read_bytes())
        (custom / 'baseline.json').chmod(0o600)
        before = (custom / 'baseline.json').read_bytes()
        code, unbound, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                       '--branch', 'feat/b', '--mission', str(custom))
        self.assertEqual((code, unbound['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), unbound)
        self.assertEqual((custom / 'baseline.json').read_bytes(), before)

        # Custom --mission dir bound by a grant for feat/b reuses matching baseline, rejects feat/a.
        with patch('sys.stdin', fx.io.StringIO('YES\n')), patch.object(sys.stdin, 'isatty', return_value=True), \
                contextlib.redirect_stderr(fx.io.StringIO()):
            run.grant(target_b, custom, 'Scoped task', ['a.txt'], ['ci-gate'], base='master', approver='Owner')
        code, bound_ok, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b),
                                        '--branch', 'feat/b', '--mission', str(custom))
        self.assertEqual((code, bound_ok['checkout_state'], bound_ok['baseline_state']), (0, 'REUSED', 'REUSED'), bound_ok)
        code, wrong_br, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_a),
                                        '--branch', 'feat/a', '--mission', str(custom))
        self.assertEqual((code, wrong_br['reasons']), (2, ['PREPARE_IDENTITY_MISMATCH']), wrong_br)

        # Mismatched ignored-file baseline evidence fails closed without overwriting baseline.json.
        b_default = Path(res_b['baseline_record'])
        altered = json.loads(b_default.read_text(encoding='utf-8'))
        altered['baseline_ignored_paths'] = ['stale.log']
        altered['digest'] = d.digest({k: v for k, v in altered.items() if k != 'digest'})
        altered_bytes = (json.dumps(altered, sort_keys=True) + '\n').encode('utf-8')
        b_default.write_bytes(altered_bytes)
        code, bad_ign, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_b), '--branch', 'feat/b')
        self.assertEqual((code, bad_ign['reasons']), (2, ['PREPARE_BASELINE_MISMATCH']), bad_ign)
        self.assertEqual(b_default.read_bytes(), altered_bytes)

        # 2. Interrupted preparation (checkout created, baseline capture fails) recovers cleanly.
        target_c = Path(self.tmp.name) / 'checkout-interrupted'
        mission_c = run.default_directory(target_c, 'feat/c')
        with patch.object(run, '_scope_command', side_effect=d.Rejected('GUIDED_BASELINE_FAILED')):
            code, failed, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, failed['reasons']), (2, ['GUIDED_BASELINE_FAILED']), failed)
        self.assertTrue((target_c / '.git').is_dir())
        self.assertFalse((mission_c / 'baseline.json').exists())

        # User edit after interruption blocks recovery without overwriting user changes.
        (target_c / 'a.txt').write_text('keep user edit\n', encoding='utf-8')
        code, blocked_edit, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, blocked_edit['reasons']), (2, ['PREPARE_CHECKOUT_DIRTY']), blocked_edit)
        self.assertEqual((target_c / 'a.txt').read_text(encoding='utf-8'), 'keep user edit\n')
        self.assertFalse((mission_c / 'baseline.json').exists())
        subprocess.run(['git', '-C', str(target_c), 'checkout', '--', 'a.txt'], check=True)

        # Clean retry completes deterministically with reused checkout and newly created baseline.
        code, recovered, _ = self.invoke('--repo', str(self.repo), '--checkout', str(target_c), '--branch', 'feat/c')
        self.assertEqual((code, recovered['phase'], recovered['checkout_state'], recovered['baseline_state']),
                         (0, 'PREPARED', 'REUSED', 'CREATED'), recovered)
        self.assertTrue((mission_c / 'baseline.json').is_file())


def fx_sha(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == '__main__':
    unittest.main()
