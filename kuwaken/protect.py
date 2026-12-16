"""Mission protections beside the grant: repository Git programs, declared build artifacts and agent files.

POLICY_ONLY: these detect and refuse; they contain nothing. Global and system Git filters stay trusted, and changes
inside already-ignored files other than agent files are not seen."""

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
                                'codeowners', '.npmrc', '.netrc', '.pypirc', '.git-credentials', 'credentials',
                                'credentials.json', 'secrets.json', 'secrets.yml', 'secrets.yaml'}
_NEVER_GLOBS = ('.env', '.env.*', '*.pem', '*.key', '*.p12', '*.pfx', '*.kdbx', 'id_rsa*', 'id_ed25519*',
                '*.db', '*.db-*', '*.sqlite', '*.sqlite-*', '*.sqlite3', '*.sqlite3-*')


def refuse_repository_programs(repo):
    """Refuse configuration that would make Git run a program, before any command that could run it."""
    from . import result_template as rt

    try:
        rt._vs.check_git_config(Path(repo))
    except rt._vs.Blocked:
        raise d.Rejected('executable_git_config') from None


def never_artifact(path):
    parts = path.lower().split('/')
    return (any(part in _NEVER_DIRS or part in _NEVER_NAMES for part in parts)
            or any(fnmatch.fnmatchcase(part, glob) for part in parts for glob in _NEVER_GLOBS))


def artifact_patterns(values, tracked):
    """Validated, sorted patterns: a literal file, or a literal directory followed by `/**`, holding nothing tracked."""
    patterns = sorted(set(values))
    for pattern in patterns:
        base = pattern[:-3] if isinstance(pattern, str) and pattern.endswith('/**') else pattern
        d.require(isinstance(base, str) and d.relative(base) and not base.startswith('/')
                  and not any(c in base for c in '*?[]{}') and not never_artifact(base)
                  and not any(path == base or path.startswith(base + '/') or base.startswith(path + '/')
                              for path in tracked),
                  'ARTIFACT_PATTERN_REFUSED')
    return patterns


def artifact_of(path, patterns):
    """The pattern that excuses this new ignored file, or None. A directory entry was never listed, so never excused."""
    if path.endswith('/') or never_artifact(path):
        return None
    for pattern in patterns:
        if pattern.endswith('/**') and path.startswith(pattern[:-2]) or path == pattern:
            return pattern
    return None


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
