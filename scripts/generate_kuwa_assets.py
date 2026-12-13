#!/usr/bin/env python3
"""Deterministic generator for original KUWAKEN ("Kuwa") production brand assets.

Provenance:
- Original geometric/pixel-art robotic stag beetle ("Kuwa") authored from scratch
  following KUWAKEN-deploy/design/BRAND.md and design/tokens.json (D01-D07).
- Full symmetrical beetle silhouette: 2 curved mandibles with inner teeth, armored
  titanium head with cobalt crest and eyes, ice-cyan shoulder vents, segmented split
  electric-blue/cobalt elytra tapering to a V-point, and 6 symmetrical armored legs.
- Zero third-party artwork, zero raster tracing, zero pink/purple, zero external fonts.
- Generates:
  * Master vector SVGs & PNGs: website/public/brand/symbol-{on-dark,on-light,black,white}.{svg,png}
  * Horizontal wordmarks:      website/public/brand/wordmark-{on-dark,on-light,black,white}.{svg,png}
  * Native pixel sprites:      website/public/brand/mascot/kuwa-{16,24,32,64}.{svg,png}
  * Optimized WebP hero:       website/public/brand/mascot/kuwa-hero.webp
  * Canonical design tokens:   website/public/brand/tokens.json, website/src/styles/tokens.css
"""

from pathlib import Path
import json
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
BRAND_DIR = ROOT / 'website' / 'public' / 'brand'
MASCOT_DIR = BRAND_DIR / 'mascot'
STYLES_DIR = ROOT / 'website' / 'src' / 'styles'

TOKENS = {
    'brand': {
        'obsidian': '#080F1C',
        'deepNavy': '#0D1D36',
        'cobalt': '#0E4FD1',
        'electricBlue': '#008CFF',
        'iceCyan': '#18D4FF',
        'titanium': '#E6F4FF',
    },
    'semantic': {
        'success': '#3DD68C',
        'warning': '#F2BE55',
        'error': '#F87171',
        'muted': '#8CA3BF',
        'border': '#263B55',
    },
    'typography': {
        'heading': 'Space Grotesk',
        'body': 'Inter',
        'mono': 'JetBrains Mono',
    },
}

# Palette key:
# '.' transparent
# 'W' titanium white (#E6F4FF)
# 'L' light steel blue (#9CC8F5)
# 'C' ice cyan (#18D4FF)
# 'E' electric blue (#008CFF)
# 'B' cobalt (#0E4FD1)
# 'D' deep navy outline/seam (#0D1D36)
# 'K' obsidian dark (#080F1C)

PALETTES = {
    'on-dark': {
        'W': '#E6F4FF', 'L': '#9CC8F5', 'C': '#18D4FF',
        'E': '#008CFF', 'B': '#0E4FD1', 'D': '#0D1D36', 'K': '#080F1C',
    },
    'on-light': {
        'W': '#D8E9FA', 'L': '#7AAEE6', 'C': '#0099D6',
        'E': '#0070DD', 'B': '#0B3FA8', 'D': '#0D1D36', 'K': '#080F1C',
    },
    'black': {
        'W': '#080F1C', 'L': '#080F1C', 'C': '#080F1C',
        'E': '#080F1C', 'B': '#080F1C', 'D': '#080F1C', 'K': '#080F1C',
    },
    'white': {
        'W': '#FFFFFF', 'L': '#FFFFFF', 'C': '#FFFFFF',
        'E': '#FFFFFF', 'B': '#FFFFFF', 'D': '#FFFFFF', 'K': '#FFFFFF',
    },
}

# Half-grids (left half, mirrored horizontally for exact bilateral symmetry).
# Every grid has 2 curved mandibles, armored head, cyan collar vents, split shell, and 6 legs (3 pairs).

KUWA_16_HALF = [
    '....WW..',
    '...WEC..',
    '..WEW...',
    '..WEBW..',
    '..WEWW..',
    '...WBWEC',
    'W..WWWWL',
    'WW.WKWWL',
    '.WBLCCLD',
    '..BLCCBD',
    'WW.BEEE.',
    'W.BBEEC.',
    '.WW.BEE.',
    '.W..BBE.',
    '.....BB.',
    '......B.',
]

KUWA_24_HALF = [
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
]

KUWA_32_HALF = [
    '........WWWW....',
    '.......WWWEW....',
    '......WWEEW.....',
    '.....WWEEW......',
    '....WWEEBW......',
    '....WWEEBWWWW...',
    '....WWEEBBEEW...',
    '....WWEEBBWW....',
    '.....WWEEBWW....',
    '......WWEBBW....',
    '.......WWBB.CCEE',
    '..W....WWBWWWWWL',
    '..WW...WWWWWWWWL',
    '...WW..WWWKWWWWL',
    '...WWL.WWWKWWWWL',
    '....WWBWWLLLLWWL',
    '....BBBWCCCCLBBK',
    '..WW.BBBCCCCBBKK',
    '.WW..BB.CCCCBBKK',
    'WW...BB.EEEECCBD',
    'W...WWB.EEEEEEBD',
    '....WW..BEEEEECD',
    '...WW...BEEEEECD',
    '...W....BBEEEEED',
    '..WW....BBEEEEED',
    '..W.....BBBEEEED',
    '..W......BBBEEED',
    '..........BBBEED',
    '...........BBBED',
    '............BBBD',
    '.............BBB',
    '..............BB',
]


def mirror_grid(half_rows):
    return [row + row[::-1] for row in half_rows]


def upscale_grid(grid, factor):
    out = []
    for row in grid:
        expanded = ''.join(ch * factor for ch in row)
        for _ in range(factor):
            out.append(expanded)
    return out


def hex_to_rgba(h):
    h = h.lstrip('#')
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)


def grid_to_svg(grid, palette, view_w=None, view_h=None, offset_x=0, offset_y=0):
    h = len(grid)
    w = len(grid[0])
    vw = view_w or w
    vh = view_h or h
    rects = []
    for y, row in enumerate(grid):
        x = 0
        while x < w:
            ch = row[x]
            if ch == '.':
                x += 1
                continue
            x2 = x + 1
            while x2 < w and row[x2] == ch:
                x2 += 1
            color = palette[ch]
            rects.append(f'<rect x="{x + offset_x}" y="{y + offset_y}" width="{x2 - x}" height="1" fill="{color}"/>')
            x = x2
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}" width="{vw}" height="{vh}" role="img" aria-label="KUWAKEN" shape-rendering="crispEdges">'
        + ''.join(rects)
        + '</svg>\n'
    )


def grid_to_image(grid, palette, target_size):
    h = len(grid)
    w = len(grid[0])
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    px = img.load()
    for y, row in enumerate(grid):
        for x, ch in enumerate(row):
            if ch != '.':
                px[x, y] = hex_to_rgba(palette[ch])
    if (w, h) != (target_size, target_size):
        img = img.resize((target_size, target_size), Image.Resampling.NEAREST)
    return img


# Bold 5x7 geometric pixel font for horizontal wordmark "KUWAKEN" (pure rects, zero <text>).
FONT_5X7 = {
    'K': ['10001', '10010', '10100', '11000', '10100', '10010', '10001'],
    'U': ['10001', '10001', '10001', '10001', '10001', '10001', '01110'],
    'W': ['10001', '10001', '10001', '10101', '10101', '11011', '10001'],
    'A': ['01110', '10001', '10001', '11111', '10001', '10001', '10001'],
    'E': ['11111', '10000', '10000', '11110', '10000', '10000', '11111'],
    'N': ['10001', '11001', '10101', '10011', '10001', '10001', '10001'],
}


def build_wordmark(variant):
    """Build horizontal lockup: 32x32 Kuwa icon + KUWA + KEN on viewBox 0 0 144 32."""
    icon = mirror_grid(KUWA_32_HALF)
    pal = PALETTES[variant]
    if variant == 'on-dark':
        kuwa_col, ken_col = '#E6F4FF', '#18D4FF'
    elif variant == 'on-light':
        kuwa_col, ken_col = '#080F1C', '#0E4FD1'
    elif variant == 'black':
        kuwa_col, ken_col = '#080F1C', '#080F1C'
    else:
        kuwa_col, ken_col = '#FFFFFF', '#FFFFFF'

    vw, vh = 144, 32
    rects = []
    # Icon at x=0..31, y=0..31
    for y, row in enumerate(icon):
        x = 0
        while x < 32:
            ch = row[x]
            if ch == '.':
                x += 1
                continue
            x2 = x + 1
            while x2 < 32 and row[x2] == ch:
                x2 += 1
            rects.append((x, y, x2 - x, 1, pal[ch]))
            x = x2

    # Letters scaled 2x2 pixels (each glyph 10x14, 4px gap) starting at x=40, y=9
    word = 'KUWAKEN'
    cx = 40
    cy = 9
    for idx, letter in enumerate(word):
        col = kuwa_col if idx < 4 else ken_col
        glyph = FONT_5X7[letter]
        for gy, grow in enumerate(glyph):
            for gx, bit in enumerate(grow):
                if bit == '1':
                    rects.append((cx + gx * 2, cy + gy * 2, 2, 2, col))
        cx += 14

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}" width="{vw}" height="{vh}" role="img" aria-label="KUWAKEN" shape-rendering="crispEdges">'
        + ''.join(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}"/>' for x, y, w, h, c in rects)
        + '</svg>\n'
    )

    # Render crisp PNG at (vw*8, 256) = (1152, 256) matching static.test.mjs invariant
    scale = 8
    img = Image.new('RGBA', (vw * scale, vh * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for x, y, w, h, c in rects:
        draw.rectangle([x * scale, y * scale, (x + w) * scale - 1, (y + h) * scale - 1], fill=hex_to_rgba(c))
    return svg, img


def main():
    BRAND_DIR.mkdir(parents=True, exist_ok=True)
    MASCOT_DIR.mkdir(parents=True, exist_ok=True)
    STYLES_DIR.mkdir(parents=True, exist_ok=True)

    g16 = mirror_grid(KUWA_16_HALF)
    g24 = mirror_grid(KUWA_24_HALF)
    g32 = mirror_grid(KUWA_32_HALF)
    g64 = upscale_grid(g32, 2)

    # 1. Master symbol variants (viewBox 0 0 32 32 + 512x512 PNGs)
    for variant in ('on-dark', 'on-light', 'black', 'white'):
        pal = PALETTES[variant]
        (BRAND_DIR / f'symbol-{variant}.svg').write_text(grid_to_svg(g32, pal), encoding='utf-8')
        grid_to_image(g32, pal, 512).save(BRAND_DIR / f'symbol-{variant}.png', format='PNG', optimize=True)

        w_svg, w_img = build_wordmark(variant)
        (BRAND_DIR / f'wordmark-{variant}.svg').write_text(w_svg, encoding='utf-8')
        w_img.save(BRAND_DIR / f'wordmark-{variant}.png', format='PNG', optimize=True)

    # 2. Favicons and social images belong to Brand V2: website/scripts/brand-png.mjs renders them.

    # 3. Native transparent pixel-art sprites at 16, 24, 32, 64 + WebP hero
    for size, grid in ((16, g16), (24, g24), (32, g32), (64, g64)):
        (MASCOT_DIR / f'kuwa-{size}.svg').write_text(grid_to_svg(grid, PALETTES['on-dark']), encoding='utf-8')
        grid_to_image(grid, PALETTES['on-dark'], size).save(MASCOT_DIR / f'kuwa-{size}.png', format='PNG', optimize=True)
    grid_to_image(g32, PALETTES['on-dark'], 512).save(MASCOT_DIR / 'kuwa-hero.webp', format='WEBP', lossless=True)

    # 5. Canonical design tokens
    (BRAND_DIR / 'tokens.json').write_text(json.dumps(TOKENS, indent=2) + '\n', encoding='utf-8')
    tokens_css = (
        ':root {\n'
        '  --kuwa-bg: #080F1C;\n'
        '  --kuwa-surface: #0D1D36;\n'
        '  --kuwa-primary: #0E4FD1;\n'
        '  --kuwa-accent: #008CFF;\n'
        '  --kuwa-cyan: #18D4FF;\n'
        '  --kuwa-text: #E6F4FF;\n'
        '  --kuwa-muted: #8CA3BF;\n'
        '  --kuwa-border: #263B55;\n'
        '  --kuwa-success: #3DD68C;\n'
        '  --kuwa-warning: #F2BE55;\n'
        '  --kuwa-error: #F87171;\n'
        '}\n'
    )
    (STYLES_DIR / 'tokens.css').write_text(tokens_css, encoding='utf-8')
    print('GENERATED_KUWA_ASSETS_OK')


if __name__ == '__main__':
    main()
