"""Maintenance restrictions for GHSA-5hj5-xmjj-r779 and GHSA-4p2r-qg5r-v8h6. No option re-enables anything."""
import os
from pathlib import Path

HEADLESS = 'HEADLESS_AGENT_DISABLED'          # GHSA-5hj5-xmjj-r779
DELIVERY = 'AUTHENTICATED_DELIVERY_DISABLED'  # GHSA-4p2r-qg5r-v8h6
CODEX_IMPLEMENT = 'CODEX_IMPLEMENT_DISABLED'  # the policy check accepts read grants outside the repository
_FALLBACK_PATH = os.pathsep.join(('/usr/bin', '/bin'))


def _checkouts(argv):
    """Every Git checkout around the working directory or a directory argument, except the home directory and above."""
    home = Path(os.path.realpath(os.path.expanduser('~')))
    found = set()
    for item in ['.', *argv]:
        if item.startswith('--') and '=' in item:
            item = item.split('=', 1)[1]
        item = os.path.expanduser(item)
        if not os.path.isdir(item):
            continue
        start = Path(os.path.realpath(item))
        for candidate in (start, *start.parents):
            if candidate != home and candidate not in home.parents and os.path.exists(candidate / '.git'):
                found.add(candidate)
    return found


def restrict_path(argv):
    """Drop PATH entries that are relative or inside a checkout. Returns how many were dropped."""
    value = os.environ.get('PATH')
    if value is None:
        os.environ['PATH'] = _FALLBACK_PATH
        return 0
    roots = _checkouts(argv)
    entries = value.split(os.pathsep)
    kept = []
    for entry in entries:
        if not os.path.isabs(entry):
            continue
        real = Path(os.path.realpath(entry))
        if not any(real == root or root in real.parents for root in roots):
            kept.append(entry)
    dropped = len(entries) - len(kept)
    if dropped:
        # An empty PATH would make the working directory searchable again.
        os.environ['PATH'] = os.pathsep.join(kept) or _FALLBACK_PATH
    return dropped
