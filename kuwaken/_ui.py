"""Minimal terminal rendering helpers (stdlib only, Python 3.9+, no network).

Semantic icons and ANSI colors are emitted ONLY on interactive TTY streams when NO_COLOR is unset
and TERM is not 'dumb'. Piped/non-TTY output remains plain text without ANSI escapes.
"""

import json
import os
import sys

# Semantic statuses -> (symbol, ANSI color code)
_STYLES = {
    'ok': ('\u2713', '32'),      # green check
    'fail': ('\u2717', '31'),    # red cross
    'warn': ('!', '33'),         # amber warning
    'muted': ('\u00b7', '2'),    # dim neutral/inactive
}


def use_color(stream=None):
    """True when ANSI color and semantic icons should be rendered on `stream`."""
    target = sys.stdout if stream is None else stream
    if os.environ.get('NO_COLOR', ''):
        return False
    if os.environ.get('TERM', '') == 'dumb':
        return False
    if os.environ.get('FORCE_COLOR', ''):
        return True
    try:
        return bool(target.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def prefix(kind, stream=None):
    """Return a semantic prefix for `kind` on color-capable TTYs, or empty string on plain pipes."""
    if not use_color(stream):
        return ''
    symbol, code = _STYLES.get(kind, ('', ''))
    if not symbol:
        return ''
    return '\x1b[%sm%s\x1b[0m ' % (code, symbol)


def format_line(kind, text, stream=None):
    """Prefix `text` with a semantic marker when rendering to a color-capable TTY."""
    return prefix(kind, stream) + text


def dump_json(payload):
    """Deterministic ASCII-safe JSON serialization with trailing newline."""
    return json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True) + '\n'
