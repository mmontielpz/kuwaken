"""Generate a fail-closed starting template for `ai-sdlc-lite-result/1` (stdlib only, no network)."""

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

from ._root import framework_root

__all__ = ['build_template', 'main']

_SPEC = importlib.util.spec_from_file_location(
    'ai_sdlc_verify_scope',
    framework_root() / 'scripts' / 'verify_scope.py',
)
_vs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_vs)


def _validate_baseline_commit(root, base):
    if not isinstance(base, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', base):
        raise _vs.Blocked('baseline_sha must be a full lowercase hex commit id')
    code, resolved = _vs.git(root, 'rev-parse', '--verify', '--quiet', base + '^{commit}')
    if code != 0 or resolved.decode().strip() != base:
        raise _vs.Blocked('baseline_sha does not resolve to a commit in this repository')
    code, _ = _vs.git(root, 'merge-base', '--is-ancestor', base, 'HEAD')
    if code == 1:
        raise _vs.Blocked('baseline_sha is not an ancestor of HEAD (wrong branch or rewritten history)')
    if code != 0:
        raise _vs.Blocked('cannot determine baseline ancestry')


def _validate_out_path(root, out_arg):
    if not isinstance(out_arg, str) or not out_arg.strip() or '\0' in out_arg:
        raise _vs.Blocked('output path must be a non-empty path')
    raw = Path(out_arg).expanduser()
    if raw.is_symlink():
        raise _vs.Blocked(f'refusing to write through symlink: {out_arg}')
    resolved = raw.resolve()
    if resolved == root or root in resolved.parents:
        raise _vs.Blocked('refusing to write result template inside the repository being inspected')
    if not resolved.parent.is_dir():
        raise _vs.Blocked(f'output parent directory does not exist: {resolved.parent}')
    if resolved.exists():
        raise _vs.Blocked(f'refusing to overwrite existing output file: {resolved}')
    return resolved


def summarize_ignored(paths, limit=8):
    """Deterministic, bounded summary of ignored paths by directory prefix: [(prefix, count), ...] plus the
    number of prefixes that were not listed. Prefix = the first two path segments (a file directly under a
    top-level directory is grouped under that directory, a top-level file under '.')."""
    counts = collections.Counter()
    for path in paths:
        parts = path.split('/')
        counts['/'.join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) == 2 else '.')] += 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ordered[:limit], max(0, len(ordered) - limit)


def _build(repo, baseline_record=None):
    """Return (root, template, omitted_ignored). With a baseline record the verifier reads the ignored-path list
    from that record (the contract copy is optional and only cross-checked), so it is not copied into the
    template; `omitted_ignored` is that list. Without a record the list is the only baseline and stays in the
    template (`omitted_ignored` is None)."""
    root = _vs.repo_root(repo)
    if baseline_record is not None:
        record = _vs.load_sealed(baseline_record, _vs.BASELINE_SCHEMA, 'baseline record')
        _validate_baseline_commit(root, record.get('baseline_sha'))
    else:
        record = _vs.make_baseline(root)
    return _template(root, record, include_ignored=baseline_record is None)


def _template(root, record, *, include_ignored):
    base = record['baseline_sha']
    ignored = _vs.string_list(record, 'baseline_ignored_paths')
    template = {
        'schema': _vs.CONTRACT_SCHEMA,
        'task_id': 'REPLACE-WITH-TASK-ID',
        'baseline_sha': base,
        'baseline_dirty_paths': _vs.string_list(record, 'baseline_dirty_paths'),
        'allowed_paths': ['REPLACE-WITH-ALLOWED-GLOB'],
        'modified_paths': _vs.changes_since(root, base),
        'verification': [],
        'claimed_status': 'BLOCKED',
        'execution_state': 'in_progress',
    }
    if include_ignored:
        template['baseline_ignored_paths'] = ignored
        return root, template, None
    return root, template, ignored


def build_template(repo, baseline_record=None):
    """Build a fail-closed `ai-sdlc-lite-result/1` template from repository state or a baseline record."""
    root, template, _omitted = _build(repo, baseline_record)
    return root, template


def _preparation_path(value):
    path = Path(value).expanduser()
    if not value.strip() or '..' in path.parts or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise _vs.Blocked('unsafe preparation path')
    absolute = path.absolute()
    if absolute == absolute.parent:
        raise _vs.Blocked('unsafe preparation path')
    return absolute


def _require_external(directory):
    """Require an external directory without interpreting Git execution failures."""
    from .initializer import _directory

    current = os.dup(directory)
    try:
        while True:
            names = set(os.listdir(current))
            if len(names & {'HEAD', 'objects', 'refs'}) >= 2:
                raise _vs.Blocked('evidence path is in a Git directory or has incomplete Git metadata')
            if '.git' in names:
                # A filesystem sandbox can supply an empty .git directory as a
                # protected-path marker. Anything else is repository metadata
                # or uncertain. A pointer, symlink or unreadable entry must stop.
                with _directory(current, ('.git',)) as metadata:
                    if os.listdir(metadata):
                        raise _vs.Blocked('evidence path is in a Git worktree or has incomplete Git metadata')
            info = os.fstat(current)
            ancestor = os.open('..', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = ancestor
            info_parent = os.fstat(current)
            if (info.st_dev, info.st_ino) == (info_parent.st_dev, info_parent.st_ino):
                return
    except OSError:
        raise _vs.Blocked('cannot establish that the evidence path is outside Git repositories') from None
    finally:
        os.close(current)


def _operator_record(anchor, source, expected):
    # Read once. The byte pin and the existing canonical seal must bind the same
    # bytes that are parsed; reopening the original path would lose that guarantee.
    from .initializer import _directory, _read

    with _directory(anchor, source.parent.parts[1:]) as parent:
        _require_external(parent)
        data = _read(parent, source.name, _vs.MAX_BASELINE)
    if hashlib.sha256(data).hexdigest() != expected:
        raise _vs.Blocked('operator baseline SHA-256 mismatch')

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise _vs.Blocked('operator baseline contains a duplicate field')
        return fields

    try:
        record = json.loads(data.decode('utf-8'), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise _vs.Blocked('operator baseline is not valid JSON') from None
    if not isinstance(record, dict) or record.get('schema') != _vs.BASELINE_SCHEMA:
        raise _vs.Blocked('operator baseline schema mismatch')
    body = dict(record)
    digest = body.pop('digest', None)
    if not isinstance(digest, str) or digest != _vs.canonical_digest(body):
        raise _vs.Blocked('operator baseline seal mismatch')
    return record, data


def _write_prepared_file(directory, name, data):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _artifact_line(role, path, data):
    display = json.dumps(str(path), ensure_ascii=True).replace('`', r'\u0060')
    return f'- {role} `{display}` · {len(data)} bytes · SHA-256 `{hashlib.sha256(data).hexdigest()}`'


def _prepare(args):
    from . import measurement
    from .initializer import Refused, _directory, _read, _supported

    started = datetime.now(timezone.utc)
    timer = time.monotonic()
    if not _supported() or os.link not in os.supports_dir_fd:
        raise _vs.Blocked('safe evidence preparation is unsupported on this platform')
    root = _vs.repo_root(args.repo)
    destination = _preparation_path(args.prepare_dir)
    if destination == root or root in destination.parents:
        raise _vs.Blocked('preparation directory must be outside Git repositories')
    measurement_draft = measurement.new_record(args.task_id, args.attempt_id, args.classification,
                                               started.isoformat().replace('+00:00', 'Z'))
    try:
        measurement.validate_record(measurement_draft)
    except measurement.MeasurementError as error:
        raise _vs.Blocked(f'invalid measurement draft ({error.code})') from None

    created = False
    anchor = os.open(destination.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with _directory(anchor, destination.parent.parts[1:]) as parent:
            _require_external(parent)
            if args.baseline_record is None:
                record = _vs.make_baseline(root)
                baseline_data = _vs.bounded_text(record, _vs.MAX_BASELINE, 'baseline record').encode('utf-8')
                baseline_path = destination / 'baseline.json'
                provenance = 'Worker-observed local capture. Writable by the capturing account.'
            else:
                baseline_path = _preparation_path(args.baseline_record)
                if root in baseline_path.parents:
                    raise _vs.Blocked('operator baseline must be outside Git repositories')
                record, baseline_data = _operator_record(anchor, baseline_path, args.expected_baseline_sha256)
                provenance = ('Operator-supplied provenance (declared). Expected SHA-256 '
                              f'`{args.expected_baseline_sha256}` matched the bytes read.')

            base = record.get('baseline_sha')
            _validate_baseline_commit(root, base)
            _, template, _ = _template(root, record, include_ignored=False)
            code, head = _vs.git(root, 'rev-parse', 'HEAD')
            if code != 0 or head.decode().strip() != base:
                raise _vs.Blocked('pre-edit baseline no longer matches HEAD')
            template['task_id'] = args.task_id
            measurement_draft['attempt']['start_revision'] = base
            measurement_draft['attempt']['baseline_state'] = 'dirty' if template['baseline_dirty_paths'] else 'clean'
            measurement_draft['provenance']['recorded_by'] = 'tool'
            measurement.validate_record(measurement_draft)
            payloads = {
                'result.json': _vs.bounded_text(template, _vs.MAX_JSON, 'result draft').encode('utf-8'),
                'measurement.json': _vs.bounded_text(measurement_draft, _vs.MAX_JSON, 'measurement draft').encode('utf-8'),
            }
            if args.baseline_record is None:
                payloads = {'baseline.json': baseline_data, **payloads}

            os.mkdir(destination.name, mode=0o700, dir_fd=parent)
            created = True
            with _directory(parent, (destination.name,)) as output:
                for name, data in payloads.items():
                    _write_prepared_file(output, name, data)
                    if _read(output, name, len(data)) != data:
                        raise _vs.Blocked('prepared artifact failed byte readback')
                ended = datetime.now(timezone.utc)
                elapsed = time.monotonic() - timer
                lines = [
                    '# Evidence preparation receipt', '',
                    f'- Task `{args.task_id}`, attempt `{args.attempt_id}`, classification `{args.classification}`.',
                    f'- Observed source revision `{base}`.',
                    f'- Preparation observation through readback {started.isoformat()} to {ended.isoformat()} '
                    f'({elapsed:.3f} s monotonic elapsed). Total mission time UNKNOWN.',
                    f'- Baseline provenance: {provenance}',
                    '- Independent custody and technical enforcement UNKNOWN. Digest checks establish byte identity.',
                    '- Verification NOT RUN. Result draft BLOCKED / in_progress. Owner acceptance PENDING.',
                    '- Unobserved measurements remain UNKNOWN.', '',
                    _artifact_line('Baseline', baseline_path, baseline_data),
                    _artifact_line('Result draft', destination / 'result.json', payloads['result.json']),
                    _artifact_line('Measurement draft', destination / 'measurement.json', payloads['measurement.json']),
                ]
                # Publish only the complete receipt. A killed writer can leave a
                # temporary file; its presence alone never signifies preparation.
                receipt = ('\n'.join(lines) + '\n').encode('utf-8')
                _write_prepared_file(output, '.receipt.pending', receipt)
                os.link('.receipt.pending', 'RECEIPT.md', src_dir_fd=output, dst_dir_fd=output, follow_symlinks=False)
                try:
                    os.unlink('.receipt.pending', dir_fd=output)
                except OSError:
                    # The receipt is already complete. Preserve the extra link.
                    pass
    except (OSError, Refused, _vs.Blocked, KeyboardInterrupt) as error:
        if created:
            raise _vs.Blocked('incomplete preparation; preserve the output and retry in a fresh directory') from None
        if isinstance(error, _vs.Blocked):
            raise
        raise _vs.Blocked('preparation path or input is unavailable; no output created') from None
    finally:
        os.close(anchor)
    path = _vs.safe_display_text(str(destination / 'RECEIPT.md'))
    print(f'Evidence prepared: {path} ({len(receipt)} bytes, SHA-256 {hashlib.sha256(receipt).hexdigest()})')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='ai-sdlc result-template',
        description='Generate a fail-closed ai-sdlc-lite-result/1 starting template outside the repository.',
    )
    parser.add_argument('--repo', required=True, help='path to the target Git repository')
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument('--out', help='NEW output file outside the repository (never overwrites)')
    output.add_argument('--prepare-dir', help='NEW evidence directory outside Git repositories (opt-in)')
    parser.add_argument('--baseline-record', help='optional operator-supplied baseline record from `ai-sdlc baseline`')
    parser.add_argument('--expected-baseline-sha256', help='required byte pin for a supplied baseline in preparation mode')
    for flag in ('--task-id', '--attempt-id', '--classification'):
        parser.add_argument(flag, help='required for --prepare-dir')
    args = parser.parse_args(argv)
    prepare_args = (args.task_id, args.attempt_id, args.classification)
    if args.prepare_dir is not None:
        if not all(prepare_args):
            parser.error('--prepare-dir requires --task-id, --attempt-id and --classification')
        if (args.baseline_record is None and args.expected_baseline_sha256 is not None or
                args.baseline_record is not None and
                not re.fullmatch(r'[0-9a-f]{64}', args.expected_baseline_sha256 or '')):
            parser.error('supply --baseline-record and its lowercase --expected-baseline-sha256 together')
    elif any(value is not None for value in (*prepare_args, args.expected_baseline_sha256)):
        parser.error('preparation options require --prepare-dir')
    try:
        if args.prepare_dir is not None:
            return _prepare(args)
        root, template, omitted = _build(args.repo, args.baseline_record)
        out = _validate_out_path(root, args.out)
        text = _vs.bounded_text(template, _vs.MAX_JSON,
                                'result template (use --baseline-record to keep the ignored list out of it)')
        _vs.write_new(out, text)
    except _vs.Blocked as error:
        sys.stderr.write(f'ai-sdlc result-template: BLOCKED: {error}\n')
        return 2
    except OSError as error:
        sys.stderr.write(f'ai-sdlc result-template: BLOCKED: cannot write --out: {error}\n')
        return 2
    except Exception as error:
        sys.stderr.write(f'ai-sdlc result-template: BLOCKED: unexpected error: {type(error).__name__}: {error}\n')
        return 2
    sys.stdout.write(f'wrote result template to {out}\n')
    if omitted:
        listed, more = summarize_ignored(omitted)
        sys.stdout.write('baseline_ignored_paths not copied: the baseline record lists %d ignored path(s) and `verify '
                         '--baseline-record` reads them from the record\n' % len(omitted))
        sys.stdout.write('ignored paths at baseline: %s%s\n' % (', '.join('%s (%d)' % item for item in listed),
                                                             ' and %d more director%s' % (more, 'y' if more == 1 else 'ies') if more else ''))
        sys.stdout.write('if the task regenerates ignored files (for example build output), declare exactly those '
                         'directories in ignorable_paths (for example "dist/**"); any new ignored file that is not '
                         'declared or allowed is BLOCKED (ignored_path_unapproved)\n')
    return 0
