"""Terminal-compatible 24x24 Kuwa mascot renderer (stdlib only, zero runtime dependencies).

Supports:
- ANSI RGB half-block (`▀`) rendering (24 columns x 12 rows)
- ANSI 256-color fallback
- Monochrome ASCII fallback
- Plain / NO_COLOR / non-TTY fallback (never emits ANSI escapes when NO_COLOR is set or non-TTY)
"""

import os
import sys

KUWA_24_HALF = (
    '......WWW...',
    '.....WWEC...',
    '....WWEW....',
    '...WWEW.....',
    '...WWEWWW...',
    '...WWEBEW...',
    '...WWEEWW...',
    '....WWBEWW..',
    '.....WWB.CEE',
    '.W...WWBWWWL',
    '.WW..WWWWWWL',
    '..WW.WWKWWWL',
    '..LWBBWLLWWL',
    '...BBBCCCLBD',
    '.WW.BBCCCBDD',
    'WW..B.EEECBD',
    'W..WW.BEEEE.',
    '...W..BEEEE.',
    '..WW..BBEEE.',
    '..W...BBBEE.',
    '.WW....BBBE.',
    '.W......BBB.',
    '.........BB.',
    '..........B.',
)

RGB = {
    'W': (230, 244, 255),
    'L': (156, 200, 245),
    'C': (24, 212, 255),
    'E': (0, 140, 255),
    'B': (14, 79, 209),
    'D': (13, 29, 54),
    'K': (8, 15, 28),
}

ANSI256 = {'W': 195, 'L': 153, 'C': 45, 'E': 33, 'B': 26, 'D': 17, 'K': 16}
ASCII_MAP = {'W': '#', 'L': '+', 'C': '*', 'E': '=', 'B': ':', 'D': '.', 'K': '@', '.': ' '}


def _full_grid():
    return [row + row[::-1] for row in KUWA_24_HALF]


def render_kuwa(mode='auto', no_color=None, is_tty=None):
    """Render the 24x24 Kuwa stag beetle for terminal display.

    Modes: 'auto', 'rgb', 'ansi256', 'ascii', 'plain' (returns empty string).
    """
    if no_color is None:
        no_color = bool(os.environ.get('NO_COLOR'))
    if is_tty is None:
        is_tty = bool(getattr(sys.stdout, 'isatty', lambda: False)())

    if mode == 'plain':
        return ''
    if mode == 'auto':
        if no_color or not is_tty:
            mode = 'ascii'
        else:
            mode = 'rgb'
    if (no_color or not is_tty) and mode in ('rgb', 'ansi256'):
        mode = 'ascii'

    grid = _full_grid()
    if mode == 'ascii':
        lines = []
        for y in range(0, len(grid), 2):
            lines.append(''.join(ASCII_MAP[ch] for ch in grid[y]))
        return '\n'.join(lines) + '\n'

    lines = []
    for y in range(0, len(grid), 2):
        top_row, bot_row = grid[y], grid[y + 1]
        parts = []
        for t, b in zip(top_row, bot_row):
            if t == '.' and b == '.':
                parts.append(' ')
            elif mode == 'rgb':
                fg = f'38;2;{RGB[t][0]};{RGB[t][1]};{RGB[t][2]}' if t != '.' else '39'
                bg = f'48;2;{RGB[b][0]};{RGB[b][1]};{RGB[b][2]}' if b != '.' else '49'
                ch = '▀' if t != '.' else '▄'
                if t == '.':
                    fg, bg = f'38;2;{RGB[b][0]};{RGB[b][1]};{RGB[b][2]}', '49'
                parts.append(f'\x1b[{fg};{bg}m{ch}\x1b[0m')
            else:
                if t != '.' and b != '.':
                    parts.append(f'\x1b[38;5;{ANSI256[t]};48;5;{ANSI256[b]}m▀\x1b[0m')
                elif t != '.':
                    parts.append(f'\x1b[38;5;{ANSI256[t]}m▀\x1b[0m')
                else:
                    parts.append(f'\x1b[38;5;{ANSI256[b]}m▄\x1b[0m')
        lines.append(''.join(parts))
    return '\n'.join(lines) + '\n'
