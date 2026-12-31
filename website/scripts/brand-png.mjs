// Renders the PNG downloads, favicon sizes and social preview from the SVG files in public/brand/.
// Run after changing them (needs the Playwright Chromium used by the browser checks), naming only the outputs to rewrite:
//   node scripts/brand-png.mjs favicon            (favicon-16.png and favicon-32.png from favicon.svg)
// Outputs: symbols, wordmarks, favicon, favicon-180, social. Nothing is written without a name.
import { chromium } from '@playwright/test';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const brand = `${root}/public/brand`;
const dataUri = (path, type) => `data:${type};base64,${readFileSync(path).toString('base64')}`;
const svg = (name) => dataUri(`${brand}/${name}.svg`, 'image/svg+xml');
const outputs = ['symbols', 'wordmarks', 'favicon', 'favicon-180', 'social'];
const selected = new Set(process.argv.slice(2));
if (!selected.size || [...selected].some((name) => !outputs.includes(name))) {
  console.error(`usage: node scripts/brand-png.mjs <${outputs.join('|')}>...`);
  process.exit(2);
}

const browser = await chromium.launch(process.env.CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.CHROMIUM_EXECUTABLE_PATH } : {});
const page = await browser.newPage({ colorScheme: 'dark' });
async function render(file, width, height, body, transparent = true) {
  await page.setViewportSize({ width, height });
  await page.setContent(`<style>html,body{margin:0;background:transparent}img{display:block}</style>${body}`, { waitUntil: 'load' });
  await page.evaluate(() => document.fonts.ready);
  writeFileSync(file, await page.screenshot({ omitBackground: transparent }));
}

for (const name of ['on-dark', 'on-light', 'black', 'white']) {
  if (selected.has('symbols')) await render(`${brand}/symbol-${name}.png`, 512, 512, `<img src="${svg(`symbol-${name}`)}" width="512" height="512">`);
  if (!selected.has('wordmarks')) continue;
  const [, width] = readFileSync(`${brand}/wordmark-${name}.svg`, 'utf8').match(/viewBox="0 0 (\d+) 32"/);
  await render(`${brand}/wordmark-${name}.png`, Number(width) * 8, 256, `<img src="${svg(`wordmark-${name}`)}" height="256">`);
}
// Favicons sit on the canvas colour so they stay legible on any browser chrome. The 16 and 32px icons use the compact
// optical variant in favicon.svg; the 180px icon keeps the detailed geometric symbol.
const favicon = (size, inner, source) => render(`${brand}/favicon-${size}.png`, size, size,
  `<div style="width:${size}px;height:${size}px;display:grid;place-items:center;background:#080F1C"><img src="${svg(source)}" width="${inner}" height="${inner}"></div>`, false);
if (selected.has('favicon')) for (const size of [16, 32]) await favicon(size, size, 'favicon');
if (selected.has('favicon-180')) await favicon(180, 132, 'symbol-geo-on-dark');
const font = selected.has('social') ? dataUri(`${root}/node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2`, 'font/woff2') : '';
// Open Graph card (1200x630) and GitHub repository social preview (1280x640) share one layout.
for (const [file, width, height] of selected.has('social') ? [[`${root}/public/social-card.png`, 1200, 630], [`${brand}/github-social-preview.png`, 1280, 640]] : []) {
  const loop = [['Start', 'you type YES', '#4DA3FF'], ['Work', 'your agent', '#18D4FF'], ['Verify', 'kw check', '#3DD68C'], ['Gate 2', 'you decide', '#F2B84B'], ['Close', 'you type YES', '#4DA3FF']]
    .map(([n, d, c]) => `<div style="border-top-color:${c}"><b>${n}</b><i>${d}</i></div>`).join('<s>→</s>');
  await render(file, width, height, `<style>@font-face{font-family:I;src:url(${font});font-weight:100 900}
  main{width:${width}px;height:${height}px;box-sizing:border-box;padding:64px 72px;display:flex;flex-direction:column;justify-content:space-between;background:#080F1C;font-family:I;color:#A9BDD6}
  h1{margin:0;font-size:74px;line-height:1.1;letter-spacing:-.04em;font-weight:650;color:#E6F4FF}h1 em{font-style:normal;color:#18D4FF;display:block}p{margin:0;font-size:26px}
  nav{display:flex;align-items:center;justify-content:space-between}nav div{width:176px;padding:16px 0 18px;border:1px solid #223049;border-top:4px solid;border-radius:12px;text-align:center;background:#0C1628}
  b{display:block;font-size:28px;color:#E6F4FF;font-weight:600}i{display:block;font-style:normal;font-size:19px;margin-top:4px}s{text-decoration:none;font-size:26px;color:#5B708E}</style>
  <main><img src="${svg('wordmark-geo-on-dark')}" height="60" style="align-self:flex-start"><h1>Trust the evidence,<em>not the claim.</em></h1><nav>${loop}</nav>
  <p>Evidence before acceptance · Open source · Experimental</p></main>`, false);
}
await browser.close();
console.log('rendered');
