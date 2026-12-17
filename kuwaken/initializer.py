"""Offline, provider-neutral bundle initialization. No target code or Git is run.

Descriptor-relative traversal refuses symlinks at every component. The destination
must be quiescent: this is not confinement against privileged processes or hostile
concurrent directory renames. Removal and upgrade require explicit selection and validated ownership.
"""

from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
from shutil import which
import re
import shlex
import stat
import sys

from ._root import framework_root
from . import _ui

ROOT = framework_root()
USAGE = ('usage: kw init [--dry-run] [--json]\n'
         '       kw init --repo PATH [--target agents|claude-code] [--dry-run | --apply | --check | --upgrade [--dry-run] | --uninstall [--dry-run]]\n'
         '       kw init [--repo PATH] [--show-defaults] [--set-agent claude|agy] [--set-permission-mode manual|auto]\n'
         '               [--set-check CMD ...] [--set-artifact PATTERN ...] [--set-minutes N] [--unset NAME|all ...]\n'
         'The last form only shows or changes mission preferences in .git/config; a --set replaces that setting.\n'
         'Without --repo, initialize or safely upgrade intact KUWAKEN bundles in the current repository using providers on PATH; --dry-run previews, --json emits JSON.\n'
         'It writes project-local Skill folders (.agents/skills/kuwaken, and .claude/skills/kuwaken with .mcp.json when\n'
         'Claude Code is on PATH) and adds them to .git/info/exclude, so Git does not show them.\n'
         'With --repo and no action, preview the selected target (default: agents).\n'
         '--target claude-code selects .claude/skills/kuwaken; the bundle is identical.\n'
         'The claude-code target also creates a project-local .mcp.json when absent; an existing one is never edited.\n'
         '--apply creates only the offline Skill bundle; --upgrade replaces an intact older managed bundle; add --dry-run to preview.\n'
         '--uninstall removes only an intact manifest-verified bundle; add --dry-run to preview.\n'
         '--check verifies local files only; no provider is probed or authorized.\n'
         'Optional EXPERIMENTAL capture (with --apply or --check only): --journal FILE --repo-classification C\n'
         '[--run-id R] [--allow-in-repo] appends one Experience event after the result is final; a journal\n'
         'failure adds one stderr line "JOURNAL: <code>" and never changes the exit code.\n')
MAX_MANIFEST = 1 << 20
MAX_ENTRIES = 20000
# Adapter declarations point to the same framework source. Install it at each provider's native destination.
NATIVE_LAUNCHERS = {
    'codex': ('codex', 'agents'),
    'agy': ('agy', 'agents'),
    'copilot': ('copilot', 'agents'),
    'claude': ('claude-code', 'claude-code'),
}


class Refused(Exception):
    """Stable reason identifiers only; never echo untrusted file contents."""


def _installer():
    # Absolute reviewed source, independent of cwd, PYTHONPATH and target contents.
    path = ROOT / 'scripts' / 'install_skill.py'
    if path.is_symlink() or not path.is_file():
        raise Refused('framework_unavailable')
    spec = importlib.util.spec_from_file_location('_ai_sdlc_init_installer', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _supported():
    return (all(hasattr(os, name) for name in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK'))
            and all(fn in os.supports_dir_fd for fn in (os.open, os.mkdir, os.stat))
            and os.listdir in os.supports_fd)


@contextmanager
def _directory(base, parts, create=False):
    """Open below a pinned directory; never follow a path component symlink."""
    fd = os.dup(base)
    try:
        for part in parts:
            if not part or part in ('.', '..') or '/' in part or '\\' in part or '\x00' in part:
                raise Refused('unsafe_path')
            if create:
                try:
                    os.mkdir(part, mode=0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(fd, name, limit):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise Refused('unsafe_file')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    child = os.open(name, flags, dir_fd=fd)
    try:
        info = os.fstat(child)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise Refused('unsafe_file')
        chunks, remaining = [], limit + 1
        while remaining:
            chunk = os.read(child, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b''.join(chunks)
        if len(data) > limit:
            raise Refused('oversized_file')
        return data
    finally:
        os.close(child)


def _target(value):
    if not value or '\\' in value or '\x00' in value or '..' in value.split('/'):
        raise Refused('unsafe_path')
    root = Path(os.path.abspath(value))
    if root == ROOT or root.is_relative_to(ROOT) or ROOT.is_relative_to(root):
        raise Refused('framework_overlap')
    return root


def _check_head(git):
    head = _read(git, 'HEAD', 512).decode('ascii').strip()
    if not (head.startswith('ref: refs/heads/') or
            (len(head) in (40, 64) and all(c in '0123456789abcdef' for c in head))):
        raise Refused('invalid_git_root')


def _validate_git(anchor, fd, root):
    """Validate Git metadata without running Git, and return the common directory."""
    try:
        info = os.stat('.git', dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        raise Refused('invalid_git_root')
    if stat.S_ISDIR(info.st_mode):
        with _directory(fd, ('.git',)) as git:
            with _directory(git, ('objects',)), _directory(git, ('refs',)):
                _check_head(git)
            if 'commondir' in os.listdir(git):
                raise Refused('external_git_metadata')
        return root / '.git'
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Refused('invalid_git_root')
    raw = _read(fd, '.git', 1024).decode('ascii').split('\n', 1)[0].strip(' \t\r')
    if not raw.startswith('gitdir:'):
        raise Refused('invalid_git_root')
    target = raw[len('gitdir:'):].strip(' ')
    if not target or '\x00' in target or any(ord(c) < 32 or ord(c) == 127 for c in target):
        raise Refused('invalid_git_root')
    pointed = Path(target)
    git_dir = Path(os.path.normpath(str(pointed if pointed.is_absolute() else root / pointed)))
    if git_dir.anchor != root.anchor:
        raise Refused('external_git_metadata')
    with _directory(anchor, git_dir.parts[1:]) as git:
        _check_head(git)
        common_raw = _read(git, 'commondir', 1024).decode('ascii').split('\n', 1)[0].strip(' \t\r')
        if not common_raw or '\x00' in common_raw:
            raise Refused('external_git_metadata')
        common = Path(os.path.normpath(str(git_dir / common_raw)))
        if git_dir.parent.name != 'worktrees' or common != Path(os.path.normpath(str(git_dir.parent.parent))):
            raise Refused('external_git_metadata')
        if common.anchor != root.anchor:
            raise Refused('external_git_metadata')
        with _directory(anchor, common.parts[1:]) as common_fd:
            with _directory(common_fd, ('objects',)), _directory(common_fd, ('refs',)):
                pass
        backlink = _read(git, 'gitdir', 1024).decode('ascii').split('\n', 1)[0].strip(' \t\r')
        if not backlink or Path(os.path.normpath(backlink)) != root / '.git':
            raise Refused('external_git_metadata')
    return common


def _inventory(fd, prefix='', entries=None):
    if entries is None:
        entries = {}
    if prefix.count('/') > 32:
        raise Refused('inventory_limit')
    for name in sorted(os.listdir(fd)):
        if len(entries) >= MAX_ENTRIES:
            raise Refused('inventory_limit')
        rel = prefix + name
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            entries[rel + '/'] = None
            with _directory(fd, (name,)) as child:
                _inventory(child, rel + '/', entries)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            entries[rel] = None
        else:
            raise Refused('unsafe_file')
    return entries


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refused('duplicate_manifest_key')
        result[key] = value
    return result


def _validate_existing(fd, content, hashes, installer):
    actual = set(_inventory(fd))
    expected = set(content)
    for name in content:
        expected.update(p.as_posix() + '/' for p in Path(name).parents if p != Path('.'))
    if actual != expected:
        raise Refused('installation_inventory_conflict')
    raw = _read(fd, installer.MANIFEST, MAX_MANIFEST)
    record = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(record, dict) or set(record) != {'format', 'files'}
            or type(record['format']) is not int):
        raise Refused('invalid_manifest')
    if installer.manifest_files(record) != hashes:
        raise Refused('installation_version_conflict')
    for name, data in sorted(content.items()):
        with _directory(fd, Path(name).parts[:-1]) as parent:
            if _read(parent, Path(name).name, max(len(data), MAX_MANIFEST if name == installer.MANIFEST else 0)) != data:
                raise Refused('installation_content_conflict')


def _validate_owned_manifest(fd, installer):
    """Validate an existing installation against its own manifest (used by --uninstall and --upgrade)."""
    raw = _read(fd, installer.MANIFEST, MAX_MANIFEST)
    record = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(record, dict) or set(record) != {'format', 'files'}
            or type(record['format']) is not int):
        raise Refused('invalid_manifest')
    owned = installer.manifest_files(record)
    actual = set(_inventory(fd))
    expected = set(owned) | {installer.MANIFEST}
    for name in owned:
        expected.update(p.as_posix() + '/' for p in Path(name).parents if p != Path('.'))
    if actual != expected:
        raise Refused('installation_inventory_conflict')
    for name, expected_sha in sorted(owned.items()):
        with _directory(fd, Path(name).parts[:-1]) as parent:
            data = _read(parent, Path(name).name, MAX_MANIFEST)
            if installer.digest(data) != expected_sha:
                raise Refused('installation_content_conflict')
    return owned


def _remove_owned(fd, owned, installer, skill):
    """Remove only manifest-verified files and empty directories below `skill`."""
    with _directory(fd, skill.parts[:-1]) as parent:
        with _directory(parent, (skill.name,)) as destination:
            dirs = set()
            for name in sorted(owned):
                parts = Path(name).parts
                with _directory(destination, parts[:-1]) as subdir:
                    os.unlink(parts[-1], dir_fd=subdir)
                for p in Path(name).parents:
                    if p != Path('.'):
                        dirs.add(p)
            os.unlink(installer.MANIFEST, dir_fd=destination)
            for p in sorted(dirs, key=lambda item: len(item.parts), reverse=True):
                with _directory(destination, p.parts[:-1]) as subdir:
                    os.rmdir(p.name, dir_fd=subdir)
        os.rmdir(skill.name, dir_fd=parent)


def _destination_exists(fd, skill):
    try:
        with _directory(fd, skill.parts[:-1]) as parent:
            os.stat(skill.name, dir_fd=parent, follow_symlinks=False)
            return True
    except FileNotFoundError:
        return False


def _existing(fd, content, hashes, installer, skill):
    try:
        # Probe ancestors separately, so a file disappearing during validation
        # cannot turn an incomplete installation into an absent destination.
        with _directory(fd, skill.parts[:-1]):
            pass
    except FileNotFoundError:
        return False
    with _directory(fd, skill.parts[:-1]) as parent:
        try:
            os.stat(skill.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return False
        with _directory(parent, (skill.name,)) as destination:
            _validate_existing(destination, content, hashes, installer)
    return True


def _write_file(fd, name, data):
    parts = Path(name).parts
    with _directory(fd, parts[:-1], create=True) as parent:
        child = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o644, dir_fd=parent)
        with os.fdopen(child, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())


def _apply(fd, content, installer, skill):
    with _directory(fd, skill.parts[:-1], create=True) as parent:
        # A destination appearing after preview is a conflict, even if empty.
        os.mkdir(skill.name, mode=0o755, dir_fd=parent)
        with _directory(parent, (skill.name,)) as destination:
            installer.write_bundle(content, lambda name, data: _write_file(destination, name, data))


def _upgrade(fd, skill, installer, content, hashes, owned):
    """Stage and check the new target before moving the old one into exclusive recovery storage."""
    _replace(fd, skill, skill, installer, content, hashes, owned)


def _replace(fd, source_skill, target_skill, installer, content, hashes, owned):
    """Stage and check `target_skill` before moving `source_skill` into exclusive recovery storage."""
    if source_skill.parts[:-1] != target_skill.parts[:-1]:
        raise Refused('unsafe_path')
    recovery = target_skill.with_name(installer.UPGRADE_DIRECTORY)
    with _directory(fd, target_skill.parts[:-1]) as parent:
        os.mkdir(recovery.name, mode=0o700, dir_fd=parent)
        with _directory(parent, (recovery.name,)) as staging:
            _apply(staging, content, installer, Path('next'))
            if not _existing(staging, content, hashes, installer, Path('next')):
                raise Refused('installation_missing')
            os.rename(source_skill.name, 'previous', src_dir_fd=parent, dst_dir_fd=staging)
            os.rename('next', target_skill.name, src_dir_fd=staging, dst_dir_fd=parent)
            if not _existing(fd, content, hashes, installer, target_skill):
                raise Refused('installation_missing')
            _remove_owned(staging, owned, installer, Path('previous'))
        os.rmdir(recovery.name, dir_fd=parent)


def _journal_code(error):
    code = getattr(error, 'code', None)
    if isinstance(code, str) and code and code.replace('_', '').isalpha() and code == code.lower():
        return code
    return 'journal_io'


def _record(journal, target, outcome):
    """Append one Experience event for a finished init. Any Exception becomes one stderr line; the exit code
    of init is never touched. The Experience modules are imported only here, only when --journal was given."""
    try:
        from . import experience
        experience.record_install(journal['path'], journal['classification'], journal['run_id'],
                                  journal['allow_in_repo'], target, outcome)
    except Exception as error:
        sys.stderr.write('JOURNAL: %s\n' % _journal_code(error))


def _current_repository():
    cwd = Path.cwd()
    for directory in (cwd, *cwd.parents):
        try:
            (directory / '.git').lstat()
        except FileNotFoundError:
            continue
        return _target(str(directory))
    raise Refused('invalid_git_root')


def _discover_targets():
    from . import adapters

    providers, targets = [], set()
    for launcher, (provider, target) in NATIVE_LAUNCHERS.items():
        executable = which(launcher, path=os.environ.get('PATH', ''))
        if not executable or not Path(executable).is_file():
            continue
        _, declaration = adapters.validate_declaration(ROOT / adapters.default_declaration(provider))
        if declaration is None or declaration['provider'] != provider:
            raise Refused('invalid_provider_adapter')
        providers.append(launcher)
        targets.add(target)
    return providers, sorted(targets or {'agents'})


MCP = Path('.mcp.json')
# The journal's closed /1 reason set is frozen; MCP refusals map onto it while stderr keeps the specific code.
JOURNAL_REASON = {'mcp_config_conflict': 'installation_content_conflict',
                  'mcp_config_invalid': 'validation_or_io_failure',
                  'mcp_config_unsafe': 'validation_or_io_failure',
                  'mcp_interpreter_unknown': 'validation_or_io_failure'}


MCP_MODULE = 'kuwaken.native_mcp'
MCP_ARGS = ['-I', '-m', 'kuwaken.native_mcp']


def _mcp_text(command):
    entry = {'command': command, 'args': MCP_ARGS}
    return (json.dumps({'mcpServers': {'kuwaken': entry}}, indent=2) + '\n').encode('ascii')


def _mcp_plan(fd, removing=False, repo=None):
    """Classify the project-local MCP file. Owned means exactly the bytes this interpreter's init writes.

    Installing refuses unsafe files and whatever _mcp_mismatch refuses; removing never raises and only ever acts
    on 'owned'."""
    try:
        data = _read(fd, MCP.name, MAX_MANIFEST)
    except FileNotFoundError:
        if not sys.executable:
            raise Refused('mcp_interpreter_unknown') from None
        return 'create'
    except (Refused, OSError):
        data = None
    if data is not None and data == _mcp_text(sys.executable):
        return 'owned'
    if removing:
        return 'preserved'
    problem = _mcp_mismatch(fd)
    if problem:
        sys.stderr.write(_mcp_diagnostic(*problem, repo=repo) + '\n')
        raise Refused(problem[0])
    return 'preserved'


def _same_runtime(command):
    """True when command is this interpreter in this environment. Virtual environments link to one interpreter
    file, so the folder must be the same as well."""
    try:
        return (isinstance(command, str) and os.path.isabs(command)
                and os.path.realpath(os.path.dirname(command)) == os.path.realpath(os.path.dirname(sys.executable))
                and os.path.samefile(command, sys.executable))
    except (OSError, ValueError):
        return False


def _names_module(item):
    """`-m MODULE` as two items, or one item: `-mMODULE`, also behind other single-letter options (`-ImMODULE`)."""
    if not isinstance(item, str) or not item.endswith(MCP_MODULE):
        return False
    option = item[:-len(MCP_MODULE)]
    return not option or option.startswith('-') and option.endswith('m') and option[1:].isalpha()


def _python_module(args):
    """The module a Python command line runs with -m, or None. Whatever follows the module, script or -c code is an
    argument of that program, not an option of Python."""
    items = iter(args)
    for item in items:
        if not isinstance(item, str) or item in ('-', '--') or not item.startswith('-'):
            return None
        if item.startswith('--'):
            if item == '--check-hash-based-pycs':
                next(items, None)
            continue
        for index, letter in enumerate(item[1:], 1):
            if letter in 'mcWX':  # takes the rest of this item, or else the next one
                value = item[index + 1:] or next(items, None)
                if letter == 'm':
                    return value
                if letter == 'c':
                    return None
                break
    return None


def _runs_server(entry):
    args = entry.get('args') if isinstance(entry, dict) else None
    if not isinstance(args, list):
        return False
    command = entry.get('command')
    if isinstance(command, str) and re.fullmatch(r'python[0-9.]*w?(\.exe)?', os.path.basename(command)):
        return _python_module(args) == MCP_MODULE
    return any(map(_names_module, args))  # a wrapper may pass Python's options on


def _mcp_mismatch(fd):
    """None when .mcp.json is absent or starts no KUWAKEN server but this runtime's, else
    (reason, configured command, whether the file holds nothing but KUWAKEN entries). The one verdict init and the
    Claude launch share. Reads only. A server is ours if it is named kuwaken or runs the module, under any name; it
    must use the arguments init writes. Other servers are not examined."""
    try:
        data = _read(fd, MCP.name, MAX_MANIFEST)
    except FileNotFoundError:
        return None
    except (Refused, OSError):
        return 'mcp_config_unsafe', None, False
    try:
        document = json.loads(data)
        servers = document.get('mcpServers', {})
        ours = [(name, entry) for name, entry in servers.items() if name == 'kuwaken' or _runs_server(entry)]
    except (ValueError, AttributeError, TypeError, RecursionError):
        return 'mcp_config_invalid', None, False
    for _, entry in ours:
        entry = entry if isinstance(entry, dict) else {}
        if entry.get('args') != MCP_ARGS or not _same_runtime(entry.get('command')):
            alone = set(document) == {'mcpServers'} and len(ours) == len(servers)
            return 'mcp_config_conflict', entry.get('command'), alone
    return None


def _set_aside_command(repo):
    """A command that keeps the current file under a name not yet used, then writes this runtime's. None without an
    identified program. It never overwrites: the test fails if the name has been taken since."""
    from .mission_run import _program

    program = _program()
    if program is None:
        return None
    saved, number = MCP.name + '.kuwaken-saved', 1
    base = Path(repo) if repo is not None else Path('.')
    while os.path.lexists(str(base / saved)):
        number += 1
        saved = '%s.kuwaken-saved-%d' % (MCP.name, number)
    enter = 'cd %s && ' % shlex.quote(str(base))
    return ('%stest ! -e %s && test ! -L %s && mv %s %s && %s init --repo . --target claude-code --apply'
            % (enter, saved, saved, MCP.name, saved, program))


def _mcp_diagnostic(reason, command, alone, repo=None):
    """What was found and how to recover from that state. Nothing is ever deleted or overwritten."""
    entry = json.dumps({'command': sys.executable, 'args': MCP_ARGS})
    aside = _set_aside_command(repo)
    kept = ('Keep the file: this sets it aside and writes a new one. The saved copy is an untracked file; move it out '
            'of the repository before Gate 1.\n  %s' % aside if aside else
            'No usable kw installation was identified, so no command is printed. See `kw doctor`.')
    if reason == 'mcp_config_unsafe':
        return ('%s: .mcp.json is not a regular file that can be read safely (a link, folder, special file, hard link '
                'or oversized file), so its KUWAKEN MCP server cannot be checked.\nNothing was changed. %s'
                % (reason, kept))
    if reason == 'mcp_config_invalid':
        return ('%s: .mcp.json is not a JSON object with an "mcpServers" object, so its KUWAKEN MCP server cannot be '
                'checked.\nNothing was changed. Repair the file by hand, or: %s\nCopy any other servers you need from '
                'the saved copy.' % (reason, kept))
    found = ('%s: .mcp.json configures a KUWAKEN MCP server that does not run this runtime.\n'
             '  configured: %s\n  expected:   %s, with arguments %s'
             % (reason, json.dumps(command)[:400], json.dumps(sys.executable), json.dumps(MCP_ARGS)))
    found += ('\nNothing was changed. In "mcpServers", replace every KUWAKEN entry with this one and keep the other '
              'servers:\n  "kuwaken": %s\nThen run `kw init --repo . --target claude-code --check`.' % entry)
    return found + ('\nThe file holds nothing else, so you may instead: ' + kept if alone else '')


def mcp_problem(repo):
    """The diagnostic for a repository whose configured KUWAKEN MCP server is not this runtime, else None."""
    fd = os.open(str(repo), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        problem = _mcp_mismatch(fd)
    finally:
        os.close(fd)
    return None if problem is None else _mcp_diagnostic(*problem, repo=repo)


def _mcp_create(fd):
    try:
        _write_file(fd, MCP.name, _mcp_text(sys.executable))
    except FileExistsError:
        raise Refused('mcp_config_conflict') from None


def _mcp_report(state, preview):
    label = {'create': 'Would create' if preview else 'Created', 'owned': 'Verified',
             'preserved': 'Preserved unmodified (add the kuwaken server by hand)'}[state]
    print('MCP %s %s' % (label, MCP))


@contextmanager
def _stage_excludes(git, skills, preview):
    """Prepare anchored rules in an exclusive lock, then publish after bundle verification."""
    try:
        with _directory(git, ('info',)):
            pass
    except FileNotFoundError:
        if preview:
            yield False
            return
    with _directory(git, ('info',), create=not preview) as info:
        try:
            original = _read(info, 'exclude', MAX_MANIFEST)
            permissions = stat.S_IMODE(os.stat('exclude', dir_fd=info, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            original, permissions = b'', None
        rules = [('/' + skill.as_posix() + ('' if skill == MCP else '/')).encode('ascii') for skill in skills]
        missing = [rule for rule in rules if rule not in original.splitlines()]
        if not missing or preview:
            yield False
            return
        separator = b'\n' if original and not original.endswith(b'\n') else b''
        updated = original + separator + b'\n'.join(missing) + b'\n'
        if len(updated) > MAX_MANIFEST:
            raise Refused('oversized_file')
        try:
            lock = os.open('exclude.lock', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                           0o644, dir_fd=info)
        except FileExistsError:
            raise Refused('git_exclude_locked') from None
        try:
            with os.fdopen(lock, 'wb') as stream:
                if permissions is not None:
                    os.fchmod(stream.fileno(), permissions & 0o777)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            yield True
            try:
                current = _read(info, 'exclude', MAX_MANIFEST)
            except FileNotFoundError:
                current = None
            if current != (original if permissions is not None else None):
                raise Refused('git_exclude_changed')
            os.replace('exclude.lock', 'exclude', src_dir_fd=info, dst_dir_fd=info)
        except BaseException:
            os.unlink('exclude.lock', dir_fd=info)
            raise


def _installation_layout(fd, installer, target, *, uninstall=False):
    skill = installer.SKILL_TARGETS[target]
    if _destination_exists(fd, skill.with_name(installer.UPGRADE_DIRECTORY)):
        print('Upgrade recovery directory present; see docs/QUICKSTART.md.', file=sys.stderr)
        raise Refused('installation_inventory_conflict')
    skill_present = _destination_exists(fd, skill)
    legacy_candidates = installer.ALL_LEGACY_SKILL_TARGETS[target]
    # Explicit uninstall leaves ai-sdlc-lite retirement to the owner.
    if uninstall:
        legacy_candidates = installer.LEGACY_SKILL_TARGETS[target],
    present_legacies = [candidate for candidate in legacy_candidates if _destination_exists(fd, candidate)]
    if len(present_legacies) > 1 or (skill_present and present_legacies):
        raise Refused('duplicate_skill_installation')
    return skill, present_legacies[0] if present_legacies else None


def _diagnose_conflict(fd, skill, content, installer):
    """Best-effort read-only inventory diff for an existing destination. Never echoes file contents."""
    info = {'extra': [], 'missing': [], 'modified': []}
    try:
        with _directory(fd, skill.parts) as destination:
            actual_files = {name for name in _inventory(destination) if not name.endswith('/')}
            expected_files = set(content)
            info['extra'] = sorted(actual_files - expected_files)[:10]
            info['missing'] = sorted(expected_files - actual_files)[:10]
            modified = []
            for name in sorted(actual_files & expected_files):
                if len(modified) >= 10:
                    break
                try:
                    with _directory(destination, Path(name).parts[:-1]) as parent:
                        data = _read(parent, Path(name).name, MAX_MANIFEST)
                    if data != content[name]:
                        modified.append(name)
                except (Refused, OSError):
                    modified.append(name)
            info['modified'] = modified
    except (Refused, OSError):
        pass
    return info


def _auto_initialize(preview, as_json=False):
    started = False
    upgraded = False
    target = None
    conflict_skill = None
    conflict_detail = None
    try:
        if not _supported():
            raise Refused('unsupported_filesystem_primitives')
        root = _current_repository()
        installer = _installer()
        providers, targets = _discover_targets()
        content, hashes = installer.bundle_content()
        anchor = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with _directory(anchor, root.parts[1:]) as fd:
                common = _validate_git(anchor, fd, root)
                plans = {}
                for target in targets:
                    skill, legacy = _installation_layout(fd, installer, target)
                    if legacy:
                        conflict_skill = legacy
                        raise Refused('legacy_installation_present')
                    try:
                        exists = _existing(fd, content, hashes, installer, skill)
                        plans[skill] = ('verified' if exists else 'install', None, None)
                    except Refused as conflict_err:
                        owned = None
                        try:
                            with _directory(fd, skill.parts) as destination:
                                raw_manifest = _read(destination, installer.MANIFEST, MAX_MANIFEST)
                                record = json.loads(raw_manifest, object_pairs_hook=_unique)
                                if isinstance(record, dict) and record.get('format') == 2:
                                    owned = _validate_owned_manifest(destination, installer)
                        except (Refused, OSError, ValueError):
                            owned = None
                        if owned is None:
                            conflict_skill = skill
                            conflict_detail = _diagnose_conflict(fd, skill, content, installer)
                            raise conflict_err from None
                        plans[skill] = ('upgrade', None, owned)
                mcp = _mcp_plan(fd, repo=root) if 'claude-code' in targets else None
                if mcp == 'create' and not preview:
                    _mcp_create(fd)  # before any Git or Skill write: a late-appearing file leaves no residue
                    started = True
                target = None
                with _directory(anchor, common.parts[1:]) as git, _stage_excludes(
                        git, [*plans, MCP] if mcp in ('create', 'owned') else plans, preview) as pending:
                    if not preview:
                        for skill, (action, source_legacy, owned) in plans.items():
                            if action == 'install':
                                started = True
                                _apply(fd, content, installer, skill)
                                if not _existing(fd, content, hashes, installer, skill):
                                    raise Refused('installation_missing')
                            elif action == 'upgrade':
                                started = True
                                upgraded = True
                                _upgrade(fd, skill, installer, content, hashes, owned)
                                if not _existing(fd, content, hashes, installer, skill):
                                    raise Refused('installation_missing')
                            elif action == 'upgrade_legacy':
                                started = True
                                upgraded = True
                                _replace(fd, source_legacy, skill, installer, content, hashes, owned)
                                if not _existing(fd, content, hashes, installer, skill):
                                    raise Refused('installation_missing')
                started = started or pending
        finally:
            os.close(anchor)
    except (Exception, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            reason = 'interrupted'
        else:
            reason = str(error) if isinstance(error, Refused) else 'validation_or_io_failure'
        status_label = 'PARTIAL' if started else 'BLOCKED'
        recovery = None
        if started:
            recovery = 'Check the selected targets with --check before retrying. See automatic install recovery in docs/QUICKSTART.md.'
        elif target:
            recovery = ('Inspect the %s target. From the repository root, preview migration of an intact older bundle with '
                        'kw init --repo . --target %s --upgrade --dry-run. Move or back up any unmanaged files before retrying.'
                        % (target, target))
        elif reason == 'invalid_git_root':
            recovery = 'Run kw init inside a Git working tree (run `git init` first in a new directory).'
        else:
            recovery = 'Check Git metadata, exclude.lock and destination permissions. See docs/QUICKSTART.md.'
        if as_json:
            payload = {
                'schema': 'kuwaken-init/1',
                'result': status_label,
                'reason': reason,
                'target': target,
                'conflict_path': conflict_skill.as_posix() if conflict_skill else None,
                'conflicts': conflict_detail,
                'recovery': recovery,
            }
            sys.stdout.write(_ui.dump_json(payload))
            return 1 if started else 2
        print(_ui.format_line('fail', 'RESULT: %s reason=%s' % (status_label, reason), stream=sys.stderr),
              file=sys.stderr)
        if conflict_skill and conflict_detail:
            print('Conflict in %s/ (unmanaged or modified files preserved):' % conflict_skill.as_posix(), file=sys.stderr)
            for label in ('extra', 'modified', 'missing'):
                items = conflict_detail.get(label)
                if items:
                    shown = ', '.join(json.dumps(item, ensure_ascii=True) for item in items)
                    print('  %s: %s' % (label, shown), file=sys.stderr)
        print(recovery, file=sys.stderr)
        return 1 if started else 2

    if preview:
        result = 'PREVIEW'
    elif upgraded:
        result = 'UPGRADED'
    elif started:
        result = 'INITIALIZED'
    else:
        result = 'UNCHANGED'

    if as_json:
        payload = {
            'schema': 'kuwaken-init/1',
            'result': result,
            'preview': preview,
            'providers': providers,
            'targets': {
                skill.as_posix(): {
                    'action': action,
                    'from': source_legacy.as_posix() if source_legacy else None,
                }
                for skill, (action, source_legacy, _) in plans.items()
            },
            'mcp': mcp,
            'excludes_updated': bool(started),
        }
        sys.stdout.write(_ui.dump_json(payload))
        return 0

    print(_ui.format_line('muted', 'Providers on PATH: ' + (', '.join(providers) if providers else 'none (agents target selected)')))
    for skill, (action, source_legacy, _) in plans.items():
        if action == 'verified':
            line = 'Verified %s/' % skill
            kind = 'ok'
        elif action == 'install':
            line = '%s %s/' % ('Would install' if preview else 'Installed and verified', skill)
            kind = 'ok'
        elif action == 'upgrade':
            line = '%s %s/' % ('Would upgrade' if preview else 'Upgraded and verified', skill)
            kind = 'ok'
        else:
            line = '%s %s/ -> %s/' % ('Would upgrade' if preview else 'Upgraded and verified', source_legacy, skill)
            kind = 'ok'
        print(_ui.format_line(kind, line))
    if mcp:
        _mcp_report(mcp, preview)
    if started and all(action == 'verified' for action, _, _ in plans.values()):
        print(_ui.format_line('ok', 'Updated local Git exclusions.'))
    print(_ui.format_line('ok', 'RESULT: ' + result))
    return 0


def _parse(args):
    """Returns (repo, mode, target, journal) or None for a usage error. `journal` is None without --journal."""
    repo, mode, seen, target = None, 'preview', set(), 'agents'
    extra = {}
    while args:
        flag = args.pop(0)
        known = ('--repo', '--target', '--dry-run', '--apply', '--check', '--upgrade', '--uninstall',
                 '--journal', '--repo-classification', '--run-id', '--allow-in-repo')
        if flag in seen or flag not in known:
            return None
        seen.add(flag)
        if flag == '--repo':
            if not args or args[0].startswith('--'):
                return None
            repo = args.pop(0)
        elif flag == '--target':
            if not args or args[0] not in ('agents', 'claude-code'):
                return None
            target = args.pop(0)
        elif flag in ('--journal', '--repo-classification', '--run-id'):
            if not args or args[0].startswith('--'):
                return None
            extra[flag] = args.pop(0)
        elif flag == '--allow-in-repo':
            extra[flag] = True
        else:
            modes = seen & {'--dry-run', '--apply', '--check', '--upgrade', '--uninstall'}
            if modes == {'--upgrade', '--dry-run'}:
                mode = 'upgrade-preview'
            elif modes == {'--uninstall', '--dry-run'}:
                mode = 'uninstall-preview'
            elif len(modes) > 1:
                return None
            else:
                mode = flag[2:]
    if repo is None:
        return None
    journal = None
    if extra:
        if '--journal' not in extra or '--repo-classification' not in extra or mode not in ('apply', 'check'):
            return None
        from . import experience  # lazy: only when a journal option was given
        if not experience.check_capture_args(extra['--repo-classification'], extra.get('--run-id')):
            return None
        journal = {'path': extra['--journal'], 'classification': extra['--repo-classification'],
                   'run_id': extra.get('--run-id'), 'allow_in_repo': bool(extra.get('--allow-in-repo'))}
    return repo, mode, target, journal


def _preview_removal(skill, owned, installer):
    """The paths --uninstall would remove, after the same manifest verification. Nothing is changed."""
    for name in sorted(set(owned) | {installer.MANIFEST}):
        print('REMOVE ' + json.dumps((skill / name).as_posix(), ensure_ascii=True))
    print('RESULT: PREVIEW')
    return 0, {'ok': True, 'result': 'PREVIEW'}


def _execute(repo, mode, target, register_mcp=True):
    """Run the explicit single-target interface and return its exit code and outcome."""
    started = False
    outcome = None
    try:
        if not _supported():
            raise Refused('unsupported_filesystem_primitives')
        root = _target(repo)
        installer = _installer()
        content, hashes = installer.bundle_content()
        anchor = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with _directory(anchor, root.parts[1:]) as fd:
                _validate_git(anchor, fd, root)
                removing = mode in ('uninstall', 'uninstall-preview')
                skill, legacy = _installation_layout(fd, installer, target, uninstall=removing)
                if target == 'claude-code' and mode in ('check', 'upgrade', 'upgrade-preview'):
                    problem = _mcp_mismatch(fd)
                    if problem:  # before any write: CHECK_OK or UNCHANGED would hide a stale runtime
                        sys.stderr.write(_mcp_diagnostic(*problem, repo=root) + '\n')
                        raise Refused(problem[0])
                if legacy:
                    if removing:
                        print('AI-SDLC INIT 1')
                        print('repository: ' + json.dumps(str(root), ensure_ascii=True))
                        with _directory(fd, legacy.parts) as destination:
                            owned = _validate_owned_manifest(destination, installer)
                        if mode == 'uninstall-preview':
                            return _preview_removal(legacy, owned, installer)
                        started = True
                        _remove_owned(fd, owned, installer, legacy)
                        print('RESULT: UNINSTALLED')
                        return 0, {'ok': True, 'result': 'UNINSTALLED'}
                    if mode in ('upgrade', 'upgrade-preview'):
                        with _directory(fd, legacy.parts) as destination:
                            owned = _validate_owned_manifest(destination, installer)
                        for name in sorted(owned):
                            print('REMOVE ' + json.dumps((legacy / name).as_posix()))
                        for name in sorted(content):
                            print('INSTALL ' + json.dumps((skill / name).as_posix()))
                        if mode == 'upgrade-preview':
                            print('RESULT: PREVIEW')
                            return 0, {'ok': True, 'result': 'PREVIEW'}
                        sys.stdout.flush()
                        started = True
                        _replace(fd, legacy, skill, installer, content, hashes, owned)
                        print('AI-SDLC INIT 1')
                        print('repository: ' + json.dumps(str(root), ensure_ascii=True))
                        print('working tree state: UNKNOWN (not inspected)')
                        for name, data in sorted(content.items()):
                            rel = (skill / name).as_posix()
                            print('CREATE %s sha256=%s' % (json.dumps(rel, ensure_ascii=True), installer.digest(data)))
                        print('Provider discovery, permissions and task approval: UNVERIFIED')
                        print('RESULT: UPGRADED')
                        return 0, {'ok': True, 'result': 'UPGRADED', 'file_count': len(content),
                                   'manifest_sha256': installer.digest(content[installer.MANIFEST])}
                    raise Refused('legacy_installation_present')
                mcp = (_mcp_plan(fd, removing, root) if register_mcp and target == 'claude-code' and mode not in ('check', 'upgrade', 'upgrade-preview')
                       else None)
                if removing:
                    print('AI-SDLC INIT 1')
                    print('repository: ' + json.dumps(str(root), ensure_ascii=True))
                    if not _destination_exists(fd, skill):
                        print('RESULT: NOT_INSTALLED')
                        return 0, {'ok': True, 'result': 'NOT_INSTALLED'}
                    with _directory(fd, skill.parts) as destination:
                        owned = _validate_owned_manifest(destination, installer)
                    if mode == 'uninstall-preview':
                        if mcp == 'owned':
                            print('REMOVE ' + json.dumps(MCP.as_posix()))
                        return _preview_removal(skill, owned, installer)
                    started = True
                    _remove_owned(fd, owned, installer, skill)
                    if mcp == 'owned' and _mcp_plan(fd, True) == 'owned':  # re-read: never delete a replaced file
                        os.unlink(MCP.name, dir_fd=fd)
                    print('RESULT: UNINSTALLED')
                    return 0, {'ok': True, 'result': 'UNINSTALLED'}
                if mode in ('upgrade', 'upgrade-preview'):
                    if _destination_exists(fd, skill):
                        try:
                            exists = _existing(fd, content, hashes, installer, skill)
                        except Refused:
                            with _directory(fd, skill.parts) as destination:
                                owned = _validate_owned_manifest(destination, installer)
                            for name in sorted(set(owned) - hashes.keys()):
                                print('REMOVE ' + json.dumps((skill / name).as_posix()))
                            for name in sorted(content):
                                print('INSTALL ' + json.dumps((skill / name).as_posix()))
                            if mode == 'upgrade-preview':
                                print('RESULT: PREVIEW')
                                return 0, {'ok': True, 'result': 'PREVIEW'}
                            sys.stdout.flush()
                            started = True
                            _upgrade(fd, skill, installer, content, hashes, owned)
                            print('AI-SDLC INIT 1')
                            print('repository: ' + json.dumps(str(root), ensure_ascii=True))
                            print('working tree state: UNKNOWN (not inspected)')
                            for name, data in sorted(content.items()):
                                rel = (skill / name).as_posix()
                                print('CREATE %s sha256=%s' % (json.dumps(rel, ensure_ascii=True), installer.digest(data)))
                            print('Provider discovery, permissions and task approval: UNVERIFIED')
                            print('RESULT: UPGRADED')
                            return 0, {'ok': True, 'result': 'UPGRADED', 'file_count': len(content),
                                       'manifest_sha256': installer.digest(content[installer.MANIFEST])}
                exists = _existing(fd, content, hashes, installer, skill)
                if mode == 'check' and not exists:
                    raise Refused('installation_missing')
                print('AI-SDLC INIT 1')
                print('repository: ' + json.dumps(str(root), ensure_ascii=True))
                print('working tree state: UNKNOWN (not inspected)')
                for name, data in sorted(content.items()):
                    rel = (skill / name).as_posix()
                    print('%s %s sha256=%s' % ('UNCHANGED' if exists else 'CREATE',
                                              json.dumps(rel, ensure_ascii=True), installer.digest(data)))
                print('Provider discovery, permissions and task approval: UNVERIFIED')
                if mcp:
                    _mcp_report(mcp, mode not in ('apply', 'upgrade'))
                sys.stdout.flush()
                result = 'PREVIEW'
                if mode == 'check':
                    print('RESULT: CHECK_OK')
                    result = 'CHECK_OK'
                elif exists and mcp != 'create':
                    print('RESULT: UNCHANGED')
                    result = 'UNCHANGED'
                elif mode in ('apply', 'upgrade'):
                    if mcp == 'create':
                        _mcp_create(fd)  # first: a late-appearing file is refused before anything else is written
                    started = True
                    if not exists:
                        _apply(fd, content, installer, skill)
                        if not _existing(fd, content, hashes, installer, skill):
                            raise Refused('installation_missing')
                    print('RESULT: INITIALIZED')
                    result = 'INITIALIZED'
                else:
                    print('RESULT: PREVIEW')
                # Every success path above re-validated the installation byte for byte, manifest included.
                outcome = {'ok': True, 'result': result, 'file_count': len(content),
                           'manifest_sha256': installer.digest(content[installer.MANIFEST])}
        finally:
            os.close(anchor)
        return 0, outcome
    except Exception as error:
        # Never echo OS/JSON/installer messages: they may contain untrusted bytes.
        reason = str(error) if isinstance(error, Refused) else 'validation_or_io_failure'
        sys.stderr.write('RESULT: %s reason=%s\n' % ('PARTIAL' if started else 'BLOCKED', reason))
        return (1 if started else 2), {'ok': False, 'reason': JOURNAL_REASON.get(reason, reason), 'partial': started}


_PREFERENCE_FLAGS = ('--show-defaults', '--unset') + tuple('--set-' + name for name in (
    'agent', 'permission-mode', 'check', 'artifact', 'minutes'))


def _preferences(args):
    """Show, replace or remove project defaults in the repository's local Git configuration. Nothing else is touched."""
    from . import delivery as d
    from . import mission_run as mr
    from . import protect

    try:
        values = mr._options(args, ('--repo', '--set-agent', '--set-permission-mode', '--set-minutes'),
                             ('--set-check', '--set-artifact', '--unset'), ('--show-defaults',))
        start = d.safe_path(values.get('--repo', '.'))
        repo = d.safe_path(mr._line(start, 'rev-parse', '--show-toplevel'))
        d.require((repo / '.git').is_dir() and not (repo / '.git').is_symlink(), 'NOT_A_GIT_REPOSITORY')
        wanted = {}
        for name, (key, repeatable) in protect.PROJECT_KEYS.items():
            given = values.get('--set-' + name)
            if given:
                wanted[name] = given if repeatable else [given]
        unset = set(values['--unset'])
        d.require(unset <= set(protect.PROJECT_KEYS) | {'all'}, 'USAGE')
        d.require(not wanted or not unset & (set(wanted) | {'all'}), 'USAGE')
        if wanted or unset:
            d.require(os.environ.get('KUWAKEN_SESSION') != '1', 'PROJECT_CONFIG_LOCKED_IN_SESSION')
            protect.project_defaults([['kuwaken.' + protect.PROJECT_KEYS[name][0], value]
                                      for name, items in wanted.items() for value in items])
            tracked = [p for p in mr._git(repo, 'ls-files', '-z').split('\0') if p]
            protect.artifact_patterns(wanted.get('artifact', ()), tracked)
            if 'all' in unset:
                remove = {entry[0] for entry in protect.project_entries(repo)}
            else:
                remove = {'kuwaken.' + protect.PROJECT_KEYS[name][0] for name in unset | set(wanted)}
            for key in sorted(remove):
                mr._git(repo, 'config', '--local', '--unset-all', key, ok=(0, 5))
            for name, items in wanted.items():
                for value in items:
                    mr._git(repo, 'config', '--local', '--add', 'kuwaken.' + protect.PROJECT_KEYS[name][0], value)
        entries = protect.project_entries(repo)
        sys.stdout.write('Project defaults (local Git configuration; preferences, not authorization):\n')
        for entry in entries:
            sys.stdout.write('  %s = %s\n' % (ascii(entry[0])[1:-1], ascii(entry[-1])[1:-1]))
        if not entries:
            sys.stdout.write('  none\n')
        protect.project_defaults(entries)
        if wanted or unset:
            sys.stdout.write('A mission already granted here is BLOCKED by `kw check` while these differ from what it '
                             'was authorized with.\n')
        return 0
    except (d.Rejected, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, d.Rejected) else type(exc).__name__
        sys.stderr.write('BLOCKED: %s\n' % reason + (USAGE if reason == 'USAGE' else ''))
        return 2


def main(argv):
    args = list(argv)
    if any(arg in _PREFERENCE_FLAGS for arg in args):
        return _preferences(args)
    if args in (['--help'], ['-h']):
        sys.stdout.write(USAGE)
        return 0
    if set(args) <= {'--dry-run', '--json'} and len(args) == len(set(args)):
        return _auto_initialize(preview='--dry-run' in args, as_json='--json' in args)
    parsed = _parse(args)
    if parsed is None:
        sys.stderr.write('BLOCKED: usage\n' + USAGE)
        return 2
    repo, mode, target, journal = parsed
    code, outcome = _execute(repo, mode, target)
    if journal is not None:
        _record(journal, target, outcome)
    return code
