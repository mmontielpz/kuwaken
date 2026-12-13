// Inline copies of the KUWAKEN brand files, recoloured with theme variables so one copy serves both themes.
import { read } from './canonical.mjs';

// Map KUWAKEN on-dark wordmark tokens to theme-aware CSS variables (Obsidian + Cobalt on light; Titanium + Ice Cyan on dark).
const themed = {
  '#E6F4FF': '--sl-color-white',
  '#18D4FF': '--site-accent',
  '#8CA3BF': '--sl-color-gray-3',
};
export const themeSvg = (svg) =>
  svg.replace(/(fill|stroke)="(#[0-9A-Fa-f]{6})"/g, (match, attribute, hex) => {
    const variable = themed[hex.toUpperCase()];
    return variable ? `style="${attribute}:var(${variable})"` : match;
  });
const inline = (name) => themeSvg(read(`website/public/brand/${name}-on-dark.svg`));

export const lockup = inline('wordmark-geo');

export const colors = [
  { name: 'Obsidian', hex: '#080F1C', use: 'Dark canvas background' },
  { name: 'Deep Navy', hex: '#0D1D36', use: 'Dark panels and surfaces' },
  { name: 'Cobalt', hex: '#0E4FD1', use: 'Primary brand and light accent' },
  { name: 'Electric Blue', hex: '#008CFF', use: 'Interactive highlights' },
  { name: 'Ice Cyan', hex: '#18D4FF', use: 'Dark-mode accent and wordmark KEN' },
  { name: 'Titanium', hex: '#E6F4FF', use: 'Primary text and armor on dark' },
  { name: 'Success', hex: '#3DD68C', use: 'Verified / PASS state' },
  { name: 'Warning', hex: '#F2BE55', use: 'Review / PARTIAL state' },
  { name: 'Error', hex: '#F87171', use: 'Blocked / error state' },
  { name: 'Muted', hex: '#8CA3BF', use: 'Secondary text on dark' },
];
