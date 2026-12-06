"""The mission lifecycle: derive a Gate 1 grant, resume, capture Gate 2 and close (docs/DELIVERY_EXECUTOR.md).

Each invocation observes, advances to the next gate, pending check or stop, and exits. Delivery reuses the
native executor under the Gate 1 grant. Terminal capture is POLICY_ONLY for both gates."""
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse

from . import delivery as d
from . import delivery_native as native
from . import mission as m
from .native_git import REASON, Journal, clean

CONTEXT_CONTRACT = 'kuwaken-mission-context/1'
RECONCILIATION_CONTRACT = 'kuwaken-external-reconciliation/1'
RECONCILIATION_FILE = 'external-reconciliation.json'
RECONCILIATION_IMPORTS = {'plan': 'plan.json', 'delivery_journal': 'delivery.jsonl',
                          'remote_sidecar': 'delivery.jsonl.remote.json'}
RECONCILIATION_SOURCES = dict(RECONCILIATION_IMPORTS, plan='delivery-plan.json',
                              candidate_proof='candidate-proof.json', hosted_authorization=None)
ACCEPTANCE_CONTRACT = 'kuwaken-acceptance/1'
# Gate 2 over a pull request KUWAKEN did not deliver. There is no Gate 1 digest and none is implied.
ADOPTED_CONTRACT = 'kuwaken-acceptance/2'
ADOPTED_STATUS = 'CLOSED_ADOPTED'
CHAIN_LIMIT = 50
REGULAR_MODES = ('000000', '100644', '100755')
UNOBSERVED = dict(implementation_authority='NOT_OBSERVED', delivery='NOT_OBSERVED')
PROVENANCE = dict(
    observed=['base_sha', 'branch', 'commits', 'repository', 'tree'],
    owner_stated=['allowed_paths', 'candidate_sha', 'pr_base', 'pr_number', 'required_checks', 'security_checks',
                  'trunk_security_checks'],
    unobserved=sorted(UNOBSERVED))
CLOSURE_JOURNAL_CONTRACT = 'kuwaken-closure-journal/1'
LIFECYCLE_CONTRACT = 'kuwaken-lifecycle/1'
CLOSURE_OPERATIONS = ['ready', 'merge', 'trunk_verify', 'receipt']
ACCEPTANCE_KEYS = ('contract gate gate1_sha256 repository base_sha pr_base branch candidate_sha tree pr_number '
                   'required_checks operations retire expires_at backend assurance approver captured_at '
                   'mission_directory digest')
ADOPTED_KEYS = (ACCEPTANCE_KEYS.replace('gate1_sha256 ', '')
                + ' allowed_paths commits security_checks provenance implementation_authority delivery')
# Only these two inherited variables are dropped; any other GIT_* still refuses in the planner.
DROPPED_ENVIRONMENT = ('GIT_EDITOR', 'GIT_PAGER')
# Reasons meaning this session lacks a capability, so the same command belongs in a session that has it.
HANDOFF = frozenset((
    'GH_UNAVAILABLE', 'GIT_UNAVAILABLE', 'NATIVE_COMMAND_FAILED', 'NATIVE_COMMAND_OUTCOME_UNKNOWN',
    'GH_WRITE_CAPABILITY_UNVERIFIED', 'NATIVE_CONFIGURED_HOOK', 'NON_INTERACTIVE_APPROVAL_REQUIRED',
    'GIT_WRITE_BLOCKED'))
WAITING = ('AWAITING_CI', 'AWAITING_SECURITY_CHECKS', 'AWAITING_CHECKS', 'AWAITING_TRUNK_CHECKS')
GUIDED_BINDING = ' | KUWAKEN guided checks SHA256 '
MAX_WAIT, POLL_SECONDS = 3600, 10
USAGE = (
    'usage: kuwaken mission prepare --checkout PATH --branch BRANCH [--repo PATH] [--start-sha SHA]\n'
    '           [--base BRANCH] [--mission DIR] [--provider copilot|codex]\n'
    '       kuwaken mission grant --mission-text TEXT --allow PATH [--allow PATH ...] --check NAME [--check NAME ...]\n'
    '           [--repo PATH] [--mission DIR] [--base BRANCH] [--approver NAME] [--hours 1-168] [--attempts 1-2]\n'
    '       kuwaken mission resume [--repo PATH] [--mission DIR] [--message LINE] [--body LINE] [--executor NAME]\n'
    '           [--wait SECONDS] [--mission-text TEXT --allow PATH --check NAME [--attempts 1-2]]\n'
    '       kuwaken mission resume --guided --start-sha SHA --checkout NEW --branch BRANCH --base BRANCH\n'
    '           --mission-text TEXT --allow PATH --check NAME (--security-check NAME | --no-security-checks)\n'
    '           [--trunk-security-check NAME ...] --verify-command TEXT [--provider codex|copilot]\n'
    '           [--repo PATH] [--wait SECONDS]\n'
    '       kuwaken mission accept [--wait SECONDS] [--repo PATH] [--mission DIR] [--retire-branch] [--approver NAME] [--hours 1-168]\n'
    '           [--security-check NAME ...] (required for imported delivery) [--trunk-security-check NAME ...]\n'
    '       kuwaken mission accept --pull-request N --candidate SHA --base BRANCH --allow PATH [--allow PATH ...]\n'
    '           --check NAME --security-check NAME [--trunk-security-check NAME ...] [--repo PATH] [--mission DIR]\n'
    '       kuwaken mission reconcile --repo PATH --mission DIR --delivery DIR --authorization FILE --candidate SHA\n'
    '       kuwaken mission grant --repo PATH --envelope FILE --mission DIR --approver NAME\n'
    '       kuwaken mission status --repo PATH --mission DIR')


class ClosureJournal(Journal):
    """The existing hash-chained journal with the events of one accepted closure."""

    FIELDS = {
        'header': 'repository root contract',
        'accept': 'grant_sha256 candidate',
        'begin': 'grant_sha256 step',
        'done': 'grant_sha256 step value',
        'stop': 'grant_sha256 reason',
    }
    STEPS = ('ready', 'merge', 'trunk_verify', 'receipt', 'retire')

    def append(self, event, **fields):
        if event == 'header':
            fields['contract'] = CLOSURE_JOURNAL_CONTRACT
        return super().append(event, **fields)

    def _check(self, entry, status):
        event = entry['event']
        clean(entry)
        if event == 'header':
            d.require(entry['contract'] == CLOSURE_JOURNAL_CONTRACT and d.text(entry['repository'])
                      and d.text(entry['root']), 'JOURNAL_INVALID')
            return
        grant = entry['grant_sha256']
        if event == 'accept':
            d.require('accept' not in status and d.oid(entry['candidate']), 'JOURNAL_INVALID')
            status['accept'] = grant
            return
        d.require(status.get('accept') == grant, 'JOURNAL_INVALID')
        if event == 'stop':
            d.require(REASON.fullmatch(entry['reason']) is not None, 'JOURNAL_INVALID')
            return
        step = entry['step']
        d.require(step in self.STEPS and status.get(step) != 'done', 'JOURNAL_INVALID')
        if event == 'begin':
            d.require(step not in status, 'JOURNAL_INVALID')
            status[step] = 'begun'
        else:
            status[step] = 'done'


# ---- repository facts ----

def _git(repo, *args, global_config=False, ok=(0,)):
    tool = shutil.which('git')
    d.require(tool is not None, 'GIT_UNAVAILABLE')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
    if not global_config:
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    try:
        done = subprocess.run([tool, '--no-optional-locks', '-c', 'core.hooksPath=' + os.devnull,
                               '-c', 'core.fsmonitor=false', '-C', str(repo), *args],
                              env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        raise d.Rejected('GIT_OUTCOME_UNKNOWN') from None
    d.require(done.returncode in ok, 'GIT_FAILED')
    return done.stdout.decode('utf-8', 'strict')


def _line(repo, *args, **kwargs):
    return _git(repo, *args, **kwargs).strip()


def _branch(repo):
    value = _line(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD', ok=(0, 1))
    d.require(bool(value), 'DETACHED_HEAD')
    return value


def _changed(repo):
    out = _git(repo, 'status', '--porcelain', '--untracked-files=all', '--no-renames', '-z')
    return sorted(item[3:] for item in out.split('\0') if item)


def default_directory(repo, branch):
    state = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    key = hashlib.sha256((str(repo) + '\0' + branch).encode('utf-8')).hexdigest()[:16]
    return Path(os.path.abspath(state)) / 'kuwaken' / 'missions' / key


def _program():
    """The launcher that was actually invoked, so a printed command runs without PATH changes."""
    invoked = sys.argv[0] if sys.argv else ''
    if os.path.basename(invoked) in ('kuwaken', 'ai-sdlc', 'forgi') and os.path.isfile(invoked):
        return shlex.quote(os.path.abspath(invoked))
    if invoked.endswith(os.path.join('ai_sdlc', '__main__.py')):
        return shlex.quote(sys.executable) + ' -m ai_sdlc'
    return 'kuwaken'


def command(action, repo, directory):
    return '%s mission %s --repo %s --mission %s' % (_program(), action, shlex.quote(str(repo)),
                                                     shlex.quote(str(directory)))


def grant_command(repo, directory, text, allowed, checks, attempts=None):
    """The complete Gate 1 command for the owner's terminal, from facts the caller supplied."""
    parts = [command('grant', repo, directory), '--mission-text', shlex.quote(text)]
    for flag, values in (('--allow', allowed), ('--check', checks)):
        for value in values:
            parts += [flag, shlex.quote(value)]
    if attempts is not None:
        parts += ['--attempts', shlex.quote(attempts)]
    return ' '.join(parts)


def _names(attempt):
    suffix = '' if attempt == 1 else '-%d' % attempt
    return 'plan%s.json' % suffix, 'delivery%s.jsonl' % suffix, 'delivery' + suffix


# ---- private files ----

def _write(path, data):
    """Atomic private replacement."""
    fd, name = tempfile.mkstemp(prefix='.mission-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, str(path))
    finally:
        Path(name).unlink(missing_ok=True)


def _private(path, code):
    info = d.safe_path(path).lstat()
    d.require(info.st_uid == os.geteuid() and info.st_nlink == 1 and not info.st_mode & 0o077, code)
    return d.load(path)


def _file_digest(path):
    return hashlib.sha256(d.read(path)).hexdigest()


def _external_file(directory, name):
    directory = d.safe_path(directory)
    path = directory / name
    d.require(d.present(path), 'RECONCILIATION_EVIDENCE_MISSING')
    d.require(not path.is_symlink(), 'RECONCILIATION_EVIDENCE_UNSAFE')
    d.safe_path(path)
    return path


def _copy_external(data, target):
    if d.present(target):
        d.require(not target.is_symlink() and d.read(target) == data, 'RECONCILIATION_CONFLICT')
        return
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            target.unlink()
        raise


def _reconciliation_json(data):
    # Validate the bytes we will hash and preserve, including duplicate-key rejection.
    return json.loads(data.decode('utf-8'), object_pairs_hook=d.object_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(d.Rejected('INVALID_JSON')))


def _reconciliation_plan(data):
    plan = _reconciliation_json(data)
    d.keys(plan, 'contract request snapshot authorized_state digest')
    d.require(plan['contract'] == d.CONTRACT
              and plan['digest'] == d.digest({k: v for k, v in plan.items() if k != 'digest'}),
              'RECONCILIATION_PLAN_INVALID')
    request = plan['request']
    d.validate_request(request)
    d.require(request['operations'] == ['commit', 'push', 'pull_request']
              and not request['authorization_ref'].startswith('mission-grant:'), 'HOSTED_AUTHORIZATION_MISSING')
    return plan


def _reconciliation_sidecar(data, plan, candidate):
    """Read either exact sidecar layout without changing its original bytes."""
    sidecar = _reconciliation_json(data)
    d.require(isinstance(sidecar, dict), 'INVALID_CONTRACT')
    fields = 'base destination expected_old plan_digest pull_request ref repository sha source'
    receipt_fields = 'acceptance branch ci commit_sha contract plan_digest pull_request remote_sha status'
    if set(sidecar) == {'binding', 'steps', 'pr_number', 'receipt'}:
        binding, steps, receipt = (sidecar[k] for k in ('binding', 'steps', 'receipt'))
        d.keys(binding, fields)
        d.keys(receipt, receipt_fields + ' remote_journal')
        path = receipt['remote_journal']
        d.require(d.text(path) and Path(path).is_absolute() and '..' not in Path(path).parts
                  and path.endswith('.remote.json'), 'RECONCILIATION_DELIVERY_MISMATCH')
    else:
        d.keys(sidecar, 'binding pr_number')
        binding = sidecar['binding']
        d.keys(binding, fields + ' pr_number receipt steps')
        d.require(binding['pr_number'] == sidecar['pr_number']
                  and type(binding['pr_number']) is int, 'RECONCILIATION_DELIVERY_MISMATCH')
        steps, receipt = binding['steps'], binding['receipt']
        d.keys(receipt, receipt_fields)
    number, request, digest = sidecar['pr_number'], plan['request'], plan['digest']
    remote, ci = request['remote'], receipt['ci']
    expected = dict(base=request['base_sha'], destination=remote['destination'], expected_old=remote['expected_sha'],
                    plan_digest=digest, pull_request=request['pull_request'], ref=remote['expected_ref'],
                    repository=request['repository'], sha=candidate)
    d.require(type(number) is int and number > 0
              and remote['expected_ref'] == 'refs/heads/' + request['expected_branch']
              and request['pull_request']['draft'] is True
              and all(binding[key] == value for key, value in expected.items())
              and d.text(binding['source']) and Path(binding['source']).is_absolute()
              and '..' not in Path(binding['source']).parts
              and steps == {digest + ':push': 'complete', digest + ':pull_request': 'complete'}
              and receipt['contract'] == d.CONTRACT and receipt['acceptance'] == 'PENDING'
              and receipt['branch'] == request['expected_branch']
              and receipt['commit_sha'] == receipt['remote_sha'] == candidate
              and receipt['plan_digest'] == digest
              and receipt['pull_request'] == request['repository'] + '/pull/' + str(number)
              and ci in ('CI_PASS', 'CI_PENDING', 'CI_FAILED', 'CI_UNKNOWN', 'NOT_REQUESTED')
              and (receipt['status'] == ci
                   or (receipt['status'] == 'DELIVERED' and ci in ('CI_PASS', 'NOT_REQUESTED'))),
              'RECONCILIATION_DELIVERY_MISMATCH')
    return number, ci


def _validate_reconciliation_inputs(repo, grant, sources, candidate):
    data = {name: d.read(path) for name, path in sources.items()}
    plan = _reconciliation_plan(data['plan'])
    request = plan['request']
    proof = _reconciliation_json(data['candidate_proof'])
    d.keys(proof, 'candidate_sha parent_sha tree plan_sha256 evidence_manifest_verified local_mutations hosted_mutations')
    d.require(proof['candidate_sha'] == candidate and proof['parent_sha'] == request['base_sha']
              and proof['plan_sha256'] == plan['digest'] and proof['evidence_manifest_verified'] is True
              and proof['local_mutations'] == 'NONE' and proof['hosted_mutations'] == 'NONE',
              'RECONCILIATION_CANDIDATE_MISMATCH')
    number, ci = _reconciliation_sidecar(data['remote_sidecar'], plan, candidate)
    d.require(_line(repo, 'rev-parse', '--verify', 'HEAD') == candidate
              and _branch(repo) == request['expected_branch']
              and _line(repo, 'rev-list', '--parents', '-n1', candidate).split() == [candidate, request['base_sha']]
              and _line(repo, 'rev-parse', '--verify', candidate + '^{tree}') == proof['tree']
              and not _changed(repo), 'RECONCILIATION_LOCAL_IDENTITY_MISMATCH')
    d.require(grant['repository'] == request['repository'] and grant['base_sha'] == request['base_sha']
              and grant['branch'] == request['expected_branch'] and grant['pr_base'] == request['pull_request']['base']
              and grant['operations'] == ['stage', 'commit'] and grant['required_checks'] == request['required_ci']
              and all(any(path == allowed or (allowed.endswith('/') and path.startswith(allowed))
                          for allowed in grant['allowed_paths'])
                      for path in request['authorized_files']),
              'LOCAL_GRANT_MISMATCH')
    auth_text = data['hosted_authorization'].decode('utf-8', 'strict')
    for marker in (candidate, request['base_sha'], request['expected_branch'], plan['digest'],
                   'Supervised authorization boundary'):
        d.require(marker in auth_text, 'HOSTED_AUTHORIZATION_MISMATCH')
    with Journal(sources['delivery_journal'], request['repository'], plan['snapshot']['root'], create=False) as journal:
        d.require(os.pread(journal.fd, d.LIMIT + 1, 0) == data['delivery_journal'],
                  'RECONCILIATION_SOURCE_CHANGED')
    return dict(
        contract=RECONCILIATION_CONTRACT,
        candidate_sha=candidate,
        plan_digest=plan['digest'],
        repository=request['repository'],
        base_sha=request['base_sha'],
        branch=request['expected_branch'],
        pr_number=number,
        hosted_authorization_ref=request['authorization_ref'],
        imported_at=int(time.time()),
        sources={name: {'path': str(path), 'sha256': hashlib.sha256(data[name]).hexdigest()}
                 for name, path in sources.items()},
        imported_files=RECONCILIATION_IMPORTS,
    ), data, ci


def _validate_imported_reconciliation(directory):
    record = _private(directory / RECONCILIATION_FILE, 'RECONCILIATION_RECORD_UNSAFE')
    d.keys(record, 'contract candidate_sha plan_digest repository base_sha branch pr_number hosted_authorization_ref '
             'imported_at sources imported_files')
    d.require(record['contract'] == RECONCILIATION_CONTRACT and type(record['imported_at']) is int
              and record['imported_files'] == RECONCILIATION_IMPORTS, 'RECONCILIATION_RECORD_INVALID')
    d.keys(record['sources'], ' '.join(RECONCILIATION_SOURCES))
    for source in record['sources'].values():
        d.keys(source, 'path sha256')
        d.require(_file_digest(Path(source['path'])) == source['sha256'], 'RECONCILIATION_SOURCE_CHANGED')
    data = {}
    for key, name in RECONCILIATION_IMPORTS.items():
        path = directory / name
        d.require(d.present(path), 'RECONCILIATION_IMPORT_MISSING')
        data[key] = d.read(path)
        d.require(hashlib.sha256(data[key]).hexdigest() == record['sources'][key]['sha256'],
                  'RECONCILIATION_IMPORT_CHANGED')
    plan = _reconciliation_plan(data['plan'])
    request = plan['request']
    number, _ = _reconciliation_sidecar(data['remote_sidecar'], plan, record['candidate_sha'])
    d.require(record['plan_digest'] == plan['digest'] and record['pr_number'] == number
              and record['repository'] == request['repository'] and record['base_sha'] == request['base_sha']
              and record['branch'] == request['expected_branch']
              and record['hosted_authorization_ref'] == request['authorization_ref'],
              'RECONCILIATION_DELIVERY_MISMATCH')
    return record


def reconcile_external(repo, directory, delivery, authorization, candidate):
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    delivery, authorization = d.safe_path(delivery), Path(os.path.abspath(os.path.expanduser(str(authorization))))
    d.require(d.oid(candidate), 'RECONCILIATION_CANDIDATE_INVALID')
    d.require(d.present(authorization) and not authorization.is_symlink(), 'RECONCILIATION_EVIDENCE_MISSING')
    authorization = d.safe_path(authorization)
    d.require(repo != delivery and repo not in delivery.parents and repo not in authorization.parents,
              'RECONCILIATION_SOURCE_INSIDE_REPOSITORY')
    sources = {key: _external_file(delivery, name) for key, name in RECONCILIATION_SOURCES.items()
               if name is not None}
    sources['hosted_authorization'] = authorization
    record_path = directory / RECONCILIATION_FILE
    with m.Mission(repo, directory) as held:
        if d.present(record_path):
            record = _validate_imported_reconciliation(directory)
            d.require(record['candidate_sha'] == candidate
                      and all(record['sources'][key]['path'] == str(path) for key, path in sources.items()),
                      'RECONCILIATION_CONFLICT')
            return dict(phase='RECONCILED', candidate_sha=candidate, imported=False, idempotent=True,
                        provenance=str(record_path))
        record, data, ci = _validate_reconciliation_inputs(repo, held.grant, sources, candidate)
        sealed, observed = held._events('sealed'), held._events('observed')
        journal_path = directory / RECONCILIATION_IMPORTS['delivery_journal']
        d.require(held.attempt == 1 and not held._events('consume'), 'RECONCILIATION_MISSION_CONFLICT')
        if sealed:
            d.require(sealed[0]['plan_digest'] == record['plan_digest']
                      and sealed[0]['head_sha'] == record['base_sha']
                      and sealed[0]['delivery_journal'] == str(journal_path),
                      'RECONCILIATION_MISSION_CONFLICT')
        if observed:
            d.require(observed[-1]['candidate'] == candidate and observed[-1]['pr_number'] == record['pr_number']
                      and observed[-1]['ci'] == ci, 'RECONCILIATION_MISSION_CONFLICT')
        for key, name in RECONCILIATION_IMPORTS.items():
            _copy_external(data[key], directory / name)
        if not sealed:
            held._append('sealed', plan_digest=record['plan_digest'], head_sha=record['base_sha'],
                         delivery_journal=str(journal_path))
        if not observed:
            held.observe(candidate, record['pr_number'], ci)
        _write(record_path, d.canonical(record) + b'\n')
    return dict(phase='RECONCILED', candidate_sha=candidate, imported=True, idempotent=False,
                provenance=str(record_path))


def _evidence(directory, name, value):
    """Preserve one observation and refresh the digest manifest. Nothing here is read back as authority."""
    folder = directory / 'evidence'
    folder.mkdir(mode=0o700, exist_ok=True)
    d.safe_path(folder)
    _write(folder / (name + '.json'), d.canonical(value) + b'\n')
    rows = []
    for path in sorted(list(folder.glob('*.json')) + [p for p in directory.iterdir() if p.is_file()
                                                    and p.name != 'MANIFEST.sha256' and not p.name.startswith('.')]):
        rows.append('%s  %s\n' % (hashlib.sha256(d.read(path)).hexdigest(), path.relative_to(directory).as_posix()))
    _write(directory / 'MANIFEST.sha256', ''.join(rows).encode('utf-8'))


def _init_default_directory(repo, directory):
    """Initialize the default mission directory privately, rejecting symlinks or in-repo paths."""
    d.require(repo not in directory.parents and directory != repo, 'JOURNAL_INSIDE_REPOSITORY')
    current = Path(directory.anchor)
    for part in directory.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            current.mkdir(mode=0o700)
        else:
            d.require(not stat.S_ISLNK(info.st_mode), 'UNSAFE_PATH')


# ---- trunk security names ----
# A base push can report different check names than the pull request. The owner may name them; nothing is inferred.

def _trunk_names(value):
    d.require(isinstance(value, list) and value and all(d.text(name) for name in value)
              and value == sorted(set(value)), 'TRUNK_SECURITY_INVALID')
    return value


def _single_run_checks(remote, sha, required):
    """Each required name as pass, fail or pending, refusing namesakes. Both are decided from one response."""
    value = remote.api('commits/' + sha + '/check-runs?per_page=100')
    try:
        rows = value['check_runs']
        d.require(type(value['total_count']) is int and value['total_count'] == len(rows), 'CHECK_RUNS_INCOMPLETE')
        result = {}
        for name in required:
            found = [row for row in rows if row['name'] == name]
            d.require(len(found) <= 1, 'TRUNK_CHECK_AMBIGUOUS')
            if not found or found[0]['status'] != 'completed':
                result[name] = 'pending'
            else:
                result[name] = 'pass' if found[0]['conclusion'] == 'success' else 'fail'
    except (KeyError, TypeError):
        raise d.Rejected('GH_RESPONSE_INVALID') from None
    return result


def _origin_repository(repo):
    url = _line(repo, 'config', '--get', 'remote.origin.url', ok=(0, 1))
    repository = url[:-4] if url.endswith('.git') else url
    d.require(re.fullmatch(r'https://github\.com/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*', repository),
              'NATIVE_DESTINATION_UNSUPPORTED')
    return repository


# ---- Gate 1 ----

def grant(repo, directory, text, allowed, checks, base=None, approver=None, hours=72, clock=time.time, attempts=1,
          guided_checks=None):
    """Derive the envelope from repository facts and capture it through the existing terminal backend."""
    repo = d.safe_path(repo)
    d.require(type(attempts) is int and 1 <= attempts <= m.MAX_CANDIDATES, 'GRANT_ATTEMPT_LIMIT_UNSUPPORTED')
    branch = _branch(repo)
    if base is None:
        head = _line(repo, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', ok=(0, 1))
        d.require(head.startswith('origin/'), 'BASE_BRANCH_UNKNOWN')
        base = head[len('origin/'):]
    repository = _origin_repository(repo)
    name = _line(repo, 'config', '--get', 'user.name', global_config=True, ok=(0, 1))
    email = _line(repo, 'config', '--get', 'user.email', global_config=True, ok=(0, 1))
    d.require(d.text(name) and d.text(email), 'AUTHOR_IDENTITY_UNKNOWN')
    d.require(checks, 'REQUIRED_CHECKS_MISSING')
    if guided_checks is not None:
        d.require(d.text(text) and GUIDED_BINDING not in text, 'USAGE')
        text += GUIDED_BINDING + d.digest(guided_checks) + ' ' + json.dumps(guided_checks, sort_keys=True)
    envelope = dict(contract=m.GRANT_CONTRACT, gate='gate1', tier='supervised', mission=text, repository=repository,
                    base_sha=_line(repo, 'rev-parse', '--verify', 'HEAD'), branch=branch, pr_base=base,
                    allowed_paths=sorted(set(allowed)), operations=list(m.OPERATIONS),
                    required_checks=sorted(set(checks)), expires_at=int(clock()) + hours * 3600,
                    attempt_limit=attempts,
                    minimum_assurance=m.ASSURANCE)
    default = default_directory(repo, branch)
    if directory is None:
        directory = default
    else:
        directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
    if directory == default:
        _init_default_directory(repo, directory)
    captured = m.capture(repo, envelope, directory, approver or name, clock=clock)
    context = dict(contract=CONTEXT_CONTRACT, grant_sha256=captured['digest'], author_name=name, author_email=email)
    if guided_checks is not None:
        context.update(guided_checks)
    _write(directory / 'context.json', d.canonical(context) + b'\n')
    return captured, directory


# ---- delivery under Gate 1 ----

def _context(directory, gate1):
    d.require(d.present(directory / 'context.json'), 'MISSION_CONTEXT_MISSING')
    value = _private(directory / 'context.json', 'MISSION_CONTEXT_UNSAFE')
    keys = 'contract grant_sha256 author_name author_email'
    if GUIDED_BINDING in gate1['mission']:
        bound = ['security_checks', 'verification']
        if 'trunk_security_checks' in value:
            bound.append('trunk_security_checks')
        keys += ' ' + ' '.join(bound)
        checks = {key: value.get(key) for key in bound}
        d.require(all(isinstance(items, list) and all(d.text(item) for item in items) for items in checks.values())
                  and checks['verification']
                  and gate1['mission'].split(GUIDED_BINDING, 1)[1]
                  == d.digest(checks) + ' ' + json.dumps(checks, sort_keys=True), 'MISSION_CONTEXT_MISMATCH')
    d.keys(value, keys)
    d.require(value['contract'] == CONTEXT_CONTRACT and value['grant_sha256'] == gate1['digest'],
              'MISSION_CONTEXT_MISMATCH')
    return value


def _derive_plan(repo, gate1, message, body, previous=None, parent=None):
    """The initial plan, or a correction that builds on the delivered parent with the same branch and pull request."""
    branch, base = gate1['branch'], parent or gate1['base_sha']
    d.require(_line(repo, 'rev-parse', '--verify', 'HEAD') == base, 'PLAN_SEALED_AFTER_MUTATION')
    files = _changed(repo)
    d.require(files, 'NO_CHANGES_TO_DELIVER')
    for path in files:
        d.require(any(path == a or (a.endswith('/') and path.startswith(a)) for a in gate1['allowed_paths']),
                  'GRANT_PATH_OUTSIDE')
    url = _line(repo, 'config', '--get', 'remote.origin.url')
    request = dict(
        repository=gate1['repository'], expected_branch=branch, base_sha=base, head_sha=base, authorized_files=files,
        operations=['commit', 'push', 'pull_request'], commit=dict(message=message, signing='forbidden'),
        remote=dict(name='origin', destination=url, expected_ref='refs/heads/' + branch, expected_sha=parent),
        pull_request=previous['pull_request'] if previous else
        dict(title=message, body=body, base=gate1['pr_base'], draft=True),
        required_ci=gate1['required_checks'], authorization_ref='mission-grant:' + gate1['digest'][:32],
        executor='kuwaken-mission-resume', retry=dict(max_attempts=1, backoff_seconds=0))
    plan, evidence = d.plan(repo, request)
    d.require(evidence['status'] in ('READY', 'PARTIAL'), 'PLAN_NOT_READY')
    return plan


def _correct(repo, directory, held, message, body):
    """Start the one correction: fresh remote facts first, then a new journal and plan for a new identity."""
    candidate, number = (held.correctable()[k] for k in ('candidate', 'pr_number'))
    previous = d.load(directory / _names(held.attempt)[0])['request']
    d.require(type(number) is int, 'CORRECTION_REMOTE_STATE')
    remote = native.NativeRemote(repo, previous, str(directory))
    remote.preflight()
    state = remote.pr_state(number)
    d.require(state['state'] == 'OPEN' and state['draft'] is True and state['head'] == candidate
              and remote.ref(remote.destination, remote.ref_name) == candidate, 'CORRECTION_REMOTE_STATE')
    d.require(_base_tip(remote, previous) == held.grant['base_sha'], 'REMOTE_BASE_MOVED')
    plan = _derive_plan(repo, held.grant, message, body, previous, candidate)
    held.start_correction()
    _write(directory / _names(held.attempt + 1)[0], d.canonical(plan) + b'\n')


def _deliver(repo, directory, message, body):
    with m.Mission(repo, directory) as held:
        gate1 = held.grant
        context = _context(directory, gate1)
        d.require(_branch(repo) == gate1['branch'], 'GRANT_BRANCH_MISMATCH')
        attempt, sealed = held.attempt, held._events('sealed')
        observed = held._events('observed')
        path = directory / _names(attempt)[0]
        if 'security_checks' in context and message is not None and not sealed:
            _verify_guided(repo, directory, gate1, context)
        if sealed:
            d.require(d.present(path), 'SEALED_PLAN_MISSING')
            if (message is not None and observed and _changed(repo)
                    and _line(repo, 'rev-parse', '--verify', 'HEAD') == observed[-1]['candidate']):
                _correct(repo, directory, held, message, body)
                attempt += 1
        elif message is not None:
            previous = None if attempt == 1 else d.load(directory / _names(attempt - 1)[0])['request']
            plan = _derive_plan(repo, gate1, message, body, previous, None if attempt == 1 else held.base)
            _write(path, d.canonical(plan) + b'\n')
        elif not d.present(path):
            return dict(phase='NEEDS_CANDIDATE', reasons=['CANDIDATE_DESCRIPTION_REQUIRED'],
                        next=command('resume', repo, directory) + " --message 'ONE LINE'")
    plan_name, journal_name, evidence_name = _names(attempt)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        native._execute(['--repo', str(repo), '--input', str(directory / plan_name),
                         '--journal', str(directory / journal_name),
                         '--author-name', context['author_name'], '--author-email', context['author_email'],
                         '--mission', str(directory)])
    receipt = json.loads(out.getvalue())
    _evidence(directory, evidence_name, receipt)
    phase, action = {'CI_PASS': ('AWAITING_GATE_2', 'accept'), 'CI_PENDING': ('AWAITING_CI', 'resume'),
                     'CI_FAILED': ('CI_FAILED', None)}.get(receipt['ci'], ('CI_UNKNOWN', 'resume'))
    result = dict(phase=phase, candidate_sha=receipt['commit_sha'], pull_request=receipt['pull_request'],
                  ci=receipt['ci'], reasons=[])
    if 'security_checks' in context:
        result['scope_verified'] = True
    if phase == 'AWAITING_GATE_2' and context.get('security_checks'):
        remote = native.NativeRemote(repo, d.load(directory / plan_name)['request'], str(directory))
        checks = remote.commit_checks(receipt['commit_sha'], context['security_checks'])
        _evidence(directory, 'candidate-security', dict(candidate_sha=receipt['commit_sha'], checks=checks))
        result['security_checks'] = checks
        if any(value == 'fail' for value in checks.values()):
            result.update(phase='CI_FAILED', reasons=['SECURITY_CHECKS_FAILED'])
            action = None
        elif any(value != 'pass' for value in checks.values()):
            result.update(phase='AWAITING_SECURITY_CHECKS', reasons=['SECURITY_CHECKS_PENDING'])
            action = 'resume'
    if action:
        result['next'] = command(action, repo, directory)
    return result


# ---- Gate 2 and closure ----

def _plan(directory, gate1_digest, repo):
    """The sealed plan, re-checked against the Gate 1 journal."""
    with m.Mission(repo, directory) as held:
        gate1, sealed, name = held.grant, held._events('sealed'), _names(held.attempt)[0]
    d.require(gate1['digest'] == gate1_digest or gate1_digest is None, 'ACCEPTANCE_GRANT_MISMATCH')
    d.require(sealed and d.present(directory / name), 'NOT_DELIVERED')
    plan = d.load(directory / name)
    d.require(plan['digest'] == sealed[0]['plan_digest']
              and plan['digest'] == d.digest({k: v for k, v in plan.items() if k != 'digest'}), 'DIGEST_MISMATCH')
    return gate1, plan


def _sidecar(repo, directory):
    """The delivery record of the latest attempt; an earlier candidate's record is stale."""
    with m.Mission(repo, directory) as held:
        path = directory / (_names(held.attempt)[1] + '.remote.json')
    d.require(d.present(path), 'NOT_DELIVERED')
    return _private(path, 'REMOTE_JOURNAL_UNSAFE')


def _base_tip(remote, request):
    return remote.ref(remote.destination, 'refs/heads/' + request['pull_request']['base'])


def _acceptable(remote, request, accepted, draft, security=()):
    """Fresh remote facts that must hold for the exact candidate before it can be accepted or merged."""
    candidate = accepted['candidate_sha']
    state = remote.pr_state(accepted['pr_number'])
    d.require(state['state'] == 'OPEN', 'PR_NOT_OPEN')
    d.require(state['head'] == candidate and remote.ref(remote.destination, remote.ref_name) == candidate,
              'REMOTE_HEAD_CHANGED')
    d.require(state['draft'] is draft, 'PR_DRAFT_STATE_UNEXPECTED')
    d.require(_base_tip(remote, request) == accepted['base_sha'], 'REMOTE_BASE_MOVED')
    ci = remote.ci(accepted['pr_number'])
    d.require(ci == 'CI_PASS', {'CI_PENDING': 'REQUIRED_CHECKS_PENDING',
                                'CI_FAILED': 'REQUIRED_CHECKS_FAILED'}.get(ci, 'REQUIRED_CHECKS_UNKNOWN'))
    if security:
        checks = remote.commit_checks(candidate, security)
        d.require(not any(value == 'fail' for value in checks.values()), 'SECURITY_CHECKS_FAILED')
        d.require(all(checks.get(name) == 'pass' for name in security), 'SECURITY_CHECKS_PENDING')


def accept(repo, directory, retire=False, approver=None, hours=24, clock=time.time, security_checks=(),
           trunk_security_checks=()):
    """Capture Gate 2 for the exact delivered candidate, from observations made now."""
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    acceptance, journal = directory / 'acceptance.json', directory / 'closure.jsonl'
    d.require(not d.present(acceptance), 'GRANT_EXISTS')
    d.require(sys.stdin.isatty(), 'NON_INTERACTIVE_APPROVAL_REQUIRED')
    gate1, plan = _plan(directory, None, repo)
    imported = gate1['operations'] == ['stage', 'commit'] or d.present(directory / RECONCILIATION_FILE)
    if imported:
        reconciled = _validate_imported_reconciliation(directory)
        d.require(security_checks and all(d.text(name) for name in security_checks), 'IMPORTED_SECURITY_REQUIRED')
        security = sorted(set(security_checks))
        trunk = sorted(set(trunk_security_checks))
        if trunk:
            _trunk_names(trunk)
        context = {'author_name': gate1['approver']}
        declared = {'binding': {'sha': reconciled['candidate_sha'], 'plan_digest': reconciled['plan_digest']},
                    'pr_number': reconciled['pr_number']}
    else:
        d.require(not security_checks and not trunk_security_checks, 'USAGE')  # bound at Gate 1, never here
        context = _context(directory, gate1)
        security = context.get('security_checks', ())
        trunk = context.get('trunk_security_checks')
        declared = _sidecar(repo, directory)
    request = plan['request']
    candidate = _line(repo, 'rev-parse', '--verify', 'HEAD')
    d.require(declared['binding']['sha'] == candidate and declared['binding']['plan_digest'] == plan['digest']
              and type(declared['pr_number']) is int, 'COMMIT_IDENTITY_MISMATCH')
    d.require(not _changed(repo), 'WORKTREE_CHANGED')
    now = int(clock())
    d.require(type(hours) is int and 0 < hours * 3600 <= m.MAX_LIFETIME, 'GRANT_EXPIRY_INVALID')
    value = dict(
        contract=ACCEPTANCE_CONTRACT, gate='gate2', gate1_sha256=gate1['digest'], repository=gate1['repository'],
        base_sha=gate1['base_sha'], pr_base=gate1['pr_base'], branch=gate1['branch'], candidate_sha=candidate,
        tree=_line(repo, 'rev-parse', '--verify', candidate + '^{tree}'), pr_number=declared['pr_number'],
        required_checks=gate1['required_checks'], operations=CLOSURE_OPERATIONS + (['retire'] if retire else []),
        retire=dict(ref='refs/heads/' + gate1['branch'], expected_sha=candidate,
                    no_incident_or_hold_declared=True) if retire else None,
        expires_at=now + hours * 3600, backend=m.BACKEND, assurance=m.ASSURANCE,
        approver=approver or context['author_name'], captured_at=now, mission_directory=str(directory))
    d.require(d.text(value['approver']), 'GRANT_INVALID')
    if imported:
        value.update(reconciliation_digest=d.digest(reconciled), security_checks=security)
    if trunk:
        value['trunk_security_checks'] = _trunk_names(trunk)
    value['digest'] = d.digest(value)
    remote = native.NativeRemote(repo, request, str(directory))
    remote.preflight()
    _acceptable(remote, request, value, True, security)
    if security:
        print('Review applicable security alerts for this candidate before confirming.', file=sys.stderr)
    print(json.dumps(value, sort_keys=True, indent=2), file=sys.stderr)
    print('Assurance is POLICY_ONLY. This accepts exactly candidate %s and authorizes its guarded merge and closure.'
          % candidate, file=sys.stderr)
    if retire:
        print('It also authorizes conditional retirement of %s, and declares that no incident or hold names it.'
              % gate1['branch'], file=sys.stderr)
    print('Type YES to accept: ', end='', flush=True, file=sys.stderr)
    d.require(sys.stdin.readline().rstrip('\r\n') == 'YES', 'APPROVAL_REQUIRED')
    # A correction started while the question was open makes what was shown stale.
    d.require(_plan(directory, gate1['digest'], repo)[1]['digest'] == plan['digest'], 'ACCEPTANCE_STALE')
    if imported:
        d.require(d.digest(_validate_imported_reconciliation(directory)) == value['reconciliation_digest'],
                  'ACCEPTANCE_STALE')
    _record_acceptance(repo, directory, value, now)
    return value


@contextlib.contextmanager
def _capture_lock(directory):
    """One Gate 2 capture at a time for a mission directory. The lock is on the directory; no file is added."""
    fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise d.Rejected('ACCEPTANCE_LOCKED') from None
        yield fd
    finally:
        os.close(fd)


def _record_acceptance(repo, directory, value, now):
    acceptance, journal = directory / 'acceptance.json', directory / 'closure.jsonl'
    with _capture_lock(directory) as folder:
        # A record that appeared while the question was open owns the journal; closure may already be using it.
        d.require(not d.present(acceptance), 'GRANT_EXISTS')
        if d.present(journal):
            # An earlier capture was interrupted before its record existed. Keep it, only if nothing was attempted.
            with ClosureJournal(journal, value['repository'], repo, create=False) as stale:
                d.require(all(e['event'] == 'accept' for e in stale.entries[1:]), 'GRANT_EXISTS')
            os.replace(str(journal), str(directory / ('closure.interrupted-%d.jsonl' % now)))
        # Journal and record are each published whole or not at all, so an interrupted write never blocks a
        # later capture. Closure needs both, and the record appears last.
        started, pending = directory / '.pending-closure.jsonl', directory / '.pending-acceptance.json'
        for leftover in (started, pending):
            leftover.unlink(missing_ok=True)
        with ClosureJournal(started, value['repository'], repo) as local:
            local.append('accept', grant_sha256=value['digest'], candidate=value['candidate_sha'])
        os.replace(str(started), str(journal))
        fd = os.open(str(pending), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(d.canonical(value) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(pending), str(acceptance))
        os.fsync(folder)


# ---- adopted pull requests ----
# Facts come from Git and GitHub now, scope from the owner now. No plan, grant, delivery journal or sidecar is
# created, and nothing here describes how or under what authority the commits were made.

def _allowed(path, allowed):
    return any(path == a or (a.endswith('/') and path.startswith(a)) for a in allowed)


def _valid_paths(value):
    return (isinstance(value, list) and bool(value) and value == sorted(set(value))
            and all(isinstance(p, str) and d.relative(p[:-1] if p.endswith('/') else p) for p in value))


def _names_list(value):
    return isinstance(value, list) and bool(value) and all(d.text(n) for n in value) and value == sorted(set(value))


def _mission_files(directory):
    found = [directory / name for name in ('grant.json', 'context.json', RECONCILIATION_FILE)]
    for pattern in ('mission*.jsonl', 'plan*.json', 'delivery*'):
        found += directory.glob(pattern)
    return any(d.present(path) for path in found)


def _raw_commit(repo, sha):
    """Tree and parents as written in the commit object itself, which grafts do not rewrite."""
    header = _git(repo, 'cat-file', 'commit', sha).split('\n\n', 1)[0].split('\n')
    trees = [line[5:] for line in header if line.startswith('tree ')]
    d.require(len(trees) == 1 and d.oid(trees[0]), 'ADOPTION_CHAIN_MISMATCH')
    return trees[0], [line[7:] for line in header if line.startswith('parent ')]


def _changed_entries(repo, before, after, allowed):
    """Every entry one commit changes, both sides of a rename included, held to scope and regular files."""
    fields = _git(repo, 'diff-tree', '-r', '--no-renames', '--ignore-submodules=none', '--raw', '-z',
                  before, after).split('\0')[:-1]
    d.require(len(fields) % 2 == 0, 'ADOPTION_CHAIN_MISMATCH')
    entries = []
    for meta, path in zip(fields[::2], fields[1::2]):
        old, new = meta[1:].split(' ')[:2]
        d.require(old in REGULAR_MODES and new in REGULAR_MODES, 'ADOPTION_ENTRY_UNSUPPORTED')
        d.require(d.relative(path), 'ADOPTION_PATH_UNSUPPORTED')
        d.require(_allowed(path, allowed), 'ADOPTION_PATH_OUTSIDE')
        entries.append(dict(path=path, old_mode=old, new_mode=new))
    return sorted(entries, key=lambda row: row['path'])


def _chain(repo, remote, base, candidate, allowed):
    """The single-parent commits from base to candidate, oldest first; Git and GitHub must agree on each."""
    d.require(candidate != base, 'ADOPTION_CHAIN_EMPTY')
    walked, sha = [], candidate
    while sha != base:
        d.require(len(walked) < CHAIN_LIMIT, 'ADOPTION_CHAIN_TOO_LONG')
        tree, parents = _raw_commit(repo, sha)
        d.require(parents, 'ADOPTION_BASE_NOT_REACHED')
        d.require(len(parents) == 1, 'ADOPTION_CHAIN_NOT_LINEAR')
        d.require(remote.commit_object(sha) == dict(tree=tree, parents=parents), 'ADOPTION_CHAIN_MISMATCH')
        walked.append((sha, parents[0], tree))
        sha = parents[0]
    commits, before = [], _raw_commit(repo, base)[0]
    for sha, parent, tree in reversed(walked):
        commits.append(dict(sha=sha, parent=parent, tree=tree,
                            paths=_changed_entries(repo, before, tree, allowed)))
        before = tree
    return commits


def _adoption_target(accepted):
    """What the remote adapter needs, held in memory only. It is not a delivery plan."""
    ref = 'refs/heads/' + accepted['branch']
    return dict(repository=accepted['repository'], expected_branch=accepted['branch'], operations=['pull_request'],
                remote=dict(destination=accepted['repository'] + '.git', expected_ref=ref),
                pull_request=dict(base=accepted['pr_base'], draft=True), required_ci=accepted['required_checks'])


def _hosted_tip(remote, base):
    """The base tip from the hosted API, which local Git configuration cannot redirect."""
    value = remote.api('git/ref/heads/' + urllib.parse.quote(base))
    try:
        d.require(value['ref'] == 'refs/heads/' + base, 'GH_RESPONSE_INVALID')
        sha = value['object']['sha']
    except (KeyError, TypeError):
        raise d.Rejected('GH_RESPONSE_INVALID') from None
    d.require(d.oid(sha), 'REMOTE_BASE_UNKNOWN')
    return sha


def _hosted_base(remote, base, expected=None):
    """The hosted base tip, which Git transport (or the accepted base) must agree with."""
    sha = _hosted_tip(remote, base)
    d.require(sha == (expected or remote.ref(remote.destination, 'refs/heads/' + base)), 'ADOPTION_BASE_MISMATCH')
    return sha


def _hosted_contains(remote, sha, base):
    """True only when the hosted base contains the commit, judged entirely by the hosted API."""
    value = remote.api('compare/' + sha + '...' + _hosted_tip(remote, base))
    d.require(isinstance(value, dict) and d.text(value.get('status')), 'GH_RESPONSE_INVALID')
    return value['status'] in ('ahead', 'identical')


def _local_candidate(repo, branch, candidate):
    d.require(_branch(repo) == branch and _line(repo, 'rev-parse', '--verify', 'HEAD') == candidate,
              'COMMIT_IDENTITY_MISMATCH')
    d.require(not _changed(repo), 'WORKTREE_CHANGED')


def adopt(repo, directory, number, candidate, base, allowed, checks, security_checks, trunk_security_checks=(),
          approver=None, hours=24, clock=time.time):
    """Capture Gate 2 for an existing draft pull request. It accepts from now and authorizes nothing earlier."""
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    d.require(not d.present(directory / 'acceptance.json'), 'GRANT_EXISTS')
    d.require(sys.stdin.isatty(), 'NON_INTERACTIVE_APPROVAL_REQUIRED')
    branch = _branch(repo)
    allowed, checks, security = (sorted(set(v)) for v in (allowed, checks, security_checks))
    trunk = sorted(set(trunk_security_checks))
    d.require(_valid_paths(allowed), 'ADOPTION_PATHS_INVALID')
    d.require(_names_list(checks), 'REQUIRED_CHECKS_MISSING')
    d.require(_names_list(security), 'ADOPTION_SECURITY_REQUIRED')
    if trunk:
        _trunk_names(trunk)
    d.require(d.oid(candidate) and type(number) is int and number > 0 and d.text(base)
              and d.ref('refs/heads/' + base) and base != branch, 'ADOPTION_IDENTITY_INVALID')
    if directory == default_directory(repo, branch):
        _init_default_directory(repo, directory)
    for name in ('acceptance.json', 'closure.jsonl'):
        native._private_journal(repo, str(directory / name))
    d.require(not _mission_files(directory), 'ADOPTION_MISSION_CONFLICT')
    repository = _origin_repository(repo)
    _local_candidate(repo, branch, candidate)
    name = approver or _line(repo, 'config', '--get', 'user.name', global_config=True, ok=(0, 1))
    now = int(clock())
    d.require(type(hours) is int and 0 < hours * 3600 <= m.MAX_LIFETIME, 'GRANT_EXPIRY_INVALID')
    d.require(d.text(name), 'GRANT_INVALID')
    stated = dict(repository=repository, branch=branch, pr_base=base, required_checks=checks)
    target = _adoption_target(stated)
    remote = native.NativeRemote(repo, target, str(directory))
    remote.preflight()
    base_sha = _hosted_base(remote, base)
    commits = _chain(repo, remote, base_sha, candidate, allowed)
    value = dict(
        stated, contract=ADOPTED_CONTRACT, gate='gate2', base_sha=base_sha, candidate_sha=candidate,
        tree=commits[-1]['tree'], pr_number=number, allowed_paths=allowed, commits=commits,
        security_checks=security, provenance=PROVENANCE, operations=list(CLOSURE_OPERATIONS), retire=None,
        expires_at=now + hours * 3600, backend=m.BACKEND, assurance=m.ASSURANCE, approver=name, captured_at=now,
        mission_directory=str(directory), **UNOBSERVED)
    if trunk:
        value['trunk_security_checks'] = trunk
    value['digest'] = d.digest(value)

    def observe():
        # The long chain walk first, so the mutable pull request, base and check facts are the newest ones.
        d.require(_chain(repo, remote, base_sha, candidate, allowed) == commits, 'ADOPTION_CHAIN_MISMATCH')
        _acceptable(remote, target, value, True, security)
        _hosted_base(remote, base, base_sha)

    observe()
    print(json.dumps(value, sort_keys=True, indent=2), file=sys.stderr)
    print('Implementation authority and delivery are NOT_OBSERVED: this record\n'
          'does not show who authorized, performed or delivered this work.\n'
          'This is not Gate 1 and does not authorize any of it after the fact. Allowed paths and check names are your\n'
          'statement now; their completeness is not verified, and path checks say nothing about file content or\n'
          'secrets in history. Review applicable security alerts for this candidate before confirming.\n'
          'Assurance is POLICY_ONLY. This accepts exactly candidate %s (%d commits)\n'
          'from now and authorizes its guarded merge and closure.'
          % (candidate, len(commits)), file=sys.stderr)
    print('Type YES to accept: ', end='', flush=True, file=sys.stderr)
    d.require(sys.stdin.readline().rstrip('\r\n') == 'YES', 'APPROVAL_REQUIRED')
    d.require(_origin_repository(repo) == repository, 'ADOPTION_REPOSITORY_MISMATCH')
    _local_candidate(repo, branch, candidate)
    d.require(not _mission_files(directory), 'ADOPTION_MISSION_CONFLICT')
    observe()
    _record_acceptance(repo, directory, value, now)
    return value


def _adopted_record(value):
    named = ' trunk_security_checks' if 'trunk_security_checks' in value else ''
    d.keys(value, ADOPTED_KEYS + named)
    d.require(value['digest'] == d.digest({k: v for k, v in value.items() if k != 'digest'}), 'GRANT_ALTERED')
    try:
        commits = value['commits']
        for row in commits:
            d.keys(row, 'sha parent tree paths')
            for entry in row['paths']:
                d.keys(entry, 'path old_mode new_mode')
        linked = [value['base_sha']] + [row['sha'] for row in commits]
        valid = (0 < len(commits) <= CHAIN_LIMIT and [row['parent'] for row in commits] == linked[:-1]
                 and linked[-1] == value['candidate_sha'] and commits[-1]['tree'] == value['tree']
                 and all(d.oid(row['sha']) and d.oid(row['tree']) for row in commits)
                 and _valid_paths(value['allowed_paths'])
                 and all(_allowed(e['path'], value['allowed_paths']) and e['old_mode'] in REGULAR_MODES
                         and e['new_mode'] in REGULAR_MODES for row in commits for e in row['paths'])
                 and _names_list(value['required_checks']) and _names_list(value['security_checks'])
                 and (not named or _names_list(value['trunk_security_checks']))
                 and all(d.text(value[k]) for k in ('repository', 'branch', 'pr_base'))
                 and type(value['pr_number']) is int and value['pr_number'] > 0
                 and type(value['expires_at']) is int and value['provenance'] == PROVENANCE
                 and all(value[k] == v for k, v in UNOBSERVED.items())
                 and value['operations'] == CLOSURE_OPERATIONS and value['retire'] is None)
    except (KeyError, TypeError, AttributeError):
        valid = False
    d.require(valid, 'ADOPTION_RECORD_INVALID')


def _acceptance(directory):
    d.require(d.present(directory / 'acceptance.json') and d.present(directory / 'closure.jsonl'),
              'ACCEPTANCE_INCOMPLETE')
    value = _private(directory / 'acceptance.json', 'GRANT_UNSAFE')
    d.require(isinstance(value, dict) and value.get('contract') in (ACCEPTANCE_CONTRACT, ADOPTED_CONTRACT)
              and value.get('gate') == 'gate2', 'GRANT_GATE_MISMATCH')
    if value['contract'] == ADOPTED_CONTRACT:
        _adopted_record(value)
        d.require(value['backend'] == m.BACKEND and value['assurance'] == m.ASSURANCE, 'ASSURANCE_LABEL_UNPROVEN')
        d.require(value['mission_directory'] == str(directory), 'GRANT_RELOCATED')
        return value
    extra = ' reconciliation_digest security_checks' if 'reconciliation_digest' in value or 'security_checks' in value else ''
    named = ' trunk_security_checks' if 'trunk_security_checks' in value else ''
    d.keys(value, ACCEPTANCE_KEYS + extra + named)
    if named:
        _trunk_names(value['trunk_security_checks'])
    if extra:
        security = value['security_checks']
        d.require(isinstance(security, list) and security and all(d.text(name) for name in security)
                  and security == sorted(set(security))
                  and isinstance(value['reconciliation_digest'], str)
                  and re.fullmatch(r'[0-9a-f]{64}', value['reconciliation_digest']), 'IMPORTED_SECURITY_REQUIRED')
    d.require(value['digest'] == d.digest({k: v for k, v in value.items() if k != 'digest'}), 'GRANT_ALTERED')
    d.require(value['backend'] == m.BACKEND and value['assurance'] == m.ASSURANCE, 'ASSURANCE_LABEL_UNPROVEN')
    d.require(value['mission_directory'] == str(directory), 'GRANT_RELOCATED')
    return value


def _durable(directory):
    volatile = {os.path.realpath(p) for p in (tempfile.gettempdir(), '/tmp', '/dev/shm', '/run')}
    real = os.path.realpath(str(directory))
    return not any(real == p or real.startswith(p + os.sep) for p in volatile)


def _retirable(repo, directory, remote, accepted):
    """Every prerequisite must be shown now; anything unreadable retains the branch."""
    candidate, branch = accepted['candidate_sha'], accepted['branch']
    target = accepted['retire']
    d.require(target['ref'] == 'refs/heads/' + branch and target['expected_sha'] == candidate
              and target['no_incident_or_hold_declared'] is True and 'retire' in accepted['operations'],
              'RETIRE_NOT_GRANTED')
    d.require(branch != accepted['pr_base'], 'RETIRE_PROTECTED_BRANCH')
    d.require(remote.ref(remote.destination, remote.ref_name) == candidate, 'RETIRE_TIP_MOVED')
    local = _line(repo, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch, ok=(0, 1))
    d.require(local in ('', candidate), 'RETIRE_LOCAL_COMMITS')
    d.require(remote.contains(candidate, accepted['pr_base']), 'RETIRE_UNMERGED_COMMITS')
    for block in _git(repo, 'worktree', 'list', '--porcelain').split('\n\n'):
        fields = dict(line.partition(' ')[::2] for line in block.splitlines())
        if fields:
            d.require('prunable' not in fields and os.path.isdir(fields.get('worktree', '')), 'RETIRE_WORKTREE_UNKNOWN')
            d.require(fields.get('branch') != 'refs/heads/' + branch, 'RETIRE_BRANCH_CHECKED_OUT')
    d.require(not remote.open_pull_requests(), 'RETIRE_OPEN_PULL_REQUEST')
    d.require(_durable(directory), 'RETIRE_EVIDENCE_NOT_DURABLE')
    d.require(not d.present(directory / 'hold'), 'RETIRE_HOLD')


class Closure:
    def __init__(self, repo, directory, clock=time.time):
        self.repo, self.directory, self.clock = repo, directory, clock
        self.accepted = _acceptance(directory)
        self.adopted = self.accepted['contract'] == ADOPTED_CONTRACT
        gate1, imported = None, False
        if self.adopted:
            d.require(not _mission_files(directory), 'ADOPTION_MISSION_CONFLICT')
            repository = self.accepted['repository']
            d.require(_origin_repository(repo) == repository, 'ADOPTION_REPOSITORY_MISMATCH')
            self.request = _adoption_target(self.accepted)
            self.security = self.accepted['security_checks']
            self.trunk_security = self.accepted.get('trunk_security_checks')
        else:
            gate1, plan = _plan(directory, self.accepted['gate1_sha256'], repo)
            repository, self.request = gate1['repository'], plan['request']
            imported = gate1['operations'] == ['stage', 'commit'] or d.present(directory / RECONCILIATION_FILE)
            if imported:
                reconciled = _validate_imported_reconciliation(directory)
                d.require(self.accepted.get('security_checks'), 'IMPORTED_SECURITY_REQUIRED')
                d.require(self.accepted.get('reconciliation_digest') == d.digest(reconciled)
                          and reconciled['candidate_sha'] == self.accepted['candidate_sha']
                          and reconciled['pr_number'] == self.accepted['pr_number']
                          and reconciled['plan_digest'] == plan['digest'], 'ACCEPTANCE_STALE')
                self.security = self.accepted['security_checks']
                self.trunk_security = self.accepted.get('trunk_security_checks')
            else:
                d.require('reconciliation_digest' not in self.accepted, 'ACCEPTANCE_STALE')
                context = _context(directory, gate1)
                self.security = context.get('security_checks', ())
                self.trunk_security = context.get('trunk_security_checks')
            d.require(self.accepted['repository'] == gate1['repository']
                      and self.accepted['branch'] == gate1['branch']
                      and self.accepted['base_sha'] == gate1['base_sha'], 'ACCEPTANCE_GRANT_MISMATCH')
        self.journal = ClosureJournal(directory / 'closure.jsonl', repository, repo, create=False)
        accepted = self._events('accept')
        if len(accepted) != 1 or accepted[0]['grant_sha256'] != self.accepted['digest']:
            self.journal.close()
            raise d.Rejected('GRANT_ALTERED')
        try:  # an acceptance never carries over to a different delivered candidate
            if not imported and not self.adopted:
                d.require(_sidecar(repo, directory)['binding']['sha'] == self.accepted['candidate_sha']
                          and self.accepted.get('trunk_security_checks') == self.trunk_security, 'ACCEPTANCE_STALE')
        except BaseException:
            self.journal.close()
            raise

    def _events(self, name, step=None):
        return [e for e in self.journal.entries[1:] if e['event'] == name and (step is None or e['step'] == step)]

    def _append(self, event, **fields):
        self.journal.append(event, grant_sha256=self.accepted['digest'], **fields)

    def _done(self, step, value):
        if not self._events('done', step):
            self._append('done', step=step, value=value)

    def step(self, name, observe, guard, mutate):
        """Observe, and mutate once only when no attempt was ever recorded. Nothing is replayed."""
        value = observe()
        if value is not None:
            self._done(name, value)
            return value
        d.require(not self._events('done', name), 'CLOSURE_STATE_REGRESSED')
        d.require(not self._events('begin', name), 'CLOSURE_OUTCOME_UNRESOLVED')
        d.require(self.clock() < self.accepted['expires_at'], 'GRANT_EXPIRED')
        guard()
        d.require(self.clock() < self.accepted['expires_at'], 'GRANT_EXPIRED')  # the guard itself takes time
        self._append('begin', step=name)
        # Last check before dispatch: writing the durable entry takes time too. The recorded attempt stays.
        d.require(self.clock() < self.accepted['expires_at'], 'GRANT_EXPIRED')
        cause = None
        try:
            mutate()
        except d.Rejected as error:
            cause = str(error)  # the command may still have applied; observation decides
        value = observe()
        if value is None:
            if cause and REASON.fullmatch(cause):
                self._append('stop', reason=cause)
            raise d.Rejected('CLOSURE_OUTCOME_UNRESOLVED')
        self._done(name, value)
        return value

    def run(self):
        accepted, request = self.accepted, self.request
        candidate, number = accepted['candidate_sha'], accepted['pr_number']
        remote = native.NativeRemote(self.repo, request, str(self.directory))
        remote.preflight()

        def state():
            value = remote.pr_state(number)
            d.require(value['head'] == candidate, 'REMOTE_HEAD_CHANGED')
            d.require(value['state'] in ('OPEN', 'MERGED'), 'PR_NOT_OPEN')
            return value

        def readied():
            value = state()
            return 'ready' if value['state'] == 'MERGED' or not value['draft'] else None

        def merged():
            value = state()
            if value['state'] != 'MERGED':
                return None
            d.require(d.oid(value['merge_sha']), 'MERGE_IDENTITY_UNKNOWN')
            return value['merge_sha']

        def unchanged():
            if self.adopted:
                d.require(_chain(self.repo, remote, accepted['base_sha'], candidate, accepted['allowed_paths'])
                          == accepted['commits'], 'ADOPTION_CHAIN_MISMATCH')

        def guard(draft):
            unchanged()
            _acceptable(remote, request, accepted, draft, self.security)
            if self.adopted:
                _hosted_base(remote, accepted['pr_base'], accepted['base_sha'])

        provenance = dict(acceptance_contract=ADOPTED_CONTRACT, **UNOBSERVED) if self.adopted else {}
        try:
            unchanged()
            self.step('ready', readied, lambda: guard(True), lambda: remote.mark_ready(number))
            merge = self.step('merge', merged, lambda: guard(False), lambda: remote.merge(number, candidate))
            commit = remote.commit_object(merge)
            d.require(commit['parents'] == [accepted['base_sha'], candidate], 'TRUNK_PARENTS_MISMATCH')
            d.require(commit['tree'] == accepted['tree'], 'TRUNK_TREE_MISMATCH')
            d.require(_hosted_contains(remote, merge, accepted['pr_base']) if self.adopted
                      else remote.contains(merge, accepted['pr_base']), 'TRUNK_MERGE_NOT_ON_BASE')
            security = self.trunk_security or self.security  # candidate names unless the owner named trunk ones
            required = sorted(set(accepted['required_checks']) | set(security))
            checks = (_single_run_checks(remote, merge, required) if self.trunk_security
                      else remote.commit_checks(merge, required))
            _evidence(self.directory, 'trunk', dict(merge_sha=merge, checks=checks, observed_at=int(self.clock())))
            if any(v == 'fail' for v in checks.values()):
                raise d.Rejected('TRUNK_CHECKS_FAILED')
            if any(v != 'pass' for v in checks.values()):
                return dict(provenance, phase='AWAITING_TRUNK_CHECKS', merge_sha=merge, checks=checks, reasons=[],
                            next=command('resume', self.repo, self.directory))
            self._done('trunk_verify', merge)
            receipt = dict(
                contract=LIFECYCLE_CONTRACT, status='CLOSED', repository=accepted['repository'],
                candidate_sha=candidate, tree=accepted['tree'], merge_sha=merge, parents=commit['parents'],
                pull_request=number, trunk_checks=checks, gate1_sha256=accepted.get('gate1_sha256'),
                gate2_sha256=accepted['digest'], approver=accepted['approver'], assurance=accepted['assurance'],
                independent_review='NOT_RUN')
            if self.adopted:  # a distinct status, so a reader expecting a native CLOSED receipt does not accept it
                del receipt['gate1_sha256']
                receipt.update(provenance, status=ADOPTED_STATUS, base_sha=accepted['base_sha'],
                               commits=[row['sha'] for row in accepted['commits']],
                               allowed_paths=accepted['allowed_paths'], required_checks=accepted['required_checks'],
                               security_checks=accepted['security_checks'])
                if self.trunk_security:
                    receipt['trunk_security_checks'] = self.trunk_security
            path, data = self.directory / 'closure-receipt.json', d.canonical(receipt) + b'\n'
            if d.present(path):
                d.require(d.read(path) == data, 'RECEIPT_CONFLICT')
            else:
                _write(path, data)
            self._done('receipt', hashlib.sha256(data).hexdigest())
            retirement = self.retire(remote) if accepted['retire'] else 'NOT_GRANTED'
            _evidence(self.directory, 'closure', dict(receipt=receipt, retirement=retirement))
            return dict(provenance, phase='CLOSED', candidate_sha=candidate, merge_sha=merge, receipt=str(path),
                        retirement=retirement, reasons=[])
        except d.Rejected as error:
            if REASON.fullmatch(str(error)):
                self._append('stop', reason=str(error))
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt):
            with contextlib.suppress(Exception):  # a note for diagnosis; the original failure still surfaces
                self._append('stop', reason='CLOSURE_INTERRUPTED')
            raise

    def retire(self, remote):
        """Closure stands whatever happens here; a failed prerequisite keeps the branch and says why."""
        def gone():
            return 'absent' if remote.ref(remote.destination, remote.ref_name) is None else None

        try:
            self.step('retire', gone,
                      lambda: _retirable(self.repo, self.directory, remote, self.accepted),
                      lambda: remote.delete_ref(self.accepted['candidate_sha']))
        except d.Rejected as error:
            reason = str(error)
            if REASON.fullmatch(reason):
                self._append('stop', reason=reason)
            return 'RETAINED:' + reason
        return 'RETIRED'


def resume(repo, directory, message=None, body='', executor=None):
    repo, directory = d.safe_path(repo), Path(os.path.abspath(str(directory)))
    d.require(directory.is_dir(), 'GRANT_MISSING')
    if executor is not None:
        d.require(d.text(executor), 'USAGE')
        with m.Mission(repo, directory):
            pass  # a declaration is preserved only for a valid mission
        _evidence(directory, 'executor', dict(declared_executor=executor, declared_at=int(time.time())))
    if d.present(directory / 'acceptance.json') or d.present(directory / 'closure.jsonl'):
        d.require(message is None, 'CANDIDATE_ALREADY_ACCEPTED')
        closure = Closure(repo, directory)
        try:
            return closure.run()
        except d.Rejected as error:
            if str(error) in ('REQUIRED_CHECKS_PENDING', 'SECURITY_CHECKS_PENDING'):
                provenance = dict(acceptance_contract=ADOPTED_CONTRACT, **UNOBSERVED) if closure.adopted else {}
                return dict(provenance, phase='AWAITING_CHECKS', reasons=[str(error)],
                            next=command('resume', repo, directory))
            raise
        finally:
            closure.journal.close()
    if d.present(directory / RECONCILIATION_FILE):
        d.require(message is None and not body, 'OPERATION_NOT_GRANTED')
        reconciled = _validate_imported_reconciliation(directory)
        return dict(phase='RECONCILED', candidate_sha=reconciled['candidate_sha'], reasons=[],
                    next=command('accept', repo, directory) + " --security-check 'NAME'")
    return _deliver(repo, directory, message, body)


# ---- bounded waiting ----

def wait(repo, directory, seconds, message=None, body='', executor=None, facts=None, clock=time.monotonic,
         sleep=time.sleep):
    """Stay in the foreground until the grant appears or pending checks settle, at most `seconds`. No daemon.

    Only waiting states are polled. Any refusal or failure ends the wait; nothing is retried."""
    deadline, announced = clock() + seconds, False
    while True:
        if any(d.present(directory / name) for name in ('context.json', 'acceptance.json', RECONCILIATION_FILE)):
            result = resume(repo, directory, message, body, executor)
            message = executor = None
            if result['phase'] not in WAITING or clock() >= deadline:
                return result
        else:
            if not announced:
                announced = True
                print('Waiting for Gate 1 at a trusted terminal:\n  ' + (
                    grant_command(repo, directory, *facts) if facts else command('grant', repo, directory) + ' ...'),
                    file=sys.stderr, flush=True)
            d.require(clock() < deadline, 'GRANT_MISSING')
        sleep(max(0.0, min(POLL_SECONDS, deadline - clock())))


# ---- guided owner invocation and mission preparation ----

def _source_metadata(source):
    origin = _line(source, 'config', '--get', 'remote.origin.url', ok=(0, 1))
    identity = {key: _line(source, 'config', '--get', key, global_config=True, ok=(0, 1))
                for key in ('user.name', 'user.email')}
    d.require(all(d.text(value) for value in identity.values()), 'AUTHOR_IDENTITY_UNKNOWN')
    d.require(bool(origin)
              and re.fullmatch(r'https://github\.com/[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*', origin)
              and not origin.endswith('/.git'), 'NATIVE_DESTINATION_UNSUPPORTED')
    return origin, identity


def _require_external_dir(path, code):
    from .result_template import _require_external, _vs

    d.safe_path(path)
    d.require(d.present(path) and stat.S_ISDIR(path.lstat().st_mode), code)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_external(fd)
    except _vs.Blocked:
        raise d.Rejected(code) from None
    finally:
        os.close(fd)


def _clone_checkout(source, target, start, branch, origin, identity, mismatch_code):
    _git(source, 'clone', '--no-local', '--no-checkout', '--template=', '--', str(source), str(target))
    _git(target, 'remote', 'set-url', 'origin', origin)
    for key, value in identity.items():
        _git(target, 'config', '--local', '--', key, value)
    _git(target, 'switch', '--no-track', '-c', branch, start)
    git_dir = target / '.git'
    d.require(d.present(git_dir) and stat.S_ISDIR(git_dir.lstat().st_mode), 'UNSUPPORTED_GIT_LAYOUT')
    d.require(_line(target, 'rev-parse', '--verify', 'HEAD') == start and not _changed(target), mismatch_code)


def _check_prepare_directory(source, target, directory, is_default):
    d.require(source not in directory.parents and directory != source
              and target not in directory.parents and directory != target, 'JOURNAL_INSIDE_REPOSITORY')
    current = Path(directory.anchor)
    deepest = current
    for part in directory.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        d.require(not stat.S_ISLNK(info.st_mode), 'UNSAFE_PATH')
        d.require(stat.S_ISDIR(info.st_mode), 'NATIVE_PRIVATE_JOURNAL_REQUIRED')
        deepest = current
    _require_external_dir(deepest, 'JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED')
    if d.present(directory):
        info = directory.lstat()
        d.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                  'NATIVE_PRIVATE_JOURNAL_REQUIRED')
    else:
        d.require(is_default, 'NATIVE_PRIVATE_JOURNAL_REQUIRED')


def _verify_existing_baseline(baseline_path, start):
    data = _private(baseline_path, 'PREPARE_BASELINE_UNSAFE')
    d.require(isinstance(data, dict) and data.get('schema') == 'ai-sdlc-lite-baseline/1', 'PREPARE_BASELINE_MISMATCH')
    claimed = data.get('digest')
    body = {key: value for key, value in data.items() if key != 'digest'}
    d.require(isinstance(claimed, str) and d.digest(body) == claimed, 'PREPARE_BASELINE_UNSAFE')
    d.require(data.get('baseline_sha') == start and data.get('baseline_dirty_paths') == []
              and data.get('baseline_dirty_sha256') == {} and data.get('baseline_dirty_state') == {},
              'PREPARE_BASELINE_MISMATCH')
    return data


def _check_mission_binding(target, branch, start, origin, mission_dir):
    """Verify any existing mission metadata in mission_dir matches this exact checkout and mission."""
    repo_url = origin[:-4] if origin.endswith('.git') else origin
    bound, grant_data = False, None
    grant_path = mission_dir / 'grant.json'
    if d.present(grant_path):
        grant_data = _private(grant_path, 'PREPARE_IDENTITY_MISMATCH')
        d.require(isinstance(grant_data, dict) and grant_data.get('repository') == repo_url
                  and grant_data.get('branch') == branch and grant_data.get('base_sha') == start
                  and grant_data.get('mission_directory') == str(mission_dir), 'PREPARE_IDENTITY_MISMATCH')
        bound = True
    context_path = mission_dir / 'context.json'
    if d.present(context_path):
        ctx = _private(context_path, 'PREPARE_IDENTITY_MISMATCH')
        d.require(grant_data is not None and isinstance(ctx, dict)
                  and ctx.get('grant_sha256') == grant_data.get('digest'), 'PREPARE_IDENTITY_MISMATCH')
    for journal_name in ('mission.jsonl', 'closure.jsonl'):
        jpath = mission_dir / journal_name
        if d.present(jpath):
            info = d.safe_path(jpath).lstat()
            d.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                      and info.st_nlink == 1 and not info.st_mode & 0o077, 'PREPARE_IDENTITY_MISMATCH')
            lines = d.read(jpath).decode('utf-8').splitlines()
            d.require(bool(lines), 'PREPARE_IDENTITY_MISMATCH')
            try:
                header = json.loads(lines[0], object_pairs_hook=d.object_pairs)
            except (ValueError, UnicodeError):
                raise d.Rejected('PREPARE_IDENTITY_MISMATCH') from None
            d.require(isinstance(header, dict) and header.get('event') == 'header'
                      and header.get('repository') == repo_url and header.get('root') == str(target),
                      'PREPARE_IDENTITY_MISMATCH')
            bound = True
    return bound


def _capture_staged_baseline(target, mission_dir, start, publish_to=None):
    with tempfile.TemporaryDirectory(prefix='.baseline-', dir=mission_dir) as stage:
        os.chmod(stage, 0o700)
        staged = Path(stage) / 'baseline.json'
        _scope_command('baseline', target, mission_dir, out=staged)
        staged.chmod(0o600)
        data = _verify_existing_baseline(staged, start)
        if publish_to is not None:
            try:
                os.link(staged, publish_to)
            except FileExistsError:
                raise d.Rejected('PREPARE_BASELINE_EXISTS') from None
    if publish_to is not None:
        dir_fd = os.open(mission_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return _verify_existing_baseline(publish_to, start)
    return data


def _check_existing_checkout(source, target, start, branch, origin):
    d.safe_path(target)
    d.require(stat.S_ISDIR(target.lstat().st_mode), 'PREPARE_CHECKOUT_INCOMPATIBLE')
    git_dir = target / '.git'
    d.require(d.present(git_dir) and stat.S_ISDIR(git_dir.lstat().st_mode), 'UNSUPPORTED_GIT_LAYOUT')
    active_ops = ('MERGE_HEAD', 'REBASE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG',
                  'rebase-merge', 'rebase-apply')
    d.require(not any(d.present(git_dir / name) for name in active_ops), 'PREPARE_CHECKOUT_INCOMPATIBLE')
    d.require(not _changed(target), 'PREPARE_CHECKOUT_DIRTY')
    d.require(_line(target, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1)) == origin,
              'PREPARE_IDENTITY_MISMATCH')
    d.require(_branch(target) == branch, 'PREPARE_BRANCH_MISMATCH')
    d.require(_line(target, 'rev-parse', '--verify', 'HEAD') == start, 'PREPARE_BASELINE_MISMATCH')
    identity = {key: _line(target, 'config', '--get', key, global_config=True, ok=(0, 1))
                for key in ('user.name', 'user.email')}
    d.require(all(d.text(value) for value in identity.values()), 'AUTHOR_IDENTITY_UNKNOWN')


def prepare(source, target, branch, start=None, base=None, directory=None, provider=None):
    """Prepare or idempotently verify an isolated ordinary mission checkout and private baseline record."""
    from . import adapters

    source = d.safe_path(source)
    d.require(d.ref('refs/heads/' + branch), 'USAGE')
    if provider is not None:
        d.require(provider in adapters.SUPPORTED_PROFILE_PROVIDERS, 'USAGE')
    actual = _line(source, 'rev-parse', '--verify', 'HEAD')
    if start is None:
        start = actual
    else:
        d.require(d.oid(start), 'USAGE')
        d.require(actual == start, 'PREPARE_BASELINE_MISMATCH')
    d.require(not _changed(source), 'PREPARE_BASELINE_MISMATCH')
    if base is not None:
        d.require(d.ref('refs/heads/' + base) and branch != base, 'USAGE')
    else:
        head = _line(source, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', ok=(0, 1))
        if head.startswith('origin/'):
            base = head[len('origin/'):]
            d.require(branch != base, 'PREPARE_BRANCH_MISMATCH')
    origin, identity = _source_metadata(source)
    raw_target = str(target)
    d.require(raw_target.strip() and '..' not in Path(raw_target).parts and not any(ord(c) < 32 for c in raw_target),
              'UNSAFE_PATH')
    target = Path(os.path.abspath(os.path.expanduser(raw_target)))
    d.require(target != source and target not in source.parents and source not in target.parents,
              'PREPARE_CHECKOUT_UNSAFE')
    _require_external_dir(target.parent, 'PREPARE_CHECKOUT_UNSAFE')

    default = default_directory(target, branch)
    if directory is None:
        mission_dir = default
    else:
        raw_dir = str(directory)
        d.require(raw_dir.strip() and '..' not in Path(raw_dir).parts and not any(ord(c) < 32 for c in raw_dir),
                  'UNSAFE_PATH')
        mission_dir = Path(os.path.abspath(os.path.expanduser(raw_dir)))
    is_default = mission_dir == default
    d.require(is_default or mission_dir.parent != default.parent, 'PREPARE_IDENTITY_MISMATCH')
    _check_prepare_directory(source, target, mission_dir, is_default)
    bound = _check_mission_binding(target, branch, start, origin, mission_dir) if d.present(mission_dir) else False
    baseline_path = mission_dir / 'baseline.json'
    existed = d.present(target)
    if not existed:
        d.require(not d.present(baseline_path), 'PREPARE_BASELINE_EXISTS')
        if provider == 'copilot':
            _, err = adapters._copilot_context(source)
            if err:
                raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                                 else 'COPILOT_CONTEXT_UNAVAILABLE')
        _clone_checkout(source, target, start, branch, origin, identity, 'PREPARE_BASELINE_MISMATCH')
        checkout_state = 'CREATED'
    else:
        _check_existing_checkout(source, target, start, branch, origin)
        checkout_state = 'REUSED'

    context = None
    if provider == 'copilot':
        context, err = adapters._copilot_context(target)
        if err:
            raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                             else 'COPILOT_CONTEXT_UNAVAILABLE')

    if not d.present(mission_dir):
        _init_default_directory(target, mission_dir)
        _check_prepare_directory(source, target, mission_dir, is_default)
    if d.present(baseline_path):
        d.require(is_default or bound, 'PREPARE_IDENTITY_MISMATCH')
        existing = _verify_existing_baseline(baseline_path, start)
        live = _capture_staged_baseline(target, mission_dir, start)
        d.require(existing == live, 'PREPARE_BASELINE_MISMATCH')
        baseline_state = 'REUSED'
    else:
        _capture_staged_baseline(target, mission_dir, start, publish_to=baseline_path)
        baseline_state = 'CREATED'

    tree_sha = _line(target, 'rev-parse', '--verify', 'HEAD^{tree}')
    return dict(
        phase='PREPARED', checkout=str(target), checkout_state=checkout_state, branch=branch, base=base,
        baseline_sha=start, tree_sha=tree_sha, mission_dir=str(mission_dir),
        baseline_record=str(baseline_path), baseline_state=baseline_state, provider=provider,
        context=context, authorization='NONE', reasons=[],
        next=command('grant', target, mission_dir),
    )


def _guided_checkout(source, target, start, branch, base):
    d.require(sys.stdin.isatty(), 'NON_INTERACTIVE_APPROVAL_REQUIRED')
    d.require(d.oid(start) and d.ref('refs/heads/' + branch) and d.ref('refs/heads/' + base)
              and branch != base, 'USAGE')
    actual = _line(source, 'rev-parse', '--verify', 'HEAD')
    d.require(actual == start and not _changed(source), 'GUIDED_BASELINE_MISMATCH')
    origin, identity = _source_metadata(source)
    _require_external_dir(target.parent, 'GUIDED_CHECKOUT_EXISTS_OR_UNSAFE')
    d.require(not d.present(target) and target not in source.parents and source not in target.parents,
              'GUIDED_CHECKOUT_EXISTS_OR_UNSAFE')
    _clone_checkout(source, target, start, branch, origin, identity, 'GUIDED_BASELINE_MISMATCH')


def _scope_command(action, repo, directory, **files):
    # Use the invoking installation's verifier, never an executable from the worker checkout.
    from .cli import VERIFIER

    argv = [sys.executable, '-I', str(VERIFIER), action, '--repo', str(repo)]
    for flag, path in files.items():
        argv += ['--' + flag.replace('_', '-'), str(path)]
    done = subprocess.run(argv, cwd=directory, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=60, check=False)
    d.require(done.returncode == 0, 'GUIDED_' + action.upper() + '_FAILED')


def _verify_guided(repo, directory, gate1, context):
    baseline = _private(directory / 'baseline.json', 'GUIDED_BASELINE_UNSAFE')
    result = directory / 'worker' / 'result.json'
    d.require(d.present(result), 'GUIDED_RESULT_MISSING')
    d.safe_path(result)
    d.require(stat.S_ISREG(result.lstat().st_mode), 'GUIDED_RESULT_UNSAFE')
    d.require(baseline.get('baseline_sha') == gate1['base_sha'], 'GUIDED_BASELINE_MISMATCH')
    declaration = d.load(result)
    d.require(isinstance(declaration, dict) and declaration.get('baseline_sha') == gate1['base_sha']
              and declaration.get('execution_state') == 'complete'
              and declaration.get('allowed_paths') == gate1['allowed_paths']
              and declaration.get('required_verification') == context['verification']
              and all(path in gate1['allowed_paths'] for path in declaration.get('allowed_sensitive_paths', [])),
              'GUIDED_RESULT_SCOPE_MISMATCH')
    _scope_command('verify', repo, directory, result=result, baseline_record=directory / 'baseline.json')


def _codex_config(exe, repo, env):
    '''Read native configuration through stdio only. Never start a thread or model turn.'''
    with subprocess.Popen([exe, 'app-server', '--listen', 'stdio://'], cwd=repo, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
        deadline = time.monotonic() + 15
        pending = bytearray()
        received = 0

        def send(method, params, identity=None):
            request = {'method': method, 'params': params}
            if identity is not None:
                request['id'] = identity
            server.stdin.write((json.dumps(request) + '\n').encode())
            server.stdin.flush()

        def read(identity):
            nonlocal received
            while time.monotonic() < deadline:
                end = pending.find(b'\n')
                if end < 0:
                    ready, _, _ = select.select([server.stdout], [], [], max(0, deadline - time.monotonic()))
                    if not ready:
                        break
                    chunk = os.read(server.stdout.fileno(), 65536)
                    received += len(chunk)
                    if not chunk or received > 1024 * 1024:
                        break
                    pending.extend(chunk)
                    continue
                value = json.loads(pending[:end])
                del pending[:end + 1]
                if isinstance(value, dict) and 'id' not in value and 'method' in value and 'error' not in value:
                    continue
                if (not isinstance(value, dict) or type(value.get('id')) is not int or value['id'] != identity
                        or 'error' in value or not isinstance(value.get('result'), dict)):
                    break
                return value['result']
            raise ValueError('native configuration unavailable')

        try:
            send('initialize', {'clientInfo': {'name': 'kuwaken', 'title': 'KUWAKEN', 'version': '1'},
                                'capabilities': {'experimentalApi': True}}, 0)
            identity = read(0)
            agent = identity.get('userAgent')
            if (not isinstance(agent, str) or not agent.startswith('kuwaken/0.174.0 ')
                    or identity.get('platformOs') != 'linux'):
                raise ValueError('unsupported native Codex version or platform')
            send('initialized', {})
            send('config/read', {'cwd': str(repo), 'includeLayers': False}, 1)
            config = read(1)['config']
            send('configRequirements/read', {}, 2)
            return config, read(2)['requirements']
        finally:
            # The probe owns only this short-lived stdio process.
            if server.poll() is None:
                server.kill()


def _parse_codex_usage(log_path):
    usage = 'UNKNOWN'
    with log_path.open('rb') as log:
        for line in log:
            with contextlib.suppress(ValueError, UnicodeError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get('type') == 'turn.completed':
                    counts = event.get('usage')
                    fields = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                              'output_tokens', 'reasoning_output_tokens')
                    if isinstance(counts, dict):
                        sample = {name: counts[name] for name in fields if name in counts}
                        if (all(name in sample for name in ('input_tokens', 'cached_input_tokens', 'output_tokens'))
                                and all(type(n) is int and n >= 0 for n in sample.values()) and any(sample.values())):
                            usage = sample
    return usage


def _parse_copilot_observations(log_path, usage_path, usage_before):
    from .cli import _verify_usage_artifact

    denials = 0
    with log_path.open('rb') as log:
        for line in log:
            with contextlib.suppress(ValueError, UnicodeError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get('type') == 'tool.execution_complete':
                    err = event.get('data', {}).get('error')
                    if isinstance(err, dict) and err.get('code') == 'denied':
                        denials += 1
    status = _verify_usage_artifact(usage_path, usage_before)
    usage = 'UNKNOWN'
    if status.startswith('OBSERVED '):
        payload = d.load(Path(usage_path))
        sample = {'dollar_cost': 'UNKNOWN'}
        for key in ('totalUserRequests', 'totalPremiumRequestCost', 'totalNanoAiu', 'totalApiDurationMs'):
            if key in payload and type(payload[key]) is int and payload[key] >= 0:
                sample[key] = payload[key]
        if isinstance(payload.get('tokenDetails'), dict):
            sample['tokenDetails'] = payload['tokenDetails']
        if len(sample) > 1:
            usage = sample
    return usage, status, denials


_SHELL_OPERATORS = frozenset((';', '&', '&&', '|', '||', '<', '>', '>>', '(', ')'))
_DISALLOWED_VERIFY_SHELLS = frozenset(('sh', 'bash', 'dash', 'zsh', 'fish', 'ksh', 'csh', 'tcsh'))
_VERIFY_ENV_ALLOWLIST = ('HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'TMPDIR', 'TERM')


def _parse_verify_commands(commands):
    d.require(isinstance(commands, list) and bool(commands), 'GUIDED_VERIFY_COMMAND_UNSAFE')
    parsed = []
    for raw in commands:
        d.require(isinstance(raw, str) and d.text(raw), 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require('`' not in raw and '$(' not in raw, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        try:
            lexer = shlex.shlex(raw, posix=True, punctuation_chars=';&|<>()')
            lexer.whitespace_split = True
            tokens = list(lexer)
            argv = shlex.split(raw, posix=True)
        except ValueError:
            raise d.Rejected('GUIDED_VERIFY_COMMAND_UNSAFE') from None
        d.require(bool(argv) and tokens == argv, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require(not any(tok in _SHELL_OPERATORS for tok in tokens), 'GUIDED_VERIFY_COMMAND_UNSAFE')
        d.require(os.path.basename(argv[0]) not in _DISALLOWED_VERIFY_SHELLS, 'GUIDED_VERIFY_COMMAND_UNSAFE')
        parsed.append((raw, argv))
    return parsed


def _path_overlaps(candidate, *roots):
    cand_real = Path(os.path.realpath(str(candidate)))
    for root in roots:
        root_real = Path(os.path.realpath(str(root)))
        if (candidate == root or root in candidate.parents or candidate in root.parents
                or cand_real == root_real or root_real in cand_real.parents or cand_real in root_real.parents):
            return True
    return False


def _is_trusted_executable_mode(st):
    """Reject world-writable paths; accept group-writable only when st_gid is a verified single-user primary group."""
    if (st.st_mode & 0o002) != 0:
        return False
    if (st.st_mode & 0o020) == 0:
        return True
    if not hasattr(os, 'geteuid'):
        return False
    euid = os.geteuid()
    if st.st_uid != euid:
        return False
    try:
        import grp
        import pwd
    except ImportError:
        return False
    try:
        me = pwd.getpwuid(euid)
        if st.st_gid != me.pw_gid:
            return False
        group = grp.getgrgid(st.st_gid)
        all_users = pwd.getpwall()
    except (KeyError, OSError):
        return False
    allowed_names = {me.pw_name, 'root'}
    if any(member not in allowed_names for member in group.gr_mem):
        return False
    if any(entry.pw_gid == st.st_gid and entry.pw_uid not in (euid, 0) for entry in all_users):
        return False
    return True


def _trusted_launch_path(repo, mission_dir, raw_path=None):
    source = os.environ.get('PATH', '') if raw_path is None else raw_path
    kept, seen = [], set()
    for entry in source.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        p = Path(os.path.abspath(entry))
        try:
            real_p = Path(os.path.realpath(str(p)))
            st = real_p.stat()
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or not _is_trusted_executable_mode(st):
            continue
        if _path_overlaps(p, repo, mission_dir) or _path_overlaps(real_p, repo, mission_dir):
            continue
        text = str(p)
        if text not in seen:
            seen.add(text)
            kept.append(text)
    if not kept:
        for fallback in ('/usr/bin', '/bin'):
            try:
                st = Path(os.path.realpath(fallback)).stat()
                if stat.S_ISDIR(st.st_mode) and _is_trusted_executable_mode(st):
                    kept.append(fallback)
            except OSError:
                pass
    return os.pathsep.join(kept)


def _sanitized_verify_env(trusted_path, base_env=None, git_mode=False):
    source = os.environ if base_env is None else base_env
    env = {key: source[key] for key in _VERIFY_ENV_ALLOWLIST if key in source and isinstance(source[key], str)}
    env['PATH'] = trusted_path
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    if git_mode:
        env['GIT_CONFIG_NOSYSTEM'] = '1'
        env['GIT_CONFIG_GLOBAL'] = os.devnull
        env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def _resolve_trusted_executable(raw_prog, repo, mission_dir, trusted_path, code='GUIDED_VERIFY_EXECUTABLE_UNSAFE'):
    d.require(isinstance(raw_prog, str) and d.text(raw_prog), code)
    if os.sep in raw_prog or '/' in raw_prog:
        d.require(os.path.isabs(raw_prog), code)
        found = raw_prog
    else:
        found = shutil.which(raw_prog, path=trusted_path)
    d.require(bool(found), code)
    found_path = Path(os.path.abspath(found))
    d.require(not _path_overlaps(found_path, repo, mission_dir), code)
    try:
        canonical = Path(os.path.realpath(str(found_path)))
        found_parent_st = Path(os.path.realpath(str(found_path.parent))).stat()
        canon_parent_st = canonical.parent.stat()
    except OSError:
        raise d.Rejected(code) from None
    d.require(not _path_overlaps(canonical, repo, mission_dir), code)
    d.require(_is_trusted_executable_mode(found_parent_st) and _is_trusted_executable_mode(canon_parent_st), code)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(canonical), flags)
    except OSError:
        raise d.Rejected(code) from None
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        d.require(stat.S_ISREG(st.st_mode) and _is_trusted_executable_mode(st) and os.access(str(canonical), os.X_OK), code)
        digest = hashlib.sha256(stream.read()).hexdigest()
    return dict(exec_path=str(found_path), canonical=str(canonical), sha256=digest, dev=st.st_dev, ino=st.st_ino)


def _verify_executable_identity(spec, repo, mission_dir):
    code = 'GUIDED_VERIFY_EXECUTABLE_TAMPERED'
    d.require(isinstance(spec, dict), code)
    live = _resolve_trusted_executable(spec.get('exec_path', ''), repo, mission_dir, '', code=code)
    d.require(live['canonical'] == spec.get('canonical')
              and live['sha256'] == spec.get('sha256')
              and live['dev'] == spec.get('dev')
              and live['ino'] == spec.get('ino'), code)
    return live['exec_path']


def _verify_runner_state(directory, repo, expected_sha256=None, expected_identity=None,
                         code='GUIDED_VERIFY_RUNNER_UNSAFE'):
    directory = d.safe_path(directory)
    repo = d.safe_path(repo)
    d.require(not _path_overlaps(directory, repo), code)
    d.require(d.present(directory), code)
    dir_st = directory.lstat()
    d.require(stat.S_ISDIR(dir_st.st_mode) and not stat.S_ISLNK(dir_st.st_mode), code)
    if hasattr(os, 'geteuid'):
        d.require(dir_st.st_uid == os.geteuid(), code)
    d.require((dir_st.st_mode & 0o077) == 0, code)
    runner = directory / 'verify-runner'
    fail_code = 'GUIDED_VERIFY_RUNNER_TAMPERED' if expected_sha256 else code
    d.require(d.present(runner), fail_code)
    try:
        file_st = runner.lstat()
    except OSError:
        raise d.Rejected(fail_code) from None
    d.require(stat.S_ISREG(file_st.st_mode) and not stat.S_ISLNK(file_st.st_mode) and file_st.st_nlink == 1, fail_code)
    if hasattr(os, 'geteuid'):
        d.require(file_st.st_uid == os.geteuid(), fail_code)
    # Mode 0500 is defense-in-depth only, not an immutability boundary for same-UID processes.
    d.require((file_st.st_mode & 0o277) == 0 and (file_st.st_mode & 0o100) != 0, fail_code)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(runner), flags)
    except OSError:
        raise d.Rejected(fail_code) from None
    with os.fdopen(fd, 'rb') as stream:
        open_st = os.fstat(stream.fileno())
        d.require(stat.S_ISREG(open_st.st_mode) and (open_st.st_dev, open_st.st_ino) == (file_st.st_dev, file_st.st_ino),
                  fail_code)
        data = stream.read()
    digest = hashlib.sha256(data).hexdigest()
    identity = (file_st.st_dev, file_st.st_ino)
    if expected_sha256 is not None:
        d.require(digest == expected_sha256, 'GUIDED_VERIFY_RUNNER_TAMPERED')
    if expected_identity is not None:
        d.require(identity == expected_identity, 'GUIDED_VERIFY_RUNNER_TAMPERED')
    return runner, digest, identity


def _create_verify_runner(repo, directory, captured, verification):
    parsed = _parse_verify_commands(verification)
    directory = d.safe_path(directory)
    repo = d.safe_path(repo)
    d.require(not _path_overlaps(directory, repo), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    dir_st = directory.lstat()
    d.require(stat.S_ISDIR(dir_st.st_mode) and not stat.S_ISLNK(dir_st.st_mode) and (dir_st.st_mode & 0o077) == 0,
              'GUIDED_VERIFY_RUNNER_UNSAFE')
    if hasattr(os, 'geteuid'):
        d.require(dir_st.st_uid == os.geteuid(), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    runner = directory / 'verify-runner'
    d.require(not d.present(runner), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    trusted_path = _trusted_launch_path(repo, directory)
    d.require(bool(trusted_path), 'GUIDED_VERIFY_EXECUTABLE_UNSAFE')
    interp_spec = _resolve_trusted_executable(sys.executable, repo, directory, trusted_path,
                                              code='GUIDED_VERIFY_RUNNER_UNSAFE')
    interp = interp_spec['canonical']
    d.require(bool(interp) and not any(c.isspace() for c in interp), 'GUIDED_VERIFY_RUNNER_UNSAFE')
    git_spec = _resolve_trusted_executable('git', repo, directory, trusted_path)
    resolved_commands = []
    for raw, argv in parsed:
        exe_spec = _resolve_trusted_executable(argv[0], repo, directory, trusted_path)
        resolved_commands.append((raw, exe_spec, argv[1:]))
    pinned_env = _sanitized_verify_env(trusted_path)
    kuwaken_root = str(Path(__file__).resolve().parents[1])
    script = (
        f'#!{interp} -I\n'
        'import os, sys\n'
        'if len(sys.argv) != 1:\n'
        '    sys.stderr.write("verify-runner: unauthorized arguments rejected\\n")\n'
        '    sys.exit(2)\n'
        f'if os.path.realpath(__file__) != os.path.realpath({str(runner)!r}):\n'
        '    sys.stderr.write("verify-runner: runner path mismatch\\n")\n'
        '    sys.exit(2)\n'
        f'sys.path.insert(0, {kuwaken_root!r})\n'
        'from ai_sdlc import mission_run\n'
        'sys.exit(mission_run.run_verify_runner(\n'
        f'    {str(runner)!r}, {str(directory)!r}, {str(repo)!r},\n'
        f'    {captured["digest"]!r}, {captured["base_sha"]!r}, {captured["branch"]!r},\n'
        f'    {captured["repository"]!r}, {list(verification)!r},\n'
        f'    {git_spec!r}, {resolved_commands!r}, {pinned_env!r},\n'
        '))\n'
    ).encode('utf-8')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(str(runner), flags, 0o500)
    except OSError:
        raise d.Rejected('GUIDED_VERIFY_RUNNER_UNSAFE') from None
    with os.fdopen(fd, 'wb') as stream:
        stream.write(script)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(str(runner), 0o500)
    return _verify_runner_state(directory, repo)


def _pinned_git_line(git_exe, repo, git_env, *args, ok=(0,)):
    done = subprocess.run([git_exe, '-C', str(repo), *args], env=git_env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    d.require(done.returncode in ok, 'GIT_UNAVAILABLE')
    return done.stdout.strip()


def run_verify_runner(expected_runner, expected_mission, expected_repo, expected_grant_sha256,
                      expected_base_sha, expected_branch, expected_repository, expected_verification,
                      git_spec, resolved_commands, pinned_env, clock=time.time):
    """Revalidate live mission authority and execute only the exact launch-pinned Gate-1 verification commands."""
    try:
        mission_dir = Path(expected_mission)
        repo = Path(expected_repo)
        runner_path, _, _ = _verify_runner_state(mission_dir, repo)
        d.require(str(runner_path) == str(expected_runner), 'GUIDED_VERIFY_RUNNER_UNSAFE')
        d.require(isinstance(pinned_env, dict) and isinstance(pinned_env.get('PATH'), str) and bool(pinned_env['PATH']),
                  'GUIDED_VERIFY_RUNNER_UNSAFE')
        # Re-apply explicit allowlist defensively in case of tampered runner arguments.
        clean_env = _sanitized_verify_env(pinned_env['PATH'], base_env=pinned_env, git_mode=False)
        git_env = _sanitized_verify_env(pinned_env['PATH'], base_env=pinned_env, git_mode=True)
        git_exe = _verify_executable_identity(git_spec, repo, mission_dir)
        with m.Mission(repo, mission_dir, clock=clock) as held:
            held._live()
            grant_live = held.grant
            d.require(grant_live['digest'] == expected_grant_sha256
                      and grant_live['base_sha'] == expected_base_sha
                      and grant_live['branch'] == expected_branch
                      and grant_live['repository'] == expected_repository, 'GRANT_BINDING_CHANGED')
            context = _context(mission_dir, grant_live)
        branch = _pinned_git_line(git_exe, repo, git_env, 'symbolic-ref', '--quiet', '--short', 'HEAD', ok=(0, 1))
        head = _pinned_git_line(git_exe, repo, git_env, 'rev-parse', '--verify', 'HEAD')
        d.require(branch == expected_branch and head == expected_base_sha, 'GRANT_BINDING_CHANGED')
        origin = _pinned_git_line(git_exe, repo, git_env, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1))
        repo_url = origin[:-4] if origin.endswith('.git') else origin
        d.require(repo_url == expected_repository, 'GRANT_REPOSITORY_MISMATCH')
        d.require(_private(mission_dir / 'baseline.json', 'GUIDED_BASELINE_UNSAFE').get('baseline_sha')
                  == expected_base_sha, 'GUIDED_BASELINE_MISMATCH')
        d.require(context.get('verification') == list(expected_verification), 'MISSION_CONTEXT_MISMATCH')
        parsed = _parse_verify_commands(context['verification'])
        d.require(isinstance(resolved_commands, list) and len(resolved_commands) == len(parsed),
                  'GUIDED_VERIFY_RUNNER_TAMPERED')
        plan = []
        for (raw, argv), item in zip(parsed, resolved_commands):
            d.require(isinstance(item, (list, tuple)) and len(item) == 3, 'GUIDED_VERIFY_RUNNER_TAMPERED')
            item_raw, exe_spec, item_args = item
            d.require(item_raw == raw and list(item_args) == argv[1:], 'GUIDED_VERIFY_RUNNER_TAMPERED')
            verified_exe = _verify_executable_identity(exe_spec, repo, mission_dir)
            plan.append((raw, [verified_exe, *argv[1:]]))
    except (d.Rejected, OSError) as error:
        sys.stderr.write('verify-runner: blocked (%s)\n' % error)
        return 2
    for raw, argv in plan:
        sys.stdout.write('$ %s\n' % raw)
        sys.stdout.flush()
        try:
            done = subprocess.run(argv, cwd=str(repo), env=clean_env, stdin=subprocess.DEVNULL, shell=False)
        except FileNotFoundError:
            sys.stderr.write('verify-runner: authorized executable not found\n')
            return 127
        if done.returncode != 0:
            return done.returncode
    return 0


def _run_guided_worker(repo, directory, captured, executable, verification, provider='codex'):
    from . import adapters
    from .cli import _native_invocation, _resolve_profile, _usage_fingerprint

    d.require(provider in adapters.SUPPORTED_PROFILE_PROVIDERS, 'USAGE')
    baseline, worker = directory / 'baseline.json', directory / 'worker'
    d.require(not d.present(worker), 'GUIDED_WORKER_ALREADY_RAN')
    if provider == 'copilot':
        d.require(_private(baseline, 'GUIDED_BASELINE_UNSAFE').get('baseline_sha') == captured['base_sha'],
                  'GUIDED_BASELINE_MISMATCH')
    worker.mkdir(mode=0o700)
    objective = captured['mission'].split(GUIDED_BINDING, 1)[0]
    prompt = (
        f'Implement this authorized mission: {objective}\n'
        f'Allowed paths: {json.dumps(captured["allowed_paths"])}. Baseline: {baseline}. '
        f'The owner handles all Git/GitHub delivery and gates. Do not commit, push, accept, launch '
        f'another worker, or call mission resume. Run these authorized checks on the final edits: '
        f'{json.dumps(verification)}. Save check output in {worker / "verification.log"} and use this exact '
        f'required_verification list in {worker / "result.json"} under RESULT_CONTRACT.md. '
        'Use the exact allowed paths above. Finish only after verification.'
    )
    runner_sha256, runner_identity = None, None
    if provider == 'codex':
        flags = ['--repo', str(repo), '--mission', str(directory), '--mode', 'implement', '--evidence', str(worker)]
        profile, _, _, meta, error = _resolve_profile('codex', flags, allow_mode_and_format=True)
        d.require(error is None and profile['grant_sha256'] == captured['digest'], error or 'GRANT_BINDING_CHANGED')
        argv, env = _native_invocation('codex', executable, repo, profile, meta[1],
                                       ('exec', '--ephemeral', '--json', prompt))
        log_path, usage_before = worker / 'codex.jsonl', None
    else:
        with m.Mission(repo, directory) as held:
            held._live()
            grant_live = held.grant
            d.require(grant_live['digest'] == captured['digest'], 'GRANT_BINDING_CHANGED')
            d.require(_branch(repo) == grant_live['branch']
                      and _line(repo, 'rev-parse', '--verify', 'HEAD') == grant_live['base_sha'],
                      'GRANT_BINDING_CHANGED')
            origin = _line(repo, 'config', '--local', '--get', 'remote.origin.url', ok=(0, 1))
            repo_url = origin[:-4] if origin.endswith('.git') else origin
            d.require(repo_url == grant_live['repository'], 'GRANT_REPOSITORY_MISMATCH')
        verify_runner, runner_sha256, runner_identity = _create_verify_runner(repo, directory, captured, verification)
        profile, error = adapters.derive_profile(
            provider='copilot', repo=repo, mode='implement', grant=captured,
            evidence_dir=worker, mission_dir=directory, no_auto_update=True, guided_evidence_write=True,
            verify_runner=verify_runner)
        d.require(error is None and profile['grant_sha256'] == captured['digest'], error or 'GRANT_BINDING_CHANGED')
        d.require(not d.present(worker / 'result.json') and not d.present(worker / 'verification.log')
                  and not d.present(Path(profile['usage_file'])), 'GUIDED_STALE_ARTIFACT')
        prompt = (
            f'Implement this authorized mission: {objective}\n'
            f'Allowed paths: {json.dumps(captured["allowed_paths"])}. Baseline: {baseline}. '
            f'The owner handles all Git/GitHub delivery and gates. Do not commit, push, accept, launch '
            f'another worker, or call mission resume. Run this mission-bound verification runner with no arguments '
            f'on the final edits: {verify_runner} (executes authorized checks: {json.dumps(verification)}). '
            f'Save actual check output in {worker / "verification.log"} and use this exact '
            f'required_verification list in {worker / "result.json"} under RESULT_CONTRACT.md with actual exit '
            f'codes (never claim PASS if any check failed or did not run). '
            'Use the exact allowed paths above. Finish only after verification.'
        )
        usage_before = _usage_fingerprint(profile['usage_file'])
        argv, env = _native_invocation('copilot', executable, repo, profile, None,
                                       ('--output-format', 'json', '-p', prompt))
        log_path = worker / 'copilot.jsonl'

    started = time.monotonic()
    with os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as log:
        with subprocess.Popen(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, start_new_session=True) as worker_process:
            try:
                exit_code = worker_process.wait(timeout=MAX_WAIT)
            except (KeyboardInterrupt, subprocess.TimeoutExpired):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(worker_process.pid, signal.SIGKILL)
                exit_code = worker_process.wait()
                _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                          elapsed_ms=int((time.monotonic() - started) * 1000),
                                                          reported_usage='UNKNOWN', native_approval_prompts='UNKNOWN'))
                raise d.Rejected('GUIDED_WORKER_INTERRUPTED') from None
    if provider == 'codex':
        usage = _parse_codex_usage(log_path)
        _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                                  reported_usage=usage, native_approval_prompts='UNKNOWN'))
    else:
        usage, usage_status, denials = _parse_copilot_observations(log_path, profile['usage_file'], usage_before)
        runner_intact = True
        try:
            _verify_runner_state(directory, repo, expected_sha256=runner_sha256, expected_identity=runner_identity)
        except d.Rejected:
            runner_intact = False
        _evidence(directory, 'guided-worker', dict(provider=provider, worker_commands=1, exit_code=exit_code,
                                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                                  reported_usage=usage, usage_artifact=usage_status,
                                                  runtime_denials=denials, native_approval_prompts='UNKNOWN',
                                                  verify_runner_sha256=runner_sha256,
                                                  verify_runner_integrity='INTACT' if runner_intact else 'TAMPERED'))
        d.require(runner_intact, 'GUIDED_VERIFY_RUNNER_TAMPERED')
        d.require(not usage_status.startswith(('STALE', 'INVALID')), 'GUIDED_USAGE_ARTIFACT_INVALID')
    d.require(exit_code == 0, 'GUIDED_WORKER_FAILED')


def _guided(repo, directory, values, seconds):
    from . import adapters

    provider = values.get('--provider', 'codex')
    d.require(provider in adapters.SUPPORTED_PROFILE_PROVIDERS, 'USAGE')
    checks = dict(security_checks=sorted(set(values['--security-check'])),
                  verification=list(dict.fromkeys(values['--verify-command'])))
    if values['--trunk-security-check']:
        checks['trunk_security_checks'] = sorted(set(values['--trunk-security-check']))
    executable = shutil.which(provider)
    d.require(executable is not None, 'CODEX_UNAVAILABLE' if provider == 'codex' else 'COPILOT_UNAVAILABLE')
    if provider == 'copilot':
        parsed_checks = _parse_verify_commands(checks['verification'])
        _, err = adapters._copilot_context(repo)
        if err:
            raise d.Rejected('COPILOT_CONTEXT_INVALID' if 'COPILOT_CONTEXT_INVALID' in err
                             else 'COPILOT_CONTEXT_UNAVAILABLE')
        trusted_path = _trusted_launch_path(repo, directory)
        d.require(bool(trusted_path), 'GUIDED_VERIFY_EXECUTABLE_UNSAFE')
        _resolve_trusted_executable('git', repo, directory, trusted_path)
        for _, argv in parsed_checks:
            _resolve_trusted_executable(argv[0], repo, directory, trusted_path)
    captured, _ = grant(repo, directory, values['--mission-text'], values['--allow'], values['--check'],
                        base=values['--base'], guided_checks=checks)
    _scope_command('baseline', repo, directory, out=directory / 'baseline.json')
    (directory / 'baseline.json').chmod(0o600)
    if provider == 'codex':
        _run_guided_worker(repo, directory, captured, executable, checks['verification'])
    else:
        _run_guided_worker(repo, directory, captured, executable, checks['verification'], provider=provider)
    result = wait(repo, directory, seconds, message=values.get('--message', values['--mission-text']))
    if result['phase'] != 'AWAITING_GATE_2':
        return result
    print(render(result, directory), file=sys.stderr, flush=True)
    accept(repo, directory)
    return wait(repo, directory, seconds)


# ---- terminal summary ----
# It goes to stderr beside the unchanged JSON result. Journal contents are this mission's own declarations, not
# fresh remote observations, and nothing rendered here is read back as authority. Rendering never fails a command.

OUTCOMES = {
    'PREPARED': 'Isolated mission checkout and private baseline prepared. No authority granted.',
    'GATE_1_GRANTED': 'Gate 1 captured for delivery. This is not acceptance.',
    'NEEDS_CANDIDATE': 'Nothing delivered yet; the candidate needs a one-line description.',
    'AWAITING_CI': 'Candidate delivered; required checks are still running.',
    'AWAITING_SECURITY_CHECKS': 'Candidate security checks are still running.',
    'AWAITING_GATE_2': 'Candidate delivered and required checks pass. It is not accepted.',
    'CI_FAILED': 'Candidate delivered; a required check failed.',
    'CI_UNKNOWN': 'Candidate delivered; the state of required checks is unknown.',
    'AWAITING_CHECKS': 'Accepted; closure waits for checks before the next step.',
    'AWAITING_TRUNK_CHECKS': 'Merged; closure waits for trunk checks.',
    'CLOSED': 'Merged, trunk verified and receipt written.',
    'HANDOFF': 'Stopped: this session lacks a capability. Run the next command where it is available.',
    'BLOCKED': 'Stopped by a safety condition. No success is claimed.',
    'UNKNOWN': 'Interrupted or unreadable. Do not repeat any step by hand; resume observes before it acts.',
}
DECISIONS = {
    'PREPARED': 'Gate 1: capture a bounded mission grant before implementation',
    'NEEDS_CANDIDATE': 'none from the owner',
    'AWAITING_GATE_2': 'Gate 2: review the pull request, then accept this exact commit or not',
    'CI_FAILED': 'none yet; correct the candidate if the grant allows another, or stop',
}


def _printable(value):
    """One printable line: journals and results may hold text this process did not write."""
    return ''.join(c if unicodedata.category(c)[0] != 'C' else '?' for c in str(value))


def _entries(path):
    try:
        if not d.present(path):
            return []
        rows = [json.loads(line) for line in d.read(path).decode('utf-8').splitlines()]
        return [row for row in rows if isinstance(row, dict)]
    except Exception:  # an unreadable journal is reported by the command itself
        return []


def _first(entries, event, **match):
    for entry in entries:
        if entry.get('event') == event and all(entry.get(k) == v for k, v in match.items()):
            return entry
    return {}


def _span(start, end):
    if type(start.get('ts')) is int and type(end.get('ts')) is int:
        return '%ds' % (end['ts'] - start['ts'])
    return 'UNKNOWN'


def _lines(result, directory, failure):
    phase = result.get('phase', 'UNKNOWN')
    lines = ['KUWAKEN mission: %s' % phase, 'Outcome:      %s' % OUTCOMES.get(phase, 'UNKNOWN')]
    attempt, delivered, closure = None, [], []
    if directory is not None:
        directory = Path(directory)
        try:
            attempt = m.latest_attempt(directory)
        except Exception:
            attempt = None
        if attempt:
            delivered = _entries(directory / m.journal_name(attempt))
        closure = _entries(directory / 'closure.jsonl')
    observed = ([e for e in delivered if e.get('event') == 'observed'] or [{}])[-1]
    candidate = result.get('candidate_sha') or observed.get('candidate')
    if candidate:
        lines.append('Candidate:    %s (attempt %s)' % (candidate, attempt or 'UNKNOWN'))
    if result.get('receipt'):
        lines.append('Receipt:      %s' % result['receipt'])
    if result.get('security_checks'):
        lines.append('Security:     ' + ', '.join('%s=%s' % item for item in sorted(result['security_checks'].items())))
    if result.get('pull_request'):
        lines.append('Pull request: %s' % result['pull_request'])
    checks = result.get('ci') or observed.get('ci')
    if result.get('checks'):
        checks = 'trunk ' + ', '.join('%s=%s' % item for item in sorted(result['checks'].items()))
    elif result.get('merge_sha') and phase == 'CLOSED':
        checks = 'trunk required checks passed on %s' % result['merge_sha']
    lines.append('Verification: required checks %s; %s' %
                 (checks or 'NOT_OBSERVED', 'scope and supplied local evidence verified'
                  if result.get('scope_verified') else 'local verification is not run or recorded by this command'))
    if closure:
        accepted = d.present(directory / 'acceptance.json') and bool(_first(closure, 'accept'))
        done = [s for s in ClosureJournal.STEPS if _first(closure, 'done', step=s)]
        open_steps = [s for s in ClosureJournal.STEPS if _first(closure, 'begin', step=s) and s not in done]
        lines.append('Acceptance:   %s' % ('persisted' if accepted else 'NOT persisted'))
        lines.append('Closure:      done %s; begun without a recorded outcome %s'
                     % (', '.join(done) or 'none', ', '.join(open_steps) or 'none'))
    if result.get('retirement'):
        kept = result['retirement'].startswith('RETAINED')
        lines.append('Branch:       %s%s' % (result['retirement'], '; closure stands and no action is required'
                                             if kept else ''))
    if result.get('reasons'):
        lines.append('Reasons:      %s' % ', '.join(result['reasons']))
    if failure:
        lines.append('Interrupted:  %s' % failure)
    if result.get('implementation_authority'):
        lines.append('Provenance:   adopted pull request; implementation authority and delivery NOT_OBSERVED')
    lines.append('Limitations:  gates are POLICY_ONLY; no independent authorization, isolation or review')
    grant = _first(delivered, 'grant')
    sealed = _first(delivered, 'sealed')
    passed = _first(delivered, 'observed', ci='CI_PASS')
    accept = _first(closure, 'accept')
    receipt = _first(closure, 'done', step='receipt')
    if sealed:
        lines.append('Latency:      grant to delivery %s; delivery to checks pass %s; acceptance to receipt %s; '
                     'tokens and cost UNKNOWN' % (_span(grant, sealed), _span(sealed, passed), _span(accept, receipt)))
    decision = DECISIONS.get(phase)
    if 'GRANT_MISSING' in result.get('reasons', ()):
        decision = 'Gate 1: grant this mission at a trusted terminal, or not'
    elif 'NO_CHANGES_TO_DELIVER' in result.get('reasons', ()):
        decision = 'Edit authorized paths and verify locally before running mission resume --message'
    lines.append('Decision:     %s' % (decision or 'none'))
    lines.append('Next:         %s' % (result.get('next') or 'none'))
    return lines


def render(result, directory, failure=None):
    try:
        return '\n'.join(_printable(line) if line.startswith('Next:') else _printable(line)[:400]
                         for line in _lines(result, directory, failure))
    except Exception:
        return 'KUWAKEN mission: summary unavailable; the JSON result is authoritative'


# ---- command line ----

def _options(argv, single, repeated=(), switches=()):
    values = {name: [] for name in repeated}
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag in switches and flag not in values:
            values[flag] = True
            index += 1
            continue
        d.require(index + 1 < len(argv) and (flag in repeated or (flag in single and flag not in values)), 'USAGE')
        if flag in repeated:
            values[flag].append(argv[index + 1])
        else:
            values[flag] = argv[index + 1]
        index += 2
    return values


def _count(raw, default, limit):
    if raw is None:
        return default
    d.require(raw.isdigit() and 1 <= int(raw) <= limit, 'USAGE')
    return int(raw)


def _hours(raw, default):
    if raw is None:
        return default
    d.require(raw.isdigit() and 1 <= int(raw) <= m.MAX_LIFETIME // 3600, 'USAGE')
    return int(raw)


def main(argv):
    for name in DROPPED_ENVIRONMENT:
        os.environ.pop(name, None)
    action, repo, directory, failure, facts = argv[0], None, None, None, None
    guided = False
    try:
        if action == 'prepare':
            values = _options(argv[1:], ('--repo', '--checkout', '--branch', '--start-sha', '--base',
                                         '--mission', '--provider'))
            d.require(values.get('--checkout') and values.get('--branch'), 'USAGE')
        elif action == 'grant':
            values = _options(argv[1:], ('--repo', '--mission', '--mission-text', '--base', '--approver', '--hours',
                                         '--attempts'), ('--allow', '--check'))
            d.require('--mission-text' in values and values['--allow'], 'USAGE')
            given = (values.get('--mission-text'), values['--allow'], values['--check'])
            facts = given + (values.get('--attempts'),) if all(given) else None
        elif action == 'reconcile':
            values = _options(argv[1:], ('--repo', '--mission', '--delivery', '--authorization', '--candidate'))
        elif action == 'resume':
            guided = '--guided' in argv[1:]
            if guided:
                values = _options(argv[1:], ('--repo', '--message', '--wait', '--mission-text', '--start-sha',
                                             '--checkout', '--branch', '--base', '--provider'),
                                  ('--allow', '--check', '--security-check', '--trunk-security-check',
                                   '--verify-command'),
                                  ('--guided', '--no-security-checks'))
                d.require(all(values.get(flag) for flag in ('--mission-text', '--start-sha', '--checkout',
                                                            '--branch', '--base', '--allow', '--check',
                                                            '--verify-command')), 'USAGE')
                if '--provider' in values:
                    from . import adapters
                    d.require(values['--provider'] in adapters.SUPPORTED_PROFILE_PROVIDERS, 'USAGE')
                d.require(all(d.text(value) for key in ('--security-check', '--trunk-security-check',
                                                        '--verify-command') for value in values[key]), 'USAGE')
                d.require(bool(values['--security-check']) != bool(values.get('--no-security-checks')), 'USAGE')
                d.require(values['--security-check'] or not values['--trunk-security-check'], 'USAGE')
            else:
                values = _options(argv[1:], ('--repo', '--mission', '--message', '--body', '--executor', '--wait',
                                             '--mission-text', '--attempts'), ('--allow', '--check'))
        else:
            d.require(action == 'accept', 'USAGE')
            values = _options(argv[1:], ('--repo', '--mission', '--approver', '--hours', '--wait', '--pull-request',
                                         '--candidate', '--base'),
                              ('--security-check', '--trunk-security-check', '--allow', '--check'),
                              ('--retire-branch',))
            if '--pull-request' in values:
                d.require(all(values.get(f) for f in ('--candidate', '--base', '--allow', '--check',
                                                      '--security-check'))
                          and '--retire-branch' not in values and values['--pull-request'].isdigit(), 'USAGE')
            else:
                d.require(not any(values.get(f) for f in ('--candidate', '--base', '--allow', '--check')), 'USAGE')
        repo = d.safe_path(values.get('--repo', '.'))
        if action == 'prepare':
            result = prepare(repo, values['--checkout'], values['--branch'], start=values.get('--start-sha'),
                             base=values.get('--base'), directory=values.get('--mission'),
                             provider=values.get('--provider'))
            directory = Path(result['mission_dir'])
        elif guided:
            seconds = _count(values.get('--wait'), 900, MAX_WAIT)
            if values.get('--provider', 'codex') == 'copilot':
                _parse_verify_commands(values['--verify-command'])
            target = Path(values['--checkout']).expanduser().absolute()
            _guided_checkout(repo, target, values['--start-sha'], values['--branch'], values['--base'])
            repo = target
            directory = values.get('--mission')
            if directory is None:
                directory = default_directory(repo, _branch(repo))
            directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
            result = _guided(repo, directory, values, seconds)
        else:
            directory = values.get('--mission')
            if directory is None:
                directory = default_directory(repo, _branch(repo))
            directory = Path(os.path.abspath(os.path.expanduser(str(directory))))
            if action == 'grant':
                captured, directory = grant(repo, directory, values['--mission-text'], values['--allow'], values['--check'],
                                            values.get('--base'), values.get('--approver'), _hours(values.get('--hours'), 72),
                                            attempts=_count(values.get('--attempts'), 1, m.MAX_CANDIDATES))
                result = dict(phase='GATE_1_GRANTED', grant_sha256=captured['digest'], assurance=m.ASSURANCE, reasons=[],
                              next=command('resume', repo, directory) + " --message 'ONE LINE'")
            elif action == 'reconcile':
                result = reconcile_external(repo, directory, values['--delivery'], values['--authorization'],
                                            values['--candidate'])
            elif action == 'resume':
                given = (values.get('--mission-text'), values['--allow'], values['--check'])
                facts = given + (values.get('--attempts'),) if all(given) else None
                arguments = (values.get('--message'), values.get('--body', ''), values.get('--executor'))
                if '--wait' in values:
                    result = wait(repo, directory, _count(values['--wait'], None, MAX_WAIT), *arguments, facts=facts)
                else:
                    result = resume(repo, directory, *arguments)
            else:
                seconds = _count(values.get('--wait'), None, MAX_WAIT)
                if '--pull-request' in values:
                    adopt(repo, directory, int(values['--pull-request']), values['--candidate'], values['--base'],
                          values['--allow'], values['--check'], values['--security-check'],
                          values['--trunk-security-check'], values.get('--approver'), _hours(values.get('--hours'), 24))
                else:
                    accept(repo, directory, '--retire-branch' in values, values.get('--approver'),
                           _hours(values.get('--hours'), 24), security_checks=values['--security-check'],
                           trunk_security_checks=values['--trunk-security-check'])
                result = wait(repo, directory, seconds) if seconds else resume(repo, directory)
        phase = result['phase']
        code = 1 if phase in WAITING else 4 if phase == 'CI_FAILED' else 3 if phase == 'CI_UNKNOWN' \
            else 2 if phase == 'NEEDS_CANDIDATE' else 0
    except d.Rejected as error:
        reason = str(error)
        if reason == 'USAGE':
            print(USAGE, file=sys.stderr)
            return 2
        result = dict(phase='HANDOFF' if reason in HANDOFF else 'BLOCKED', reasons=[reason])
        code = 2
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, KeyboardInterrupt) as error:
        result, code = dict(phase='UNKNOWN', reasons=['MISSION_UNREADABLE_OR_INTERRUPTED']), 3
        failure = type(error).__name__  # the class only: messages may carry untrusted bytes
    if result['phase'] in ('HANDOFF', 'UNKNOWN', 'BLOCKED') and repo is not None and directory is not None:
        if action == 'grant':
            unsafe = {'UNSAFE_PATH', 'JOURNAL_INSIDE_REPOSITORY', 'JOURNAL_OUTSIDE_REPOSITORIES_REQUIRED',
                      'NATIVE_PRIVATE_JOURNAL_REQUIRED'}
            if not (unsafe & set(result['reasons'])) and d.present(directory / 'grant.json'):
                result['next'] = command('resume', repo, directory)
            elif facts:
                target = directory
                if unsafe & set(result['reasons']):
                    with contextlib.suppress(d.Rejected):
                        target = default_directory(repo, _branch(repo))
                result['next'] = grant_command(repo, target, *facts)
        elif action == 'accept' and '--pull-request' in argv and not d.present(directory / 'acceptance.json'):
            pass  # nothing was captured; repeating the adoption needs the owner's full statement again
        elif not guided or d.present(directory / 'context.json'):
            pending_accept = action == 'accept' or guided and result['reasons'] == ['APPROVAL_REQUIRED']
            again = 'accept' if pending_accept and not d.present(directory / 'acceptance.json') else 'resume'
            result['next'] = command(again, repo, directory)
            if guided and again == 'resume' and not d.present(directory / _names(1)[0]):
                result['next'] += ' --message ' + shlex.quote(values.get('--message', values['--mission-text']))
            if facts and result['reasons'] == ['GRANT_MISSING']:
                result['next'] = grant_command(repo, directory, *facts)
    print(render(result, directory, failure), file=sys.stderr, flush=True)
    print(json.dumps(dict(result, contract=LIFECYCLE_CONTRACT), sort_keys=True))
    return code
