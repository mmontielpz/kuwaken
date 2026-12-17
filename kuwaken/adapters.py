"""Provider adapter declarations for AI-SDLC Lite (contract ai-sdlc-adapter/1). Standard library only.

A declaration is DATA. It records what repository evidence says about a coding-agent provider; it never runs a
provider, probes a version, reads credentials or provider configuration, or grants authority. This module is
read-only: it writes nothing, uses no network, imports no subprocess machinery and executes nothing found in a
declaration or in the project it describes.

Capability states:
  SUPPORTED      previously observed, with recorded evidence
  NOT_QUALIFIED  documented or configured, but not exercised
  UNKNOWN        insufficient evidence
  UNSUPPORTED    evidence confirms absence

Declarations are untrusted input: duplicate JSON keys, unknown fields, oversized or symlinked files, evidence paths
that leave the project, unsafe Unicode, and any claim of qualification or execution authority are rejected, and
error messages quote untrusted text only in ASCII-escaped form.
"""

import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

from ._root import framework_root

__all__ = ['main', 'ROOT', 'validate_declaration', 'load_vocabulary', 'render_matrix', 'render_matrix_json',
           'derive_profile', 'format_profile_command', 'PROFILE_SCHEMA', 'SUPPORTED_PROFILE_PROVIDERS']

ROOT = framework_root()
SCHEMA_PARTS = ('adapters', 'adapter-contract.schema.json')
SCHEMA_ID = 'ai-sdlc-adapter/1'
REPORT_SCHEMA = 'ai-sdlc-adapter-report/1'
MATRIX_SCHEMA = 'ai-sdlc-adapter-matrix/1'
PROFILE_SCHEMA = 'kuwaken-provider-profile/1'
SUPPORTED_PROFILE_PROVIDERS = ('copilot', 'codex', 'claude', 'agy')
# Providers whose headless guided worker is implemented; the others are interactive launchers only.
GUIDED_PROVIDERS = ('copilot', 'codex')
# Native arguments per mode. Observe uses the provider's own plan mode; implement keeps native prompting.
NATIVE_MODE_ARGS = {
    'claude': {'observe': ('--permission-mode', 'plan'), 'implement': ('--permission-mode', 'manual')},
    'agy': {'observe': ('--mode', 'plan'), 'implement': ()},
}
NATIVE_AUTO_ARGS = {
    'claude': ('--permission-mode', 'auto'),
    'agy': ('--mode', 'auto'),
}
CLAUDE_DENIED = ('Bash(git push:*)', 'Bash(git commit:*)', 'Bash(gh pr:*)')
SKILL_SOURCE = '.agents/skills/kuwaken/SKILL.md'
COPILOT_CONTEXT_FILES = ('AGENTS.md', SKILL_SOURCE)
MAX_BYTES = 65536
MAX_TEXT = 400
MAX_DEPTH = 8
UNSAFE_CATEGORIES = frozenset(('Cc', 'Cf', 'Cs', 'Co', 'Zl', 'Zp', 'Zs'))
VERSION_RE = re.compile(r'^[0-9]+(\.[0-9]+){1,3}$')
USAGE = ('usage: kw adapter <command>\n'
         '  list                                 provider declarations and their state\n'
         '  validate [--config FILE --project DIR]   validate declarations (all three by default)\n'
         '  matrix [--json]                      capability matrix from the declarations\n'
         '  profile --provider copilot|codex|claude|agy [--repo PATH] [--mission DIR] [--evidence DIR]\n'
         '          [--mode observe|implement] [--allow-kuwaken | --scoped-tools] [--format command|json]\n')
LEGEND = ('SUPPORTED = previously observed with recorded evidence; NOT_QUALIFIED = documented or configured, not exercised; '
          'UNKNOWN = insufficient evidence; UNSUPPORTED = evidence confirms absence.')
NOTICE = ('Declarations only: no provider was executed or probed, compatibility with an installed version is not claimed, '
          'and a declaration never authorizes execution.')


# ---- safe text, safe files -------------------------------------------------------------------------------------

def _q(value):
    """Quote untrusted text for messages: ASCII-escaped and truncated, so it can never carry terminal controls."""
    return ascii(str(value)[:60])


def _display_safe(text):
    """True if text may be printed: no control, format, surrogate, private-use, separator or replacement characters
    (the plain ASCII space is allowed)."""
    if not isinstance(text, str):
        return False
    for char in text:
        if char == ' ':
            continue
        if char == '�' or unicodedata.category(char) in UNSAFE_CATEGORIES:
            return False
    return True


def _emit(text):
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode('ascii', 'backslashreplace').decode('ascii'))


def _safe_parts(rel):
    """Split a repository-relative path into plain names, or None if it is absolute, traverses, has globs or is unsafe."""
    if not isinstance(rel, str) or not rel or len(rel) > 240 or not _display_safe(rel):
        return None
    if rel[0] == '/' or '\\' in rel or ':' in rel or any(c in rel for c in '*?[]{}~$'):
        return None
    parts = rel.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    return parts


def _regular_file(root, parts):
    """Absolute path of root/parts if every directory is a real directory and the file is a regular, non-symlink file
    whose resolved location stays inside root; otherwise None."""
    try:
        current = Path(root)
        for part in parts[:-1]:
            current = current / part
            if not stat.S_ISDIR(os.lstat(str(current)).st_mode):
                return None
        target = current / parts[-1]
        if not stat.S_ISREG(os.lstat(str(target)).st_mode):
            return None
        real_root, real_target = os.path.realpath(str(root)), os.path.realpath(str(target))
        if os.path.commonpath([real_root, real_target]) != real_root:
            return None
    except (OSError, ValueError):
        return None
    return target


def _read_limited(path):
    """Bytes of a regular file of at most MAX_BYTES, opened without following a final symlink; else None."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(str(path), flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = os.read(fd, MAX_BYTES + 1)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None
    return data if len(data) <= MAX_BYTES else None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _no_constant(_name):
    raise ValueError('non-finite constant')


def _parse(data):
    """Decode strictly and parse JSON rejecting duplicate keys and NaN/Infinity. Returns (object, error)."""
    try:
        text = data.decode('utf-8')
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, 'not valid JSON (malformed, duplicate keys, non-finite numbers, bad encoding or too deeply nested)'
    if not isinstance(value, dict):
        return None, 'top-level JSON value must be an object'
    return value, None


def _load_inside(root, rel):
    parts = _safe_parts(rel)
    target = _regular_file(root, parts) if parts else None
    data = _read_limited(target) if target else None
    if data is None:
        return None, 'file is missing, not a regular file, symlinked, outside the project or larger than %d bytes' % MAX_BYTES
    return _parse(data)


def _load_config(config, project):
    """Load a declaration given by the user: contained below project (components checked) or a plain outside file."""
    path = Path(os.path.abspath(str(config)))
    root = Path(os.path.abspath(str(project)))
    try:
        rel = path.relative_to(root)
    except ValueError:
        try:
            if not stat.S_ISREG(os.lstat(str(path)).st_mode):
                return None, 'config is not a regular file'
        except OSError:
            return None, 'config file not found'
        data = _read_limited(path)
        if data is None:
            return None, 'config is symlinked, unreadable or larger than %d bytes' % MAX_BYTES
        return _parse(data)
    return _load_inside(root, '/'.join(rel.parts))


def _walk_text(value, label, errors, depth=0):
    """Every key and string anywhere in the declaration must be display-safe and bounded; nesting is bounded."""
    if depth > MAX_DEPTH:
        errors.append('declaration is nested too deeply')
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 80 or not _display_safe(key):
                errors.append('a field name is unsafe or too long: %s' % _q(key))
            else:
                _walk_text(item, label, errors, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _walk_text(item, label, errors, depth + 1)
    elif isinstance(value, str):
        if len(value) > MAX_TEXT or not _display_safe(value):
            errors.append('unsafe or oversized text value: %s' % _q(value))


# ---- vocabulary and validation ----------------------------------------------------------------------------------

def load_vocabulary():
    """(vocabulary, error) from the framework's own schema file (single source of the allowed names)."""
    schema, error = _load_inside(ROOT, '/'.join(SCHEMA_PARTS))
    if error:
        return None, 'adapter contract schema unreadable: ' + error
    vocab = schema.get('x-vocabulary') if schema.get('$id') == SCHEMA_ID else None
    keys = ('providers', 'statuses', 'bases', 'platforms', 'capabilities')
    if not isinstance(vocab, dict) or set(vocab) != set(keys):
        return None, 'adapter contract schema has no valid x-vocabulary'
    for key in keys:
        names = vocab[key]
        if (not isinstance(names, list) or not names or len(set(names)) != len(names)
                or not all(isinstance(n, str) and n and _display_safe(n) and ' ' not in n for n in names)):
            return None, 'adapter contract vocabulary is malformed'
    return vocab, None


def _object(value, label, required, errors):
    if not isinstance(value, dict):
        errors.append('%s must be an object' % label)
        return False
    for key in sorted(k for k in value if k not in required):
        errors.append('%s has an unknown field %s' % (label, _q(key)))
    for key in required:
        if key not in value:
            errors.append('%s is missing field %s' % (label, key))
    return all(key in value for key in required) and set(value) == set(required)


def _text(value, label, errors, limit=MAX_TEXT):
    if not isinstance(value, str) or not value or len(value) > limit or not _display_safe(value):
        errors.append('%s must be non-empty display-safe text of at most %d characters' % (label, limit))
        return False
    return True


def _existing_files(root, refs, label, errors, nonempty=False, maximum=5):
    if not isinstance(refs, list) or len(refs) > maximum or len(set(map(str, refs))) != len(refs):
        errors.append('%s must be a list of at most %d unique paths' % (label, maximum))
        return
    for ref in refs:
        parts = _safe_parts(ref)
        target = _regular_file(root, parts) if parts else None
        if target is None:
            errors.append('%s: %s is not a contained regular file in the project' % (label, _q(ref)))
        elif nonempty and os.lstat(str(target)).st_size == 0:
            errors.append('%s: %s is empty' % (label, _q(ref)))


def _check_capability(root, name, entry, vocab, errors):
    label = 'capability ' + name
    if not _object(entry, label, ('status', 'basis', 'evidence', 'note'), errors):
        return None
    status, basis, evidence = entry['status'], entry['basis'], entry['evidence']
    if status not in vocab['statuses'] or not isinstance(status, str):
        errors.append('%s has an invalid status %s' % (label, _q(status)))
        return None
    if not isinstance(basis, str) or basis not in vocab['bases']:
        errors.append('%s has an invalid basis %s' % (label, _q(basis)))
        return None
    _text(entry['note'], label + ' note', errors, 240)
    _existing_files(root, evidence, label + ' evidence', errors)
    count = len(evidence) if isinstance(evidence, list) else 0
    if status == 'SUPPORTED' and not (basis == 'observed' and count):
        errors.append('%s: SUPPORTED requires basis observed and recorded evidence' % label)
    elif status == 'NOT_QUALIFIED' and not (basis in ('documented', 'configuration') and count):
        errors.append('%s: NOT_QUALIFIED requires basis documented or configuration and recorded evidence' % label)
    elif status == 'UNKNOWN' and (basis != 'none' or count):
        errors.append('%s: UNKNOWN requires basis none and no evidence' % label)
    elif status == 'UNSUPPORTED' and not (basis in ('observed', 'documented') and count):
        errors.append('%s: UNSUPPORTED requires basis observed or documented and recorded evidence' % label)
    return status


def validate_data(data, project_root, vocab):
    """Validate a parsed declaration against the contract. Returns (errors, provider, status_by_capability)."""
    errors = []
    _walk_text(data, 'declaration', errors)
    required = ('schema', 'provider', 'provider_version', 'platforms_observed', 'instruction_files', 'skill',
                'capabilities', 'qualification', 'limitations', 'execution_authorized')
    _object(data, 'declaration', required, errors)
    provider, statuses = None, {}
    if data.get('schema') != SCHEMA_ID:
        errors.append('schema must be %s' % SCHEMA_ID)
    value = data.get('provider')
    if isinstance(value, str) and value in vocab['providers']:
        provider = value
    else:
        errors.append('provider must be one of: ' + ', '.join(vocab['providers']))
    version = data.get('provider_version')
    if _object(version, 'provider_version', ('observed', 'compatibility_claim'), errors):
        observed = version['observed']
        if observed is not None and not (isinstance(observed, str) and VERSION_RE.match(observed)):
            errors.append('provider_version.observed must be null or a numeric version such as 1.2.3')
        if version['compatibility_claim'] != 'none':
            errors.append('provider_version.compatibility_claim must be "none": no compatibility is claimed')
    platforms = data.get('platforms_observed')
    if (not isinstance(platforms, list) or len(set(map(str, platforms))) != len(platforms)
            or not all(isinstance(p, str) and p in vocab['platforms'] for p in platforms)):
        errors.append('platforms_observed must be a list of unique values from: ' + ', '.join(vocab['platforms']))
    instruction_files = data.get('instruction_files')
    _existing_files(project_root, instruction_files, 'instruction_files', errors, nonempty=True)
    skill = data.get('skill')
    if _object(skill, 'skill', ('source_path',), errors):
        if skill['source_path'] != SKILL_SOURCE:
            errors.append('skill.source_path must be %s' % SKILL_SOURCE)
        else:
            _existing_files(project_root, [SKILL_SOURCE], 'skill.source_path', errors, nonempty=True)
    capabilities = data.get('capabilities')
    if isinstance(capabilities, dict):
        for name in sorted(k for k in capabilities if k not in vocab['capabilities']):
            errors.append('unknown capability %s' % _q(name))
        for name in vocab['capabilities']:
            if name not in capabilities:
                errors.append('missing capability %s' % name)
            else:
                status = _check_capability(project_root, name, capabilities[name], vocab, errors)
                if status:
                    statuses[name] = status
    else:
        errors.append('capabilities must be an object')
    if isinstance(instruction_files, list) and 'instruction_file' in statuses:
        declared = statuses['instruction_file'] in ('SUPPORTED', 'NOT_QUALIFIED')
        if bool(instruction_files) != declared:
            errors.append('instruction_files must be non-empty exactly when instruction_file is SUPPORTED or NOT_QUALIFIED')
    qualification = data.get('qualification')
    if _object(qualification, 'qualification', ('smoke', 'deep'), errors):
        if qualification['smoke'] != 'NOT_RUN' or qualification['deep'] != 'NOT_RUN':
            errors.append('qualification.smoke and qualification.deep must be NOT_RUN: a declaration cannot qualify a provider')
    limitations = data.get('limitations')
    if not isinstance(limitations, list) or not 1 <= len(limitations) <= 10:
        errors.append('limitations must be a list of 1 to 10 statements')
    else:
        for item in limitations:
            _text(item, 'a limitation', errors, 300)
    if data.get('execution_authorized') is not False:
        errors.append('execution_authorized must be false: a declaration never authorizes execution')
    return errors, provider, statuses


def _new_report():
    return {'schema': REPORT_SCHEMA, 'provider': None, 'state': 'INVALID', 'execution_authorized': False,
            'provider_executed': False, 'version_probed': False, 'effective_permissions_verified': False,
            'qualification': {'smoke': 'NOT_RUN', 'deep': 'NOT_RUN'}, 'errors': []}


def validate_declaration(config, project=None, vocab=None):
    """Validate one declaration file. Returns (report, data_or_None). Never executes anything."""
    report = _new_report()
    project = ROOT if project is None else project
    if vocab is None:
        vocab, error = load_vocabulary()
        if error:
            report['errors'].append(error)
            return report, None
    data, error = _load_config(config, project)
    if error:
        report['errors'].append('declaration: ' + error)
        return report, None
    errors, provider, statuses = validate_data(data, Path(os.path.abspath(str(project))), vocab)
    report['provider'] = provider
    report['errors'] = errors
    if not errors:
        report['state'] = 'ADAPTER_DECLARATION_VALID'
        report['status_counts'] = {name: sum(1 for s in statuses.values() if s == name) for name in vocab['statuses']}
        return report, data
    return report, None


def default_declaration(provider):
    return 'adapters/agents/%s/provider-adapter.json' % provider


def load_defaults(vocab):
    """Validate the three shipped declarations. Returns {provider: (report, data_or_None)} in vocabulary order."""
    results = {}
    for provider in vocab['providers']:
        report, data = validate_declaration(ROOT / default_declaration(provider), ROOT, vocab)
        if data is not None and report['provider'] != provider:
            report['errors'].append('declaration provider does not match its directory')
            report['state'], data = 'INVALID', None
        results[provider] = (report, data)
    return results


# ---- rendering ---------------------------------------------------------------------------------------------------

def render_matrix(vocab, results):
    columns = vocab['providers']
    rows = [['capability'] + columns]
    for name in vocab['capabilities']:
        rows.append([name] + [results[p][1]['capabilities'][name]['status'] for p in columns])
    rows.append(['observed version'] + [results[p][1]['provider_version']['observed'] or 'none' for p in columns])
    rows.append(['smoke / deep'] + ['%s / %s' % (results[p][1]['qualification']['smoke'],
                                                 results[p][1]['qualification']['deep']) for p in columns])
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ['AI-SDLC Lite provider adapter matrix (ai-sdlc-adapter/1)']
    for row in rows:
        lines.append('  '.join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    lines += ['', LEGEND, NOTICE]
    return '\n'.join(lines) + '\n'


def render_matrix_json(vocab, results):
    providers = {}
    for provider in vocab['providers']:
        data = results[provider][1]
        providers[provider] = {
            'declaration': default_declaration(provider),
            'observed_version': data['provider_version']['observed'],
            'platforms_observed': list(data['platforms_observed']),
            'capabilities': {name: data['capabilities'][name]['status'] for name in vocab['capabilities']},
            'qualification': dict(data['qualification']),
        }
    document = {'schema': MATRIX_SCHEMA, 'statuses': list(vocab['statuses']), 'capabilities': list(vocab['capabilities']),
                'providers': providers, 'execution_authorized': False, 'version_probed': False, 'notice': NOTICE}
    return json.dumps(document, indent=2, ensure_ascii=True) + '\n'


def _counts_text(report):
    counts = report.get('status_counts', {})
    return ' '.join('%s=%d' % (name, counts[name]) for name in counts)


# ---- session-scoped provider profile derivation (pure read-only) -------------------------------------------------

_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_SHELL_SAFE_RE = re.compile(r'^[A-Za-z0-9_./:=+-]+$')


def _shell_quote(value):
    if value and _SHELL_SAFE_RE.fullmatch(value):
        return value
    return "'" + "'\"'\"'".join(value.split("'")) + "'"


def _safe_abs_dir(raw, label):
    if not isinstance(raw, (str, Path)) or not str(raw) or not _display_safe(str(raw)):
        return None, '%s path is unsafe' % label
    path = Path(os.path.abspath(str(raw)))
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            mode = os.lstat(str(current)).st_mode
        except OSError:
            return None, '%s directory does not exist or is unreadable' % label
        if stat.S_ISLNK(mode):
            return None, '%s path traverses a symlink' % label
    if not stat.S_ISDIR(os.lstat(str(path)).st_mode):
        return None, '%s is not a directory' % label
    return path, None


def _safe_abs_file(raw, label):
    if not isinstance(raw, (str, Path)) or not str(raw) or not _display_safe(str(raw)):
        return None, '%s path is unsafe' % label
    path = Path(os.path.abspath(str(raw)))
    parent, err = _safe_abs_dir(path.parent, label + ' parent')
    if err:
        return None, err
    try:
        mode = os.lstat(str(path)).st_mode
    except OSError:
        return None, '%s does not exist or is unreadable' % label
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        return None, '%s must be a regular non-symlink file' % label
    return parent / path.name, None


def _copilot_context(repo_path):
    real_root = os.path.realpath(str(repo_path))
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    paths = []
    for relative in COPILOT_CONTEXT_FILES:
        parts = _safe_parts(relative)
        if parts is None:
            return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s (unsafe relative path)' % relative
        path, err = _safe_abs_file(repo_path.joinpath(*parts), 'Copilot context')
        if err:
            return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s (%s)' % (relative, err)
        try:
            if os.path.commonpath([real_root, os.path.realpath(str(path))]) != real_root:
                return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s (escapes repository)' % relative
        except ValueError:
            return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s (escapes repository)' % relative
        try:
            fd = os.open(str(path), flags)
        except OSError:
            return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s is unreadable' % relative
        try:
            with os.fdopen(fd, 'r', encoding='utf-8') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s must be a regular non-symlink file' % relative
                has_content = False
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    if chunk.strip():
                        has_content = True
                        break
        except UnicodeDecodeError:
            return None, 'COPILOT_CONTEXT_INVALID: %s is not valid UTF-8' % relative
        except OSError:
            return None, 'COPILOT_CONTEXT_UNAVAILABLE: %s is unreadable' % relative
        if not has_content:
            return None, 'COPILOT_CONTEXT_INVALID: %s is empty' % relative
        paths.append(str(path))
    return {
        'availability': 'OBSERVED',
        'paths': paths,
        'native_discovery': 'NOT_QUALIFIED',
        'instruction_consumption': 'NOT_QUALIFIED',
    }, None


def _validate_write_targets(repo_path, allowed_paths, grant_sha256):
    if not isinstance(grant_sha256, str) or not _HEX_RE.fullmatch(grant_sha256):
        return None, 'implement mode requires a verified 64-hex Gate 1 grant_sha256'
    if not allowed_paths:
        return None, 'implement mode requires at least one grant-authorized path'
    write_targets, seen = [], set()
    for rel in sorted(allowed_paths):
        raw_rel = rel[:-1] if isinstance(rel, str) and rel.endswith('/') and len(rel) > 1 else rel
        parts = _safe_parts(raw_rel)
        if parts is None or parts[0] == '.git':
            return None, 'unsafe authorized path %s' % _q(rel)
        cur = repo_path
        for part in parts:
            cur = cur / part
            try:
                if stat.S_ISLNK(os.lstat(str(cur)).st_mode):
                    return None, 'authorized path traverses a symlink: %s' % _q(rel)
            except OSError:
                break
        target = str(repo_path.joinpath(*parts))
        if target not in seen:
            seen.add(target)
            write_targets.append(target)
    return write_targets, None


_CLAUDE_SCOPED_UNSAFE_CHARS = frozenset(' \t,()"\'')


def _claude_scoped_tools(allowed_paths):
    """Build documented Claude Code --allowedTools strictly scoped to read-only inspection, grant paths, and kw check.

    Anchors root-level files with './' so Claude Code's gitignore matcher does not match recursively at any depth,
    rejects delimiter/space characters that would split permission rules, and uses modern 'Bash(kw check *)' syntax.
    """
    tools = ['Read', 'Glob', 'Grep', 'Bash(kw check *)', 'Bash(kw status *)', 'Bash(kw doctor *)']
    for rel in sorted(set(allowed_paths)):
        if any(c in _CLAUDE_SCOPED_UNSAFE_CHARS for c in rel):
            return None, 'authorized path %s contains characters unsupported by --scoped-tools' % _q(rel)
        if rel.endswith('/'):
            pattern = rel + '**'
        elif '/' not in rel:
            pattern = './' + rel
        else:
            pattern = rel
        tools.append('Edit(%s)' % pattern)
        tools.append('Write(%s)' % pattern)
    return tools, None


def _derive_codex_profile(repo_path, mode, allowed_paths, grant_sha256, ev_path, mission_path,
                          allow_kuwaken, no_auto_update, guided_evidence_write, verify_runner, scoped_tools):
    if no_auto_update:
        return None, '--no-auto-update is supported only for Copilot'
    if guided_evidence_write:
        return None, 'guided_evidence_write is supported only for Copilot'
    if verify_runner is not None:
        return None, 'verify_runner is supported only for Copilot'
    if scoped_tools:
        return None, '--scoped-tools is supported only for Claude Code in implement mode'
    return {
        'contract': PROFILE_SCHEMA, 'provider': 'codex', 'mode': mode, 'assurance': 'POLICY_ONLY',
        'grant_sha256': grant_sha256 if mode == 'implement' else None,
        'allow_kuwaken': bool(allow_kuwaken), 'no_auto_update': False, 'repository': str(repo_path),
        'mission_dir': str(mission_path) if mission_path else None,
        'evidence_dir': str(ev_path) if ev_path else None,
        'authorized_paths': sorted(set(allowed_paths)) if mode == 'implement' else [],
        'usage_file': None, 'args': [],
        'limitations': ['native policy is checked at launch; runtime enforcement and usage UNKNOWN'],
    }, None


def _derive_native_mode_profile(provider, repo_path, mode, allowed_paths, grant_sha256, ev_path, mission_path,
                                allow_kuwaken, no_auto_update, guided_evidence_write, verify_runner, scoped_tools,
                                auto):
    if no_auto_update or guided_evidence_write or verify_runner is not None or allow_kuwaken:
        return None, 'unsupported option for %s' % provider
    if scoped_tools and (provider != 'claude' or mode != 'implement'):
        return None, '--scoped-tools is supported only for Claude Code in implement mode'
    if auto and (provider not in NATIVE_AUTO_ARGS or mode != 'implement'):
        return None, '--auto is supported only for Claude Code or AGY in implement mode'
    args = list(NATIVE_AUTO_ARGS[provider]) if auto else list(NATIVE_MODE_ARGS[provider][mode])
    limitations = [
        'assurance is POLICY_ONLY; no global provider configuration is read or modified',
        'the provider applies its own permission prompts and settings; writes are not confined to the grant',
        'KUWAKEN_* environment variables provide session context only and are not security boundaries',
        'API key and GitHub token variables are removed from the child; the effective authentication mode is '
        'not verified by KUWAKEN',
    ]
    if provider == 'claude' and mode == 'implement':
        args += ['--disallowedTools', *CLAUDE_DENIED]
        if scoped_tools:
            scoped_list, err = _claude_scoped_tools(allowed_paths)
            if err:
                return None, err
            args += ['--allowedTools', *scoped_list]
            limitations.append(
                'opt-in --scoped-tools passes documented native --allowedTools scoped to the grant '
                '(POLICY_ONLY; not OS confinement)'
            )
    if ev_path is not None:
        args += ['--add-dir', str(ev_path)]
    return {
        'contract': PROFILE_SCHEMA, 'provider': provider, 'mode': mode, 'assurance': 'POLICY_ONLY',
        'grant_sha256': grant_sha256 if mode == 'implement' else None,
        'allow_kuwaken': False, 'no_auto_update': False, 'scoped_tools': bool(scoped_tools), 'auto': bool(auto),
        'repository': str(repo_path),
        'mission_dir': str(mission_path) if mission_path else None,
        'evidence_dir': str(ev_path) if ev_path else None,
        'authorized_paths': sorted(set(allowed_paths)) if mode == 'implement' else [],
        'usage_file': None, 'args': args,
        'limitations': limitations,
    }, None


def _validate_guided_targets(repo_path, mode, ev_path, mission_path):
    if mode != 'implement' or ev_path is None or mission_path is None or ev_path != mission_path / 'worker':
        return None, 'guided_evidence_write requires implement mode with worker evidence directory'
    if ev_path == repo_path or repo_path in ev_path.parents or ev_path in repo_path.parents:
        return None, 'worker evidence overlaps repository'
    targets = []
    for name in ('result.json', 'verification.log'):
        candidate = ev_path / name
        try:
            if stat.S_ISLNK(os.lstat(str(candidate)).st_mode):
                return None, 'worker %s path is a symlink' % name
        except FileNotFoundError:
            pass
        except OSError:
            return None, 'worker %s path is unreadable' % name
        targets.append(str(candidate))
    return targets, None


def _validate_verify_runner(repo_path, mode, mission_path, verify_runner):
    if mode != 'implement' or mission_path is None:
        return None, 'verify_runner requires implement mode with mission directory'
    if mission_path == repo_path or repo_path in mission_path.parents or mission_path in repo_path.parents:
        return None, 'verify_runner mission directory overlaps repository'
    if not isinstance(verify_runner, (str, Path)) or not str(verify_runner) or not _display_safe(str(verify_runner)):
        return None, 'verify_runner path is unsafe'
    raw_runner = Path(str(verify_runner))
    if not raw_runner.is_absolute() or '..' in raw_runner.parts:
        return None, 'verify_runner must be an absolute path without traversal'
    runner_path, err = _safe_abs_file(raw_runner, 'verify_runner')
    if err:
        return None, err
    if runner_path.parent != mission_path or runner_path.name != 'verify-runner':
        return None, 'verify_runner must be verify-runner directly inside mission directory'
    try:
        dir_st = os.lstat(str(mission_path))
        file_st = os.lstat(str(runner_path))
    except OSError:
        return None, 'verify_runner metadata is unreadable'
    if hasattr(os, 'geteuid'):
        uid = os.geteuid()
        if dir_st.st_uid != uid or file_st.st_uid != uid:
            return None, 'verify_runner and mission directory must be owned by current user'
    if (dir_st.st_mode & 0o077) != 0:
        return None, 'verify_runner mission directory must not be group or other accessible'
    # Mode 0500 is defense-in-depth against accidental mutation, not an immutability boundary.
    if file_st.st_nlink != 1 or (file_st.st_mode & 0o277) != 0 or (file_st.st_mode & 0o100) == 0:
        return None, 'verify_runner must be an owner-only non-writable executable'
    return runner_path, None


def _derive_copilot_profile(repo_path, mode, allowed_paths, grant_sha256, ev_path, mission_path,
                            bin_path, allow_kuwaken, no_auto_update, guided_evidence_write, verify_runner,
                            write_targets, copilot_context, scoped_tools):
    if scoped_tools:
        return None, '--scoped-tools is supported only for Claude Code in implement mode'
    guided_write_targets = []
    if guided_evidence_write:
        guided_write_targets, err = _validate_guided_targets(repo_path, mode, ev_path, mission_path)
        if err:
            return None, err
    verify_runner_path = None
    if verify_runner is not None:
        verify_runner_path, err = _validate_verify_runner(repo_path, mode, mission_path, verify_runner)
        if err:
            return None, err
    args = ['--no-auto-update'] if no_auto_update else []
    for extra_dir in (ev_path, mission_path, bin_path.parent if bin_path is not None else None):
        if extra_dir is not None:
            args += ['--add-dir', str(extra_dir)]
    for rule in ('shell(git status:*)', 'shell(git diff:*)', 'shell(git rev-parse:*)', 'shell(sha256sum:*)'):
        args += ['--allow-tool', rule]
    if bin_path is not None:
        args += ['--allow-tool', 'shell(kw:*)', '--allow-tool', 'shell(%s:*)' % bin_path]
    if verify_runner_path is not None:
        args += ['--allow-tool', 'shell(%s)' % verify_runner_path]
    for target in write_targets + guided_write_targets:
        args += ['--allow-tool', 'write(%s)' % target]
    for deny in ('shell(git push:*)', 'shell(git commit:*)', 'shell(gh pr:*)', 'shell(copilot:*)'):
        args += ['--deny-tool', deny]
    usage_file = None
    if ev_path is not None:
        usage_file = str(ev_path / 'copilot-usage.json')
        args += ['--usage-output-file', usage_file]
    limitations = [
        'assurance is POLICY_ONLY; no global provider configuration is modified',
        'absence of write rules is not strict read-only technical enforcement',
        '--add-dir grants path access (POLICY_ONLY) and is not technical read-only enforcement',
        'KUWAKEN_* environment variables provide session context only and are not security boundaries',
        'interactive folder trust confirmation on a new directory is a native Copilot CLI limitation (not bypassed)',
        'OS sandbox enforcement (--sandbox) is NOT VERIFIED on hosts missing slirp4netns',
        'permission mode changes require starting a new native session; mission state persists across sessions',
        'seamless native authorization remains an outstanding DX requirement; gates stay POLICY_ONLY',
    ]
    if allow_kuwaken:
        limitations.append('opt-in shell(kw:*) and shell(<kw-bin>:*) permit all kw subcommands and are classified POLICY_ONLY')
    if verify_runner_path is not None:
        limitations.append(
            'verify-runner permission (shell(<mission>/verify-runner)) is POLICY_ONLY: mode 0500 is not an immutability '
            'or security boundary for same-UID processes, native shell(<path>) matches by executable name while extra '
            'arguments are rejected by the runner, Python -I isolation and environment allowlisting do not provide OS '
            'sandbox containment, pre-start dynamic-linker variables (such as LD_PRELOAD) and same-UID mutations remain '
            'outside process-level boundaries, and running authorized verification commands executes repository/test '
            'code with host-user filesystem privileges'
        )
    return {
        'contract': PROFILE_SCHEMA,
        'provider': 'copilot',
        'mode': mode,
        'assurance': 'POLICY_ONLY',
        'grant_sha256': grant_sha256 if mode == 'implement' else None,
        'allow_kuwaken': bool(allow_kuwaken),
        'no_auto_update': bool(no_auto_update),
        'repository': str(repo_path),
        'mission_dir': str(mission_path) if mission_path is not None else None,
        'evidence_dir': str(ev_path) if ev_path is not None else None,
        'authorized_paths': sorted(set(allowed_paths)) if mode == 'implement' else [],
        'context': copilot_context,
        'usage_file': usage_file,
        'args': args,
        'limitations': limitations,
    }, None


def derive_profile(provider, repo, mode='observe', allowed_paths=(), grant_sha256=None,
                   evidence_dir=None, kuwaken_bin=None, allow_kuwaken=False, grant=None, mission_dir=None,
                   no_auto_update=False, guided_evidence_write=False, verify_runner=None, scoped_tools=False,
                   auto=False):
    """Derive a deterministic, session-scoped native CLI argument profile without executing anything."""
    if grant is not None and mode == 'implement':
        allowed_paths = grant.get('allowed_paths', ()) if isinstance(grant, dict) else ()
        grant_sha256 = grant.get('digest') if isinstance(grant, dict) else None
    if provider not in SUPPORTED_PROFILE_PROVIDERS:
        return None, 'unsupported provider %s (supported: %s)' % (_q(provider), ', '.join(SUPPORTED_PROFILE_PROVIDERS))
    if mode not in ('observe', 'implement'):
        return None, 'unsupported mode %s (expected observe or implement)' % _q(mode)
    repo_path, err = _safe_abs_dir(repo, 'repository')
    if err:
        return None, err
    ev_path, err = (_safe_abs_dir(evidence_dir, 'evidence') if evidence_dir is not None else (None, None))
    if err:
        return None, err
    mission_path, err = (_safe_abs_dir(mission_dir, 'mission') if mission_dir is not None else (None, None))
    if err:
        return None, err
    bin_path = None
    if allow_kuwaken:
        if not kuwaken_bin:
            return None, '--allow-kuwaken requires a verified kw executable path'
        bin_path, err = _safe_abs_file(kuwaken_bin, 'kw executable')
        if err:
            return None, err
    copilot_context = None
    if provider == 'copilot':
        copilot_context, err = _copilot_context(repo_path)
        if err:
            return None, err
    if auto and provider not in NATIVE_AUTO_ARGS:
        return None, '--auto is supported only for Claude Code or AGY in implement mode'
    write_targets = []
    if mode == 'implement':
        write_targets, err = _validate_write_targets(repo_path, allowed_paths, grant_sha256)
        if err:
            return None, err
    elif grant_sha256 is not None and (not isinstance(grant_sha256, str) or not _HEX_RE.fullmatch(grant_sha256)):
        return None, 'invalid grant_sha256'
    if provider == 'codex':
        return _derive_codex_profile(repo_path, mode, allowed_paths, grant_sha256, ev_path, mission_path,
                                     allow_kuwaken, no_auto_update, guided_evidence_write, verify_runner, scoped_tools)
    if provider in NATIVE_MODE_ARGS:
        return _derive_native_mode_profile(provider, repo_path, mode, allowed_paths, grant_sha256, ev_path,
                                           mission_path, allow_kuwaken, no_auto_update, guided_evidence_write,
                                           verify_runner, scoped_tools, auto)
    return _derive_copilot_profile(repo_path, mode, allowed_paths, grant_sha256, ev_path, mission_path,
                                   bin_path, allow_kuwaken, no_auto_update, guided_evidence_write, verify_runner,
                                   write_targets, copilot_context, scoped_tools)


def codex_policy(profile, config, requirements):
    '''Verify the bounded native policy subset without supplying overrides.'''
    if (not isinstance(config, dict) or requirements is not None
            or config.get('approval_policy') not in ('never', 'on-request')
            or config.get('sandbox_workspace_write') or config.get('sandbox_permissions')
            or config.get('workspace_roots') or config.get('mcp_servers') or config.get('plugins')
            or config.get('apps') or config.get('hooks') or config.get('model_provider') not in (None, 'openai')
            or config.get('approvals_reviewer') not in (None, 'user')):
        return 'native policy is unsupported or indeterminate'
    selected = config.get('default_permissions')
    legacy = config.get('sandbox_mode')
    if profile['mode'] == 'observe':
        if (selected, legacy) not in ((':read-only', None), (None, 'read-only')):
            return 'observe mode requires an effective native read-only policy'
        return None
    definitions = config.get('permissions')
    if (legacy is not None or not isinstance(selected, str) or selected.startswith(':')
            or not isinstance(definitions, dict)):
        return 'implement mode requires an explicit native permission profile'
    policy = definitions.get(selected)
    if not isinstance(policy, dict):
        return 'native permission profile is unavailable'
    policy = {key: value for key, value in policy.items() if value is not None}
    if set(policy) - {'description', 'filesystem', 'network'}:
        return 'native profile inheritance, extra roots or network access are unsupported'
    network = policy.get('network', {})
    if isinstance(network, dict):
        network = {key: value for key, value in network.items() if value is not None}
    if not isinstance(network, dict) or set(network) - {'enabled'} or network.get('enabled', False) is not False:
        return 'native profile network access is unsupported'
    filesystem = policy.get('filesystem')
    if not isinstance(filesystem, dict) or filesystem.get(':minimal') != 'read':
        return 'native filesystem policy is indeterminate'
    filesystem = {key: value for key, value in filesystem.items() if value is not None}
    repo = Path(profile['repository'])
    evidence = Path(profile['evidence_dir']) if profile['evidence_dir'] else None
    mission = Path(profile['mission_dir'])
    if evidence and (evidence == mission or evidence in mission.parents
                     or (mission in evidence.parents and evidence != mission / 'worker')
                     or evidence == repo or repo in evidence.parents or evidence in repo.parents):
        return 'worker evidence overlaps protected mission or repository paths'

    writes = set()
    evidence_writable = False
    allowed = [(repo / entry.rstrip('/'), entry.endswith('/')) for entry in profile['authorized_paths']]
    for raw, access in filesystem.items():
        if raw == ':minimal':
            continue
        if access not in ('write', 'read', 'deny') or not isinstance(raw, str) or not raw.startswith('/'):
            return 'native filesystem policy must use literal absolute paths'
        path = Path(raw)
        if str(path) != raw or any(character in raw for character in '*?[]{}') or '..' in path.parts:
            return 'native filesystem policy must use literal absolute paths'
        try:
            info = path.lstat()
        except (OSError, ValueError):
            return 'native filesystem path cannot be verified'
        if any(part.is_symlink() for part in (path, *path.parents)):
            return 'native filesystem path cannot be verified'
        if access != 'write':
            continue
        if not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
            return 'native writable path cannot be verified'
        if path == evidence and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o077:
            evidence_writable = True
            continue
        if repo not in path.parents or path.relative_to(repo).parts[0] in ('.git', '.codex', '.agents', '.aws'):
            return 'native writable root exceeds the grant'
        if not any((path == target and (directory or stat.S_ISREG(info.st_mode)))
                   or (directory and target in path.parents) for target, directory in allowed):
            return 'native writable root exceeds the grant'
        writes.add(path)
    if evidence and not evidence_writable:
        return 'native policy does not grant the designated private worker evidence path'
    if not writes:
        return 'native policy grants no verifiable repository writes'
    return None


def format_profile_command(executable, profile):
    parts = [_shell_quote(str(executable))] + [_shell_quote(a) for a in profile['args']]
    return ' '.join(parts)


# ---- command line ------------------------------------------------------------------------------------------------

def _usage_error(message=None):
    if message:
        sys.stderr.write('kw adapter: %s\n' % message)
    sys.stderr.write(USAGE)
    return 2


def _cmd_list(vocab):
    results = load_defaults(vocab)
    lines = []
    for provider, (report, data) in results.items():
        version = data['provider_version']['observed'] or 'none' if data else 'n/a'
        lines.append('%s: %s; observed version %s; %s' % (provider, report['state'], version, _counts_text(report) or 'no counts'))
    ok = all(report['state'] == 'ADAPTER_DECLARATION_VALID' for report, _ in results.values())
    lines.append('RESULT: ' + ('VALID' if ok else 'INVALID') + ' (declaration checks only; no provider was executed or probed)')
    _emit('\n'.join(lines) + '\n')
    return 0 if ok else 2


def _cmd_validate(vocab, args):
    config = project = None
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag in ('--config', '--project') and rest:
            value = rest.pop(0)
            if flag == '--config' and config is None:
                config = value
            elif flag == '--project' and project is None:
                project = value
            else:
                return _usage_error('a flag was given twice')
        else:
            return _usage_error('unknown or incomplete argument %s' % _q(flag))
    if (config is None) != (project is None):
        return _usage_error('--config and --project must be given together')
    if config is not None:
        items = [('config', validate_declaration(config, project, vocab)[0])]
    else:
        items = [(provider, report) for provider, (report, _) in load_defaults(vocab).items()]
    lines, ok = [], True
    for name, report in items:
        label = report['provider'] or name
        lines.append('%s: %s%s' % (label, report['state'], (' (' + _counts_text(report) + ')') if report['state'] != 'INVALID' else ''))
        for error in report['errors']:
            lines.append('  error: ' + error)
        ok = ok and report['state'] == 'ADAPTER_DECLARATION_VALID'
    lines.append('RESULT: ' + ('VALID' if ok else 'INVALID') + ' (declaration checks only; no provider was executed or probed; '
                 'execution_authorized stays false)')
    _emit('\n'.join(lines) + '\n')
    return 0 if ok else 2


def _cmd_matrix(vocab, args):
    if args not in ([], ['--json']):
        return _usage_error('matrix accepts only --json')
    results = load_defaults(vocab)
    bad = [p for p, (report, _) in results.items() if report['state'] != 'ADAPTER_DECLARATION_VALID']
    if bad:
        sys.stderr.write('kw adapter: BLOCKED: invalid declaration(s): %s; run "adapter validate" for details.\n' % ', '.join(bad))
        return 2
    _emit(render_matrix_json(vocab, results) if args else render_matrix(vocab, results))
    return 0


def main(argv):
    args = list(argv)
    if not args:
        return _usage_error()
    if args[0] in ('-h', '--help', 'help'):
        sys.stdout.write(USAGE)
        return 0
    command, rest = args[0], args[1:]
    if command not in ('list', 'validate', 'matrix'):
        return _usage_error('unknown command %s' % _q(command))
    if command == 'list' and rest:
        return _usage_error('list takes no arguments')
    vocab, error = load_vocabulary()
    if error:
        sys.stderr.write('kw adapter: BLOCKED: %s\n' % error)
        return 2
    if command == 'list':
        return _cmd_list(vocab)
    if command == 'validate':
        return _cmd_validate(vocab, rest)
    return _cmd_matrix(vocab, rest)
