"""Mission lifecycle from Gate 1 to verified closure. Disposable repositories and a hosted double only."""
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import unittest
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
        self.objects, self.hosted_base = {}, None
        self.tree = self.parents = None
        self.open_rows, self.fail, self.crash, self.deny = [], None, None, None
        self.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]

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
        if args[0] == 'api':
            path = args[1].split('/', 3)[3]
            if path.startswith('git/ref/heads/'):
                name = path[len('git/ref/heads/'):]
                return {'ref': 'refs/heads/' + name, 'object': {'sha': self.hosted_base or self.base_tip}}
            if path.startswith('git/commits/') and not path.endswith(MERGE):
                sha = path.rsplit('/', 1)[1]
                head = self._git_line('cat-file', 'commit', sha).split('\n\n')[0].split('\n')
                row = {'sha': sha, 'tree': {'sha': head[0].split()[1]},
                       'parents': [{'sha': line.split()[1]} for line in head if line.startswith('parent ')]}
                return dict(row, **self.objects.get(sha, {}))
            if path.startswith('git/commits/'):
                return {'sha': MERGE, 'tree': {'sha': self.tree}, 'parents': [{'sha': p} for p in self.parents]}
            if path.startswith('compare/') and self.hosted_base and path.endswith('...' + self.hosted_base):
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
        if args[0] == 'ls-remote' and args[-1] == 'refs/heads/master':
            return f'{self.base_tip}\t{args[-1]}\n'.encode()
        return super().git_transport(*args, **kwargs)

    def _guarded_push(self, destination, ref, sha, expected):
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


REAL_OPEN = os.open


def _interrupted_record(path, *args, **kwargs):
    if str(path).endswith('acceptance.json'):
        raise KeyboardInterrupt
    return REAL_OPEN(path, *args, **kwargs)


def _clock_expiring(expired):
    """Closure's clock jumps past any acceptance once `expired()` holds."""
    real = run.Closure.__init__

    def init(closure, *args, **kwargs):
        real(closure, *args, **kwargs)
        closure.clock = lambda: time.time() + (run.m.MAX_LIFETIME * 2 if expired() else 0)
    return patch.object(run.Closure, '__init__', init)


@contextlib.contextmanager
def _expiring_after_begin(step):
    """Authority runs out while the durable begin entry of `step` is being written."""
    written, real = [], run.ClosureJournal.append

    def append(journal, event, **fields):
        entry = real(journal, event, **fields)
        if event == 'begin' and fields.get('step') == step:
            written.append(1)
        return entry

    with patch.object(run.ClosureJournal, 'append', append), _clock_expiring(lambda: bool(written)):
        yield


def _closure_events(directory):
    return [json.loads(line) for line in (directory / 'closure.jsonl').read_text().splitlines()]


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

    def test_native_authority_that_expires_during_the_guard_starts_no_mutation(self):
        self.delivered()
        real, seen = run._acceptable, []

        def acceptable(*args, **kwargs):
            seen.append(1)
            return real(*args, **kwargs)

        before = list(self.host.mutations)
        with patch.object(run, '_acceptable', side_effect=acceptable), _clock_expiring(lambda: len(seen) >= 2):
            code, result, _ = self.accept()  # the first call is Gate 2 itself; the second precedes ready
        self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], before), result)

    def test_native_authority_that_expires_during_the_begin_write_starts_no_mutation(self):
        for step, done in (('ready', []), ('merge', ['ready'])):
            with self.subTest(step=step):
                self.fresh()
                self.delivered()
                before = list(self.host.mutations)
                with _expiring_after_begin(step):
                    _, result, _ = self.accept()
                self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], before + done), result)
                self.assertFalse((self.directory / 'closure-receipt.json').exists())
                # The attempt stays recorded, so even a clock that reads earlier does not repeat or start it.
                _, result, _ = self.here('resume')
                self.assertEqual((result['reasons'], self.host.mutations),
                                 (['CLOSURE_OUTCOME_UNRESOLVED'], before + done), result)

    def test_authority_that_expires_during_the_retire_begin_write_keeps_the_branch(self):
        self.merged_with_retirement()
        self.git('switch', '--detach')
        with _expiring_after_begin('retire'):
            self.assertEqual(self.retirement(), 'RETAINED:GRANT_EXPIRED')
        self.assertNotIn('delete', self.host.mutations)
        self.assertEqual(self.retirement(), 'RETAINED:CLOSURE_OUTCOME_UNRESOLVED')
        self.assertNotIn('delete', self.host.mutations)

    def test_a_damaged_closure_journal_is_refused_and_left_as_found(self):
        self.delivered()
        self.host.trunk = {}
        self.accept()
        path = self.directory / 'closure.jsonl'
        intact = path.read_bytes()
        before = list(self.host.mutations)
        for name, damaged, reason in (
            ('torn tail', intact + b'{"v":1,"seq"', 'JOURNAL_TORN_TAIL'),
            ('cut entry', intact[:-7], 'JOURNAL_TORN_TAIL'),
            ('garbled entry', intact.replace(b'"event":"done"', b'"event":"gone"', 1), 'JOURNAL_INVALID'),
        ):
            with self.subTest(name=name):
                path.write_bytes(damaged)
                _, result, _ = self.here('resume')
                self.assertEqual((result['reasons'], self.host.mutations, path.read_bytes()),
                                 ([reason], before, damaged), result)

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
        with patch.object(run.os, 'open', _interrupted_record):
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


ADOPTED_RECEIPT_KEYS = {
    'contract', 'status', 'acceptance_contract', 'repository', 'candidate_sha', 'tree', 'base_sha', 'merge_sha',
    'parents', 'pull_request', 'commits', 'allowed_paths', 'required_checks', 'security_checks',
    'trunk_security_checks', 'trunk_checks', 'gate2_sha256', 'approver', 'assurance', 'implementation_authority',
    'delivery', 'independent_review'}


class AdoptionTests(unittest.TestCase):
    """D2: Gate 2 over a pull request delivered with plain Git. Nothing historical is created for it."""

    git = fx.NativeCLITests.git
    invoke = LifecycleTests.invoke
    here = LifecycleTests.here
    fresh = LifecycleTests.fresh

    def setUp(self):
        LifecycleTests.setUp(self)
        self.git('restore', '--', 'a.txt')
        self.host.ci_rows = [{'name': 'ci-gate', 'bucket': 'pass'}]
        self.host.security = {'CodeQL': ('completed', 'success')}
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        self.chain = []

    def write(self, name, text='x'):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git('add', '-A')

    def commit(self, message='step', *more):
        self.git('commit', '--allow-empty', '-m', message, *more)
        self.chain.append(self.git('rev-parse', 'HEAD').strip())
        return self.chain[-1]

    def three_commits(self):
        self.write('a.txt', 'one'); self.commit()
        self.write('dir/new.txt'); self.commit()
        self.git('mv', 'dir/new.txt', 'dir/moved.txt'); self.commit()

    def publish(self):
        head = self.git('rev-parse', 'HEAD').strip()
        self.host.remote_head = head
        self.host.pr = dict(number=7, url='https://github.com/o/r/pull/7', state='OPEN', isDraft=True,
                            isCrossRepository=False, headRefName='feature/test', headRefOid=head,
                            headRepository={'name': 'r'}, headRepositoryOwner={'login': 'o'}, baseRefName='master')
        return head

    def flags(self, candidate=None, allow=('a.txt', 'dir/'), trunk=True):
        out = ['--pull-request', '7', '--candidate', candidate or self.chain[-1], '--base', 'master',
               '--check', 'ci-gate', '--security-check', 'CodeQL', *(TRUNK_FLAGS if trunk else ())]
        for path in allow:
            out += ['--allow', path]
        return out

    def adopt(self, *more, answer='YES\n', tty=True, **kwargs):
        return self.here('accept', *self.flags(**kwargs), *more, answer=answer, tty=tty)

    def resume(self):
        return self.here('resume')

    def refused(self, reason, **kwargs):
        code, result, _ = self.adopt(**kwargs)
        self.assertEqual((result['reasons'], self.host.mutations), ([reason], []), result)
        self.assertNotEqual(code, 0)
        self.assertNotIn('next', result)
        self.assertFalse((self.directory / 'acceptance.json').exists())
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

    def ready_chain(self):
        self.three_commits()
        return self.publish()

    def accepted_waiting(self):
        """Accepted and merged, waiting for the trunk analyses."""
        self.ready_chain()
        for name in ANALYSES:
            self.host.trunk.pop(name)
        code, result, _ = self.adopt()
        self.assertEqual(result.get('phase'), 'AWAITING_TRUNK_CHECKS', result)

    def accepted_before_ready(self):
        """Accepted, interrupted before any hosted mutation was attempted."""
        head = self.ready_chain()
        with patch.object(run.Closure, 'run', side_effect=KeyboardInterrupt):
            self.adopt()
        self.assertTrue((self.directory / 'acceptance.json').exists())
        self.assertEqual(self.host.mutations, [])
        return head

    def test_three_plain_git_commits_close_with_one_command_and_one_confirmation(self):
        candidate = self.ready_chain()
        code, result, prompts = self.adopt()
        self.assertEqual((code, result.get('phase')), (0, 'CLOSED'), result)
        self.assertEqual((prompts + self.summary).count('Type YES'), 1)
        self.assertIn('does not show who authorized, performed or delivered', prompts)
        self.assertNotIn('did not authorize', prompts)
        self.assertIn('NOT_OBSERVED', self.summary)
        self.assertEqual((result['acceptance_contract'], result['implementation_authority']),
                         ('kuwaken-acceptance/2', 'NOT_OBSERVED'))
        self.assertEqual(self.host.mutations, ['ready', 'merge'])
        accepted = d.load(self.directory / 'acceptance.json')
        self.assertEqual((accepted['contract'], accepted['repository'], accepted['pr_number'],
                          accepted['candidate_sha'], accepted['base_sha'], accepted['allowed_paths'],
                          accepted['required_checks'], accepted['security_checks'], accepted['retire']),
                         ('kuwaken-acceptance/2', 'https://github.com/o/r', 7, candidate, self.base,
                          ['a.txt', 'dir/'], ['ci-gate'], ['CodeQL'], None))
        self.assertNotIn('gate1_sha256', accepted)
        self.assertEqual((accepted['implementation_authority'], accepted['delivery']),
                         ('NOT_OBSERVED', 'NOT_OBSERVED'))
        self.assertEqual(accepted['provenance']['unobserved'], ['delivery', 'implementation_authority'])
        self.assertEqual([row['sha'] for row in accepted['commits']], self.chain)
        self.assertEqual([row['parent'] for row in accepted['commits']], [self.base, *self.chain[:-1]])
        self.assertEqual(accepted['commits'][2]['paths'], [
            dict(path='dir/moved.txt', old_mode='000000', new_mode='100644'),
            dict(path='dir/new.txt', old_mode='100644', new_mode='000000')])
        receipt = d.load(Path(result['receipt']))
        self.assertEqual(set(receipt), ADOPTED_RECEIPT_KEYS)
        self.assertEqual((receipt['contract'], receipt['status'], receipt['acceptance_contract'], receipt['parents'],
                          receipt['commits'], receipt['implementation_authority'], receipt['delivery'],
                          receipt['independent_review']),
                         ('kuwaken-lifecycle/1', 'CLOSED_ADOPTED', 'kuwaken-acceptance/2', [self.base, candidate],
                          self.chain, 'NOT_OBSERVED', 'NOT_OBSERVED', 'NOT_RUN'))
        self.assertEqual(receipt['trunk_checks'], dict.fromkeys(['ci-gate', *ANALYSES], 'pass'))
        names = sorted(p.name for p in self.directory.iterdir())
        for forbidden in ('grant', 'mission', 'context', 'plan', 'delivery', 'external'):
            self.assertFalse([n for n in names if n.startswith(forbidden)], names)

    def test_native_acceptance_and_receipt_keep_their_exact_shape(self):
        self.write('a.txt', 'native')
        self.git('reset', '-q')
        self.host.remote_head, self.host.pr = None, None
        self.host.security, self.host.ci_rows = None, [{'name': 'ci-gate', 'bucket': 'pass'}]
        code, result, _ = self.here('grant', '--mission-text', 'Change a', '--allow', 'a.txt', '--check', 'ci-gate',
                                    '--base', 'master', answer='YES\n', tty=True)
        self.assertEqual(code, 0, result)
        self.here('resume', '--message', 'Change a')
        code, result, _ = self.here('accept', answer='YES\n', tty=True)
        self.assertEqual(result.get('phase'), 'CLOSED', result)
        self.assertEqual(set(d.load(self.directory / 'acceptance.json')), set(run.ACCEPTANCE_KEYS.split()))
        receipt = d.load(Path(result['receipt']))
        self.assertEqual((receipt['status'], set(receipt)), ('CLOSED', {
            'contract', 'status', 'repository', 'candidate_sha', 'tree', 'merge_sha', 'parents', 'pull_request',
            'trunk_checks', 'gate1_sha256', 'gate2_sha256', 'approver', 'assurance', 'independent_review'}))
        self.assertNotIn('implementation_authority', result)

    def test_interruption_after_each_hosted_mutation_resumes_without_repeating_it(self):
        for point in ('ready', 'merge'):
            with self.subTest(point=point):
                self.fresh()
                self.ready_chain()
                self.host.crash = ('after', point)
                _, result, _ = self.adopt()
                self.assertEqual(result['phase'], 'UNKNOWN', result)
                self.host.crash = None
                code, result, _ = self.resume()
                self.assertEqual((code, result.get('phase')), (0, 'CLOSED'), result)
                self.assertEqual(self.host.mutations, ['ready', 'merge'])

    def test_an_attempt_without_an_observed_effect_is_never_repeated(self):
        for point, done in (('ready', []), ('merge', ['ready'])):
            with self.subTest(point=point):
                self.fresh()
                self.ready_chain()
                self.host.crash = ('before', point)
                self.adopt()
                self.host.crash = None
                _, result, _ = self.resume()
                self.assertEqual(result['reasons'], ['CLOSURE_OUTCOME_UNRESOLVED'], result)
                self.assertEqual(self.host.mutations, done)

    def test_interrupted_capture_trunk_wait_and_receipt_recover(self):
        self.ready_chain()
        with patch.object(run.os, 'open', side_effect=_interrupted_record):
            _, result, _ = self.adopt()
        self.assertEqual(result['phase'], 'UNKNOWN', result)
        for name in ANALYSES:
            self.host.trunk.pop(name)
        _, result, _ = self.adopt()
        self.assertEqual(result.get('phase'), 'AWAITING_TRUNK_CHECKS', result)
        self.assertEqual(len(list(self.directory.glob('closure.interrupted-*.jsonl'))), 1)
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        with patch.object(run, '_evidence', side_effect=lambda directory, name, value: (_ for _ in ()).throw(
                KeyboardInterrupt) if name == 'closure' else None):
            _, result, _ = self.resume()
        self.assertEqual(result['phase'], 'UNKNOWN', result)
        receipt = (self.directory / 'closure-receipt.json').read_bytes()
        for _ in range(2):
            code, result, _ = self.resume()
            self.assertEqual((code, result.get('phase')), (0, 'CLOSED'), result)
        self.assertEqual((self.directory / 'closure-receipt.json').read_bytes(), receipt)
        self.assertEqual(self.host.mutations, ['ready', 'merge'])

    def test_every_intermediate_commit_is_held_to_the_allowed_paths(self):
        def added_then_removed():
            self.write('secret.txt'); self.commit()
            self.git('rm', '-q', 'secret.txt'); self.commit()

        def renamed_out_and_back():
            self.git('mv', 'a.txt', 'outside.txt'); self.commit()
            self.git('mv', 'outside.txt', 'a.txt'); self.commit()

        def renamed_in_from_outside():
            self.write('outside.txt'); self.commit()
            (self.repo / 'dir').mkdir()
            self.git('mv', 'outside.txt', 'dir/inside.txt'); self.commit()

        for case in (added_then_removed, renamed_out_and_back, renamed_in_from_outside):
            with self.subTest(case=case.__name__):
                self.fresh()
                case()
                self.publish()
                self.refused('ADOPTION_PATH_OUTSIDE')

    def test_symlinks_submodules_type_changes_and_unsupported_names_are_refused(self):
        def symlink():
            (self.repo / 'dir').mkdir()
            os.symlink('../a.txt', self.repo / 'dir' / 'link')
            self.git('add', '-A'); self.commit()
            self.git('rm', '-q', 'dir/link'); self.commit()

        def type_change():
            (self.repo / 'a.txt').unlink()
            os.symlink('elsewhere', self.repo / 'a.txt')
            self.git('add', '-A'); self.commit()
            (self.repo / 'a.txt').unlink()
            self.write('a.txt', 'regular'); self.commit()

        def submodule():
            self.git('config', 'diff.ignoreSubmodules', 'all')
            self.git('update-index', '--add', '--cacheinfo', '160000,%s,dir/sub' % self.base); self.commit()
            self.git('update-index', '--force-remove', 'dir/sub'); self.commit()

        for case in (symlink, type_change, submodule):
            with self.subTest(case=case.__name__):
                self.fresh()
                case()
                self.publish()
                self.refused('ADOPTION_ENTRY_UNSUPPORTED')
        self.fresh()
        self.write('dir/caf\u00e9.txt'); self.commit(); self.publish()
        self.refused('ADOPTION_PATH_UNSUPPORTED')

    def test_executable_bit_changes_are_regular_files(self):
        os.chmod(self.repo / 'a.txt', 0o755)
        self.git('add', '-A'); self.commit(); self.publish()
        _, result, _ = self.adopt()
        self.assertEqual(result.get('phase'), 'CLOSED', result)

    def test_chain_shape_length_and_agreement(self):
        self.write('a.txt', 'main side'); first = self.commit()
        self.git('checkout', '-q', '-b', 'side', self.base)
        self.write('dir/side.txt'); self.commit()
        self.git('checkout', '-q', 'feature/test')
        self.git('merge', '-q', '--no-ff', '-m', 'merge', 'side')
        self.chain.append(self.git('rev-parse', 'HEAD').strip()); self.publish()
        self.refused('ADOPTION_CHAIN_NOT_LINEAR')
        self.fresh()
        self.ready_chain()
        self.host.base_tip = 'f' * 40
        self.refused('ADOPTION_BASE_NOT_REACHED')
        for count, reason in ((51, 'ADOPTION_CHAIN_TOO_LONG'), (50, None)):
            with self.subTest(count=count):
                self.fresh()
                for _ in range(count):
                    self.commit()
                self.publish()
                if reason:
                    self.refused(reason)
                else:
                    _, result, _ = self.adopt()
                    self.assertEqual(result.get('phase'), 'CLOSED', result)
        for key, value in (('tree', {'sha': 'a' * 40}), ('parents', [{'sha': 'a' * 40}])):
            with self.subTest(key=key):
                self.fresh()
                self.ready_chain()
                self.host.objects[self.chain[1]] = {key: value}
                self.refused('ADOPTION_CHAIN_MISMATCH')

    def test_local_and_remote_identity_must_match_before_acceptance(self):
        cases = (
            ('moved head', lambda: setattr(self.host, 'remote_head', 'f' * 40), 'REMOTE_HEAD_CHANGED'),
            ('not draft', lambda: setattr(self.host, 'draft', False), 'PR_DRAFT_STATE_UNEXPECTED'),
            ('fork', lambda: self.host.pr.update(isCrossRepository=True), 'PR_IDENTITY_MISMATCH'),
            ('closed', lambda: self.host.pr.update(state='CLOSED'), 'PR_NOT_OPEN'),
            ('other base', lambda: self.host.pr.update(baseRefName='other'), 'PR_IDENTITY_MISMATCH'),
            ('dirty', lambda: (self.repo / 'a.txt').write_text('edited'), 'WORKTREE_CHANGED'),
            ('local head', lambda: self.commit(), 'COMMIT_IDENTITY_MISMATCH'),
            ('required CI', lambda: setattr(self.host, 'ci_rows', [{'name': 'ci-gate', 'bucket': 'fail'}]),
             'REQUIRED_CHECKS_FAILED'),
            ('security failed', lambda: self.host.security.update(CodeQL=('completed', 'failure')),
             'SECURITY_CHECKS_FAILED'),
            ('security missing', lambda: self.host.security.clear(), 'SECURITY_CHECKS_PENDING'),
        )
        for name, mutate, reason in cases:
            with self.subTest(name=name):
                self.fresh()
                candidate = self.ready_chain()
                mutate()
                self.refused(reason, candidate=candidate)

    def test_declined_non_interactive_and_stale_confirmations_persist_nothing(self):
        self.ready_chain()
        self.refused('APPROVAL_REQUIRED', answer='NO\n')
        self.refused('NON_INTERACTIVE_APPROVAL_REQUIRED', tty=False)
        for name, mutate, reason in (
            ('base', lambda: setattr(self.host, 'base_tip', 'f' * 40), 'REMOTE_BASE_MOVED'),
            ('head', lambda: setattr(self.host, 'remote_head', 'f' * 40), 'REMOTE_HEAD_CHANGED'),
            ('chain', lambda: self.host.objects.update({self.chain[0]: {'tree': {'sha': 'a' * 40}}}),
             'ADOPTION_CHAIN_MISMATCH'),
        ):
            with self.subTest(name=name):
                self.fresh()
                self.ready_chain()

                class Answer(fx.io.StringIO):
                    def readline(inner, *args):
                        mutate()
                        return 'YES\n'

                with patch.object(fx.io, 'StringIO', side_effect=_first_call(Answer)):
                    self.refused(reason)

    def test_adoption_never_mixes_with_a_mission_or_repeats(self):
        self.ready_chain()
        self.directory.mkdir(mode=0o700, parents=True)
        for name in ('grant.json', 'mission.jsonl', 'plan.json', 'context.json', 'external-reconciliation.json',
                     'delivery.jsonl'):
            with self.subTest(name=name):
                (self.directory / name).write_text('{}')
                self.refused('ADOPTION_MISSION_CONFLICT')
                (self.directory / name).unlink()
        _, result, _ = self.adopt()
        self.assertEqual(result.get('phase'), 'CLOSED', result)
        _, result, _ = self.adopt()
        self.assertEqual(result['reasons'], ['GRANT_EXISTS'], result)

    def test_mutable_remote_state_is_revalidated_before_ready_and_merge(self):
        cases = (
            ('base', lambda: setattr(self.host, 'base_tip', 'f' * 40), 'REMOTE_BASE_MOVED'),
            ('head', lambda: setattr(self.host, 'remote_head', 'f' * 40), 'REMOTE_HEAD_CHANGED'),
            ('ci', lambda: setattr(self.host, 'ci_rows', [{'name': 'ci-gate', 'bucket': 'fail'}]),
             'REQUIRED_CHECKS_FAILED'),
            ('security', lambda: self.host.security.update(CodeQL=('completed', 'skipped')),
             'SECURITY_CHECKS_FAILED'),
            ('chain', lambda: self.host.objects.update({self.chain[0]: {'tree': {'sha': 'a' * 40}}}),
             'ADOPTION_CHAIN_MISMATCH'),
        )
        for name, mutate, reason in cases:
            with self.subTest(name=name):
                self.fresh()
                self.accepted_before_ready()
                mutate()
                _, result, _ = self.resume()
                self.assertEqual((result['reasons'], self.host.mutations), ([reason], []), result)
        self.fresh()
        self.ready_chain()
        self.host.crash = ('after', 'ready')
        self.adopt()
        self.host.crash = None
        self.host.base_tip = 'f' * 40
        _, result, _ = self.resume()
        self.assertEqual((result['reasons'], self.host.mutations), (['REMOTE_BASE_MOVED'], ['ready']), result)

    def test_trunk_security_failures_never_produce_a_receipt(self):
        self.accepted_waiting()
        name = ANALYSES[0]
        self.host.trunk.update({other: ('completed', 'success') for other in ANALYSES[1:]})
        _, result, _ = self.resume()
        self.assertEqual(result['checks'][name], 'pending', result)
        self.host.trunk[name] = ('completed', 'skipped')
        _, result, _ = self.resume()
        self.assertEqual(result['reasons'], ['TRUNK_CHECKS_FAILED'], result)
        self.host.trunk[name] = ('completed', 'success')
        self.host.trunk_namesakes = [(name, 'completed', 'success')]
        _, result, _ = self.resume()
        self.assertEqual(result['reasons'], ['TRUNK_CHECK_AMBIGUOUS'], result)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

    def test_without_trunk_names_a_realistic_trunk_stays_pending(self):
        self.ready_chain()
        _, result, _ = self.adopt(trunk=False)
        self.assertEqual((result.get('phase'), result['checks']['CodeQL']), ('AWAITING_TRUNK_CHECKS', 'pending'))

    def test_altered_acceptance_records_are_refused(self):
        self.accepted_before_ready()
        path = self.directory / 'acceptance.json'
        original = path.read_bytes()
        edits = (
            ('repository', lambda r: r.update(repository='https://github.com/o/other')),
            ('number', lambda r: r.update(pr_number=8)),
            ('candidate', lambda r: r.update(candidate_sha=self.chain[1])),
            ('base', lambda r: r.update(base_sha=self.chain[0])),
            ('order', lambda r: r['commits'].reverse()),
            ('dropped commit', lambda r: r['commits'].pop(1)),
            ('hidden path', lambda r: r['commits'][1].update(paths=[])),
            ('widened', lambda r: r.update(allowed_paths=['a.txt', 'dir/', 'extra/'])),
            ('checks', lambda r: r.update(required_checks=['other'])),
            ('security', lambda r: r.update(security_checks=['other'])),
            ('trunk', lambda r: r.pop('trunk_security_checks')),
            ('authority', lambda r: r.update(implementation_authority='OBSERVED')),
            ('provenance', lambda r: r.update(provenance={})),
            ('retire', lambda r: r.update(retire={'ref': 'x'})),
            ('as native', lambda r: r.update(contract='kuwaken-acceptance/1')),
            ('gate one', lambda r: r.update(gate1_sha256='a' * 64)),
        )
        for name, edit in edits:
            for resealed in (False, True):
                with self.subTest(name=name, resealed=resealed):
                    row = d.load(path)
                    edit(row)
                    if resealed:
                        row['digest'] = d.digest({k: v for k, v in row.items() if k != 'digest'})
                    path.write_bytes(d.canonical(row) + b'\n')
                    code, result, _ = self.resume()
                    self.assertNotIn(result['phase'], ('CLOSED', 'AWAITING_TRUNK_CHECKS'), result)
                    self.assertTrue(result['reasons'], result)
                    self.assertEqual(self.host.mutations, [])
                    path.write_bytes(original)
        self.git('remote', 'set-url', 'origin', 'https://github.com/o/other.git')
        _, result, _ = self.resume()
        self.assertEqual((result['reasons'], self.host.mutations), (['ADOPTION_REPOSITORY_MISMATCH'], []), result)

    def test_adoption_flags_are_explicit_and_complete(self):
        self.ready_chain()
        full = self.flags(trunk=False)

        def without(flag):
            at = full.index(flag)
            return full[:at] + full[at + 2:]

        cases = [without(flag) for flag in ('--candidate', '--base', '--check', '--security-check')]
        cases += [without('--allow')[:-2], full + ['--retire-branch'], ['--candidate', self.chain[-1]],
                  ['--allow', 'a.txt'], ['--pull-request', 'x', *full[2:]]]
        for argv in cases:
            with self.subTest(argv=argv):
                code, out, err = LifecycleTests.invoke_usage(self, 'accept', '--repo', str(self.repo), *argv)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('usage:', err)
        self.assertEqual(self.host.mutations, [])
        for allow in (('../a',), ('a.txt/..',), ('.git/',)):
            self.refused('ADOPTION_PATHS_INVALID', allow=allow)

    def move_base_during_walk(self, read):
        """The base moves while the numbered chain object is being read."""
        real, seen = self.host.commit_object, []

        def commit_object(sha):
            seen.append(sha)
            if len(seen) == read:
                self.host.base_tip = 'f' * 40
            return real(sha)
        return patch.object(self.host, 'commit_object', side_effect=commit_object)

    def test_the_base_must_agree_between_git_transport_and_the_hosted_repository(self):
        self.ready_chain()
        self.host.hosted_base = 'f' * 40  # as when local configuration redirects the transport elsewhere
        self.refused('ADOPTION_BASE_MISMATCH')
        self.fresh()
        self.accepted_before_ready()
        self.host.hosted_base = 'f' * 40
        _, result, _ = self.resume()
        self.assertEqual((result['reasons'], self.host.mutations), (['ADOPTION_BASE_MISMATCH'], []), result)

    def test_mutable_state_is_read_after_the_chain_walk(self):
        # Three reads open the run, three precede ready and three precede merge.
        for read, done in ((4, []), (7, ['ready'])):
            with self.subTest(read=read):
                self.fresh()
                self.accepted_before_ready()
                with self.move_base_during_walk(read):
                    _, result, _ = self.resume()
                self.assertEqual((result['reasons'], self.host.mutations), (['REMOTE_BASE_MOVED'], done), result)
        self.fresh()
        self.ready_chain()
        with self.move_base_during_walk(7):  # the walk that follows the typed confirmation
            self.refused('REMOTE_BASE_MOVED')

    def test_a_second_capture_cannot_archive_a_recorded_journal(self):
        self.ready_chain()
        first = {}
        real = run._record_acceptance

        def overtaken(repo, directory, value, now):
            if not first:  # another capture of the same pull request records while this one is about to
                first['value'] = value
                real(repo, directory, value, now)
                first['journal'] = (directory / 'closure.jsonl').read_bytes()
            return real(repo, directory, value, now)

        with patch.object(run, '_record_acceptance', side_effect=overtaken):
            _, result, _ = self.adopt()
        self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXISTS'], []), result)
        self.assertEqual((self.directory / 'closure.jsonl').read_bytes(), first['journal'])
        self.assertEqual(list(self.directory.glob('closure.interrupted-*.jsonl')), [])
        _, result, _ = self.resume()
        self.assertEqual(result.get('phase'), 'CLOSED', result)

    def test_capture_is_serialized_per_mission_directory(self):
        self.ready_chain()
        self.directory.mkdir(mode=0o700, parents=True)
        held = os.open(str(self.directory), os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.refused('ACCEPTANCE_LOCKED')
        self.assertFalse((self.directory / 'closure.jsonl').exists())

    def test_an_interrupted_record_write_leaves_nothing_that_blocks_recapture(self):
        self.ready_chain()
        real_open, real_fdopen, records = os.open, os.fdopen, set()

        def opened(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if str(path).endswith('acceptance.json'):
                records.add(fd)
            return fd

        def wrapped(fd, *args, **kwargs):
            stream = real_fdopen(fd, *args, **kwargs)
            if fd in records:
                write = stream.write

                def half(data):
                    write(data[:len(data) // 2])
                    stream.flush()
                    raise KeyboardInterrupt
                stream.write = half
            return stream

        with patch.object(run.os, 'open', side_effect=opened), patch.object(run.os, 'fdopen', side_effect=wrapped):
            _, result, _ = self.adopt()
        self.assertEqual(result['phase'], 'UNKNOWN', result)
        self.assertFalse((self.directory / 'acceptance.json').exists())
        _, result, _ = self.adopt()
        self.assertEqual(result.get('phase'), 'CLOSED', result)

    def test_the_receipt_requires_the_hosted_base_to_contain_the_merge(self):
        self.accepted_waiting()
        self.host.trunk.update({name: ('completed', 'success') for name in ANALYSES})
        self.host.hosted_base = 'f' * 40  # transport still reports the merge; the hosted base has moved off it
        _, result, _ = self.resume()
        self.assertEqual(result['reasons'], ['TRUNK_MERGE_NOT_ON_BASE'], result)
        self.assertFalse((self.directory / 'closure-receipt.json').exists())

    def test_authority_that_expires_during_the_guard_starts_no_mutation(self):
        for read, done in ((4, []), (7, ['ready'])):
            with self.subTest(read=read):
                self.fresh()
                self.accepted_before_ready()
                real, seen = self.host.commit_object, []

                def commit_object(sha):
                    seen.append(sha)
                    return real(sha)

                with patch.object(self.host, 'commit_object', side_effect=commit_object), \
                        _clock_expiring(lambda: len(seen) >= read):
                    _, result, _ = self.resume()
                self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], done), result)
                begun = [json.loads(line) for line in (self.directory / 'closure.jsonl').read_text().splitlines()]
                self.assertEqual([e['step'] for e in begun if e['event'] == 'begin'], done)

    def test_authority_that_expires_during_the_begin_write_starts_no_adopted_mutation(self):
        for step, done in (('ready', []), ('merge', ['ready'])):
            with self.subTest(step=step):
                self.fresh()
                self.ready_chain()
                with _expiring_after_begin(step):
                    _, result, _ = self.adopt()
                self.assertEqual((result['reasons'], self.host.mutations), (['GRANT_EXPIRED'], done), result)
                self.assertEqual([e['step'] for e in _closure_events(self.directory) if e['event'] == 'begin'],
                                 done + [step])
                self.assertFalse((self.directory / 'closure-receipt.json').exists())
                _, result, _ = self.resume()
                self.assertEqual((result['reasons'], self.host.mutations), (['CLOSURE_OUTCOME_UNRESOLVED'], done),
                                 result)

    def test_an_interrupted_journal_write_does_not_block_recapture(self):
        for which, keep in ((1, 0), (1, 2), (2, 2)):  # the header write or the accept write; nothing or half
            with self.subTest(write=which, keep=keep):
                self.fresh()
                self.ready_chain()
                real, seen = os.write, []

                def write(fd, data):
                    if b'"event":' in bytes(data):
                        seen.append(1)
                        if len(seen) == which:
                            if keep:
                                real(fd, bytes(data)[:len(data) // keep])
                            raise KeyboardInterrupt
                    return real(fd, data)

                with patch.object(run.os, 'write', side_effect=write):
                    _, result, _ = self.adopt()
                self.assertEqual(result['phase'], 'UNKNOWN', result)
                _, result, _ = self.adopt()
                self.assertEqual(result.get('phase'), 'CLOSED', result)
                self.assertEqual(self.host.mutations, ['ready', 'merge'])

    def test_the_closure_target_satisfies_the_real_adapter_and_carries_no_plan(self):
        target = run._adoption_target(dict(repository='https://github.com/o/r', branch='feature/test',
                                           pr_base='master', required_checks=['ci-gate']))
        self.assertEqual(set(target), {'repository', 'expected_branch', 'operations', 'remote', 'pull_request',
                                       'required_ci'})
        with patch('ai_sdlc.delivery_native.shutil.which', side_effect=['/bin/git', '/bin/gh']):
            adapter = native.NativeRemote(self.repo, target)
        self.assertEqual((adapter.head, adapter.name, adapter.destination),
                         ('feature/test', 'o/r', 'https://github.com/o/r.git'))


def _first_call(replacement):
    """Replace only the first StringIO the helper builds: the terminal input."""
    real, seen = fx.io.StringIO, []

    def build(*args):
        seen.append(1)
        return (replacement if len(seen) == 1 else real)(*args)
    return build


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
