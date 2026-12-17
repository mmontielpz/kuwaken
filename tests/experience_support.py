"""Shared fixtures for the Experience tests (no test cases here)."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from kuwaken import experience_events as ev

SHA = 'a' * 64
CLOCK_TIME = '2026-11-18T22:00:00Z'


def clock():
    return CLOCK_TIME


def tool():
    return {'role': 'tool', 'name': 'ai-sdlc-lite'}


def env():
    return {'platform': 'linux', 'lite_version': '2.0.0.dev2', 'python': '3.14'}


def sample(type_name, **overrides):
    """A valid field set (without chain/identity) for each event type."""
    task = {'kind': 'task', 'task_id': 'T1', 'repo_classification': 'synthetic'}
    install = {'kind': 'installation', 'repo_classification': 'synthetic'}
    base = {
        'install.completed': dict(subject=install, actor=tool(), observer=tool(), method='tool-checked-hash',
                                  trust_level='T1', independence='none', evidence=[],
                                  data={'target': 'claude-code', 'result': 'INITIALIZED', 'file_count': 44,
                                        'manifest_sha256': SHA}),
        'install.failed': dict(subject=install, actor=tool(), observer=tool(), method='tool-reported',
                               trust_level='T0', independence='none', evidence=[],
                               data={'target': 'agents', 'reason_code': 'installation_missing', 'partial': False}),
        'task.initialized': dict(subject=task, actor={'role': 'operator'}, observer={'role': 'operator'},
                                 method='operator-recorded', trust_level='T0', independence='none', evidence=[],
                                 data={'skill_target': 'claude-code', 'context_written': True,
                                       'approval': 'PENDING'}),
        'task.approval_changed': dict(subject=task, actor={'role': 'human'}, observer={'role': 'operator'},
                                      method='human-decision-reported', trust_level='T0', independence='none',
                                      evidence=[], data={'from': 'PENDING', 'to': 'APPROVED',
                                                         'task_revision': 'r1'}),
        'verify.completed': dict(subject=task, actor=tool(), observer=tool(), method='tool-observed-git-state',
                                 trust_level='T2', independence='none',
                                 evidence=[{'kind': 'verification-report', 'ref': 'none', 'sha256': SHA}],
                                 data={'status': 'BLOCKED', 'exit_code': 2,
                                       'failure_reason_codes': ['protected_path_modified'],
                                       'modified_path_count': 2, 'report_sha256': SHA, 'registry_version': 1,
                                       'facets': {'baseline': 'operator-supplied-record', 'hash_integrity': 'none',
                                                  'custody': 'unauthenticated', 'independent_execution': 'not-verified',
                                                  'agent_assertions': 'unverified'},
                                       'checks_origin': 'agent-reported'}),
        'check.operator_run': dict(subject=task, actor={'role': 'operator'}, observer={'role': 'operator'},
                                   method='operator-ran', trust_level='T0', independence='same-actor-family',
                                   evidence=[], data={'check_id': 'V-1', 'exit_code': 0, 'outcome': 'pass',
                                                      'tests_total': 3, 'tests_failed': 0}),
        'human.feedback': dict(subject=task, actor={'role': 'human'}, observer={'role': 'operator'},
                               method='human-decision-reported', trust_level='T0', independence='none',
                               evidence=[], data={'decision': 'NEEDS_CHANGES', 'friction': ['docs', 'install']}),
    }[type_name]
    base = dict(base, type=type_name, environment=env())
    base.update(overrides)
    return base


def chain(count, type_name='check.operator_run'):
    """A valid in-memory chain of events (no files)."""
    events, prev = [], None
    for seq in range(1, count + 1):
        event = ev.build_event(sample(type_name), run_id='run-test-1', seq=seq, prev=prev, recorded_at=CLOCK_TIME)
        events.append(event)
        prev = event['event_id']
    return events


def to_bytes(events):
    return b''.join(ev.canonical_json(e) + b'\n' for e in events)


def git_repo(path):
    subprocess.run(['git', 'init', '-q', str(path)], check=True)
    return path


def snapshot(root):
    result = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(current) / name
            info = path.lstat()
            result[path.relative_to(root).as_posix()] = (
                info.st_mode, None if path.is_dir() or path.is_symlink() else path.read_bytes(), info.st_mtime_ns)
    return result


def git_ancestors(path):
    """Return any `.git` entries found at `path` or any ancestor directory."""
    current = Path(path)
    return [str(parent / '.git') for parent in (current, *current.parents) if os.path.lexists(parent / '.git')]


def _has_symlink_component(path):
    current = Path(path)
    return any(parent.is_symlink() for parent in (current, *current.parents))


def journal_tempdir(prefix='ai-sdlc-exp-', candidates=None):
    """Create a TemporaryDirectory under a canonical, symlink-free root with no `.git` ancestor.

    Inspects environment temp vars (`TMPDIR`, `TEMP`, `TMP`), `tempfile.gettempdir()`, and POSIX
    fallback roots (`/tmp`, `/var/tmp`, `/usr/tmp`) unless explicit `candidates` are supplied.
    Fails closed with RuntimeError if no clean writable root exists.
    """
    if candidates is None:
        raw = [
            os.environ.get('TMPDIR'),
            os.environ.get('TEMP'),
            os.environ.get('TMP'),
            tempfile.gettempdir(),
            '/tmp',
            '/var/tmp',
            '/usr/tmp',
        ]
    else:
        raw = list(candidates)
    seen, tried = set(), []
    for item in raw:
        if not item:
            continue
        text = os.fspath(item)
        if not text:
            continue
        try:
            resolved = Path(os.path.realpath(text))
        except OSError:
            tried.append(text)
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        tried.append(key)
        if not resolved.is_dir() or _has_symlink_component(resolved) or git_ancestors(resolved):
            continue
        try:
            temp = tempfile.TemporaryDirectory(prefix=prefix, dir=key)
        except OSError:
            continue
        created = Path(temp.name)
        if _has_symlink_component(created) or git_ancestors(created):
            temp.cleanup()
            continue
        return temp
    raise RuntimeError('no clean temporary root without .git ancestors or symlink components (checked: %s)'
                       % ', '.join(tried or ['<none>']))
