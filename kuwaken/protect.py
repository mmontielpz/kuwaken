"""Mission protections beside the grant: repository Git programs, declared build artifacts and agent files.

POLICY_ONLY: these detect and refuse; they contain nothing. Global and system Git filters stay trusted, and changes
inside already-ignored files other than agent files are not seen. The contents of excused build output are never read:
a declared, generated file may hold anything, secrets included."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from pathlib import Path

from . import delivery as d

AGENT_CONTRACT = 'kuwaken-agent-files/1'
# Bound into the mission text at Gate 1; it precedes the auto and local-checks markers.
AGENT_BINDING = ' | KUWAKEN agent files SHA256 '
MAX_AGENT_FILES = 5000
MAX_AGENT_BYTES = 8 * 1024 * 1024

_INSTRUCTIONS = frozenset(('agents.md', 'agents.override.md', 'claude.md', 'claude.local.md', 'gemini.md'))
_AGENT_DIRS = frozenset(('.claude', '.agents', '.codex', '.gemini', '.cursor'))
# Never excused as build output, wherever they are: instructions, settings, dependencies and secrets.
_NEVER_DIRS = _AGENT_DIRS | {'.git', '.github', '.githooks', '.vscode', '.ssh', '.aws', 'node_modules'}
_NEVER_NAMES = _INSTRUCTIONS | {'.mcp.json', '.gitignore', '.gitattributes', '.gitmodules', 'security.md',
                                'codeowners', '.npmrc', '.netrc', '.pypirc', '.git-credentials'}
_NEVER_STEMS = frozenset(('credentials', 'secrets'))  # whatever the extension
_NEVER_GLOBS = ('.env*', '*.env', '*.pem', '*.key', '*.p12', '*.pfx', '*.kdbx', 'id_rsa*', 'id_ed25519*',
                '*.db', '*.db-*', '*.sqlite', '*.sqlite-*', '*.sqlite3', '*.sqlite3-*')
# One declared type under one literal folder; anything else with a wildcard is unsupported.
_TYPED = re.compile(r'([^*?\[\]{}]+)/\*\*/\*\.([A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)')


def refuse_repository_programs(repo):
    """Refuse configuration that would make Git run a program, before any command that could run it."""
    from . import result_template as rt

    try:
        rt._vs.check_git_config(Path(repo))
    except rt._vs.Blocked:
        raise d.Rejected('executable_git_config') from None


def never_artifact(path):
    parts = path.lower().split('/')
    return (any(part in _NEVER_DIRS or part in _NEVER_NAMES or part.lstrip('.').split('.')[0] in _NEVER_STEMS
                for part in parts)
            or any(fnmatch.fnmatchcase(part, glob) for part in parts for glob in _NEVER_GLOBS))


def _parse(pattern):
    """(folder, extension) for `folder/**/*.extension`, (file, None) for a literal file, else None."""
    typed = _TYPED.fullmatch(pattern)
    if typed:
        return typed.group(1), typed.group(2)
    return None if any(c in pattern for c in '*?[]{}') else (pattern, None)


def artifact_patterns(values, tracked):
    """Validated, sorted patterns: a literal file, or one file type under a literal folder, holding nothing tracked."""
    patterns = sorted(set(values))
    for pattern in patterns:
        parsed = _parse(pattern) if isinstance(pattern, str) else None
        d.require(parsed is not None, 'ARTIFACT_PATTERN_REFUSED')
        base, extension = parsed
        d.require(d.relative(base) and not base.startswith('/') and not never_artifact(base)
                  and not (extension and never_artifact('x.' + extension))
                  and not any(path == base or path.startswith(base + '/') or base.startswith(path + '/')
                              for path in tracked),
                  'ARTIFACT_PATTERN_REFUSED')
    return patterns


def artifact_of(path, patterns):
    """The pattern that names this new ignored file, or None. A directory entry was never listed, so never named."""
    if path.endswith('/') or never_artifact(path):
        return None
    for pattern in patterns:
        parsed = _parse(pattern)
        if parsed is None:  # an untyped folder pattern from an earlier grant excuses nothing
            continue
        base, extension = parsed
        if (path == base if extension is None else
                path.startswith(base + '/') and path.endswith('.' + extension)):
            return pattern
    return None


def plain_file(repo, path):
    """A regular file with one name: not a link, special object or second name for another file."""
    try:
        info = os.lstat(os.path.join(str(repo), path))
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _incomplete(error):
    raise d.Rejected('ARTIFACT_INVENTORY_INCOMPLETE')


def unsafe_objects(repo, patterns):
    """Links and special objects at, above or inside every declared place. Git does not list all of them."""
    found = set()
    for pattern in patterns:
        parsed = _parse(pattern)
        if parsed is None:
            continue
        base, extension = parsed
        parts = base.split('/')
        try:
            for index in range(len(parts)):
                name = '/'.join(parts[:index + 1])
                try:
                    mode = os.lstat(os.path.join(str(repo), name)).st_mode
                except FileNotFoundError:
                    break
                is_file = extension is None and index == len(parts) - 1
                if not (stat.S_ISREG if is_file else stat.S_ISDIR)(mode):
                    found.add(name)
                    break
            else:
                if extension is None:
                    continue
                for folder, folders, files in os.walk(os.path.join(str(repo), base), onerror=_incomplete):
                    for item in folders + files:
                        full = os.path.join(folder, item)
                        mode = os.lstat(full).st_mode
                        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                            found.add(os.path.relpath(full, str(repo)))
        except OSError:
            _incomplete(None)
    return sorted(found)


def is_agent_path(path):
    parts = path.rstrip('/').lower().split('/')
    return parts[-1] in _INSTRUCTIONS or parts[-1] == '.mcp.json' or any(part in _AGENT_DIRS for part in parts)


def _entry(path):
    """Kind, executable bit and content identity of one agent file; refuses what cannot be fully read."""
    try:
        info = os.lstat(path)
        link = ''
        if stat.S_ISLNK(info.st_mode):
            link = 'l:%s:' % os.readlink(path)
            try:
                info = os.stat(path)
            except FileNotFoundError:
                return link + 'dangling'
        d.require(stat.S_ISREG(info.st_mode), 'AGENT_FILES_UNSUPPORTED')
        d.require(info.st_size <= MAX_AGENT_BYTES, 'AGENT_FILES_LIMIT')
        with open(path, 'rb') as stream:
            data = stream.read(MAX_AGENT_BYTES + 1)
        return '%sf:%d:%s' % (link, bool(info.st_mode & stat.S_IXUSR), hashlib.sha256(data).hexdigest())
    except OSError:
        raise d.Rejected('AGENT_FILES_UNREADABLE') from None


def agent_files(repo, listed):
    """{path: identity} of every instruction and native agent configuration file named in `listed`, which must hold
    every tracked and untracked (ignored included) path."""
    found = {}
    for path in sorted(set(listed)):
        if not path or not is_agent_path(path):
            continue
        d.require(not path.endswith('/'), 'AGENT_FILES_UNSUPPORTED')  # a nested repository: never listed
        full = os.path.join(str(repo), path)
        if not os.path.lexists(full):
            continue
        d.require(len(found) < MAX_AGENT_FILES, 'AGENT_FILES_LIMIT')
        found[path] = _entry(full)
    # Git does not list sockets or pipes; look for them where agents load files from.
    for name in _AGENT_DIRS:
        for folder, folders, files in os.walk(os.path.join(str(repo), name)):
            for item in folders + files:
                info = os.lstat(os.path.join(folder, item))
                d.require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode),
                          'AGENT_FILES_UNSUPPORTED')
    return found


def changed_entries(before, after):
    return sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))


def agent_digest(mission_text):
    """The manifest digest the grant binds, or None for a mission recorded without one."""
    found = re.findall(re.escape(AGENT_BINDING) + r'([0-9a-f]{64})(?= \| |$)', mission_text or '')
    return found[-1] if found else None


# ---- project defaults: preferences in the repository's local Git configuration, never authorization ----

# Shown as the changed path when the configuration fingerprinted at Gate 1 no longer matches.
PROJECT_PATH = '.git/config [kuwaken]'
# command-line name: (configuration key, repeatable)
PROJECT_KEYS = {'agent': ('agent', False), 'permission-mode': ('permissionmode', False), 'check': ('check', True),
                'artifact': ('artifact', True), 'minutes': ('minutes', False)}


def project_entries(repo):
    """Every `kuwaken.*` entry of this repository's own configuration file, in order: no global, system, included or
    command-line value."""
    from . import mission_run as mr

    out = mr._git(repo, 'config', '--local', '--no-includes', '--null', '--get-regexp', r'^kuwaken\.', ok=(0, 1))
    return [item.split('\n', 1) for item in out.split('\0') if item]


def _valid_default(name, value):
    from . import mission_run as mr

    if name == 'agent':
        return value in ('claude', 'agy')
    if name == 'permissionmode':
        return value in ('manual', 'auto')
    if name == 'minutes':
        return re.fullmatch(r'[0-9]{1,4}', value) is not None and 1 <= int(value) <= 24 * 60
    if not d.text(value) or value.startswith('-'):
        return False
    try:
        mr._parse_verify_commands([value]) if name == 'check' else artifact_patterns([value], ())
    except d.Rejected:
        return False
    return True


def project_defaults(entries):
    """{key: value, or list of values for check and artifact}; an unknown, repeated or unusable entry is refused."""
    repeatable = dict(PROJECT_KEYS.values())
    found = {}
    for entry in entries:
        key = entry[0]
        name = key[len('kuwaken.'):]
        d.require(len(entry) == 2 and name in repeatable and _valid_default(name, entry[1])
                  and (repeatable[name] or name not in found), 'PROJECT_CONFIG_INVALID %s' % ascii(key)[1:-1])
        if repeatable[name]:
            found.setdefault(name, []).append(entry[1])
        else:
            found[name] = entry[1]
    return found
