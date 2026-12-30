// Checks on the built output and its claims. Run after `npm run build`.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { basePath, docsPages, repoUrl, siteOrigin } from '../src/lib/links.mjs';
import { exampleOutput } from '../scripts/example-output.mjs';
import { colors as brandColors } from '../src/lib/brand.mjs';

const dist = resolve('dist');
const repo = resolve('..');
const walk = (dir) => readdirSync(dir, { withFileTypes: true })
  .flatMap((e) => (e.isDirectory() ? walk(join(dir, e.name)) : [join(dir, e.name)]));
const files = walk(dist);
const pages = files.filter((f) => f.endsWith('.html')).map((f) => ({ file: f, html: readFileSync(f, 'utf8') }));
const home = pages.find((p) => p.file === join(dist, 'index.html')).html;
// One pass: replacing entity by entity would decode text such as `&#x26;amp;` twice.
const entities = { amp: '&', '#38': '&', '#39': "'", quot: '"' };
const decode = (s) => s.replace(/&(#x[0-9a-fA-F]+|#38|#39|amp|quot);/g,
  (_, name) => (name.startsWith('#x') ? String.fromCodePoint(parseInt(name.slice(2), 16)) : entities[name]));
const textOf = (html) => decode(html.replace(/<(script|style)[\s\S]*?<\/\1>/g, ' ').replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ');
const text = textOf(home);
const attrs = (html) => [...html.matchAll(/<(\w+)[^>]*?\s(href|src)="([^"]*)"/g)].map((m) => ({ tag: m[1], attr: m[2], value: decode(m[3]) }));
const slug = (heading) => heading.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').trim().replace(/\s/g, '-');

test('entities are decoded exactly once', () => {
  assert.equal(decode('&#x26;amp; &amp;#39; &#x3C;a&#38;b&#39; &quot;'), '&amp; &#39; <a&b\' "');
});

test('local links and assets carry the base path and exist', () => {
  let checked = 0;
  for (const page of pages) {
    for (const { value } of attrs(page.html)) {
      if (/^(https?:|mailto:|data:)/.test(value)) continue;
      if (value.startsWith('#')) {
        assert.ok(page.html.includes(`id="${value.slice(1)}"`), `${page.file}: missing anchor ${value}`);
        continue;
      }
      assert.ok(value.startsWith(`${basePath}/`), `${page.file}: ${value} lacks the base path`);
      const path = join(dist, value.slice(basePath.length).split(/[?#]/)[0]);
      const target = existsSync(path) && statSync(path).isDirectory() ? join(path, 'index.html') : path;
      assert.ok(existsSync(target), `${page.file}: ${value} does not exist`);
      const anchor = value.split('#')[1];
      if (anchor) assert.ok(readFileSync(target, 'utf8').includes(`id="${anchor}"`), `${page.file}: missing anchor in ${value}`);
      checked += 1;
    }
  }
  assert.ok(checked > 5);
});

const styles = (html) => [...html.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => m[1]).join('\n');

test('stylesheet asset references carry the base path', () => {
  const sheets = [...files.filter((f) => f.endsWith('.css')).map((f) => [f, readFileSync(f, 'utf8')]), ...pages.map((p) => [p.file, styles(p.html)])];
  let checked = 0;
  for (const [file, css] of sheets) {
    for (const [, url] of css.matchAll(/url\(["']?([^"')]+)/g)) {
      if (/^(data:|#)/.test(url)) continue;
      assert.ok(url.startsWith(`${basePath}/`), `${file}: ${url}`);
      assert.ok(existsSync(join(dist, url.slice(basePath.length))), `${file}: ${url} does not exist`);
      checked += 1;
    }
  }
  assert.ok(checked > pages.length);
});

test('every page carries its screen styles, so a failed or stale stylesheet cannot leave it unstyled', () => {
  for (const { file, html } of pages) {
    for (const [link] of html.matchAll(/<link [^>]*rel="stylesheet"[^>]*>/g)) assert.match(link, /media="print"/, `${file}: ${link}`);
    const css = styles(html);
    assert.match(css, /@layer starlight/, file);
    assert.match(css, /--site-accent/, file);
    assert.match(css, /\.no-layers/, file);
    assert.ok(html.includes("classList.add('no-layers')"), file);
    // Range syntax such as (width>=50em) is ignored by browsers released before 2022 to 2023.
    assert.doesNotMatch(css, /@media[^{]*\((?:width|height)\s*[<>]/, file);
  }
});

test('repository links point to existing files and headings', () => {
  const links = pages.flatMap((p) => attrs(p.html)).filter((a) => a.value.startsWith(`${repoUrl}/blob/main/`));
  assert.ok(links.length >= 8);
  for (const { value } of links) {
    const [path, anchor] = value.slice(`${repoUrl}/blob/main/`.length).split('#');
    assert.ok(existsSync(join(repo, path)), `missing repository file ${path}`);
    if (anchor) {
      const slugs = readFileSync(join(repo, path), 'utf8').split('\n').filter((l) => /^#+ /.test(l)).map((l) => slug(l.replace(/^#+ /, '')));
      assert.ok(slugs.includes(anchor), `missing heading #${anchor} in ${path}`);
    }
  }
});

test('nothing is loaded from another origin and there is no analytics', () => {
  for (const page of pages) {
    for (const { tag, value } of attrs(page.html)) {
      if (tag !== 'a' && /^https?:/.test(value)) assert.ok(value.startsWith(siteOrigin), `${page.file}: external ${tag} ${value}`);
    }
    assert.doesNotMatch(page.html, /googletagmanager|google-analytics|plausible|fonts\.googleapis/);
  }
});

test('version and status come from the repository', () => {
  const version = readFileSync(join(repo, 'pyproject.toml'), 'utf8').match(/^version = "([^"]+)"/m)[1];
  assert.ok(text.includes(version));
  assert.match(text, /Experimental/);
  assert.match(text, /no fixed release/i);
});

test('compatibility statements match the repository records', () => {
  const page = pages.find((p) => p.file === join(dist, 'docs', 'compatibility', 'index.html'));
  const shown = textOf(page.html);
  for (const id of ['claude-code', 'codex', 'agy', 'copilot']) {
    const record = JSON.parse(readFileSync(join(repo, `adapters/agents/${id}/provider-adapter.json`), 'utf8'));
    assert.ok(shown.includes(record.provider_version.observed), `${id} observed version`);
  }
  // Versions and revisions are evidence: each is required in the record that owns it, and the README links to the matrix.
  for (const [path, values] of [
    ['docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md', ['2.1.333', '0.172.0', '1.5.22', '1.0.117']],
    ['QUALIFICATION_MATRIX.md', ['2.1.333', '0.172.0', 'e0ef88c1', '0.174.0', 'S3-EXPERIMENTAL-E2E-SUMMARY.md']],
  ]) {
    const record = readFileSync(join(repo, path), 'utf8');
    for (const value of values) assert.ok(record.includes(value), `${path} evidence ${value}`);
  }
  const readme = readFileSync(join(repo, 'README.md'), 'utf8');
  for (const statement of ['](QUALIFICATION_MATRIX.md)', 'not a sandbox', 'deep qualification has not been run', 'no benchmark has been run', 'not yet enabled']) {
    assert.ok(readme.includes(statement), `README states or links: ${statement}`);
  }
  assert.ok(!readme.includes('blob/main/BENCHMARK_PROTOCOL.md'), 'broken root BENCHMARK_PROTOCOL link removed');
  assert.ok(!shown.includes('Neither is tested'), 'Google provider row reconciled with Antigravity ST-03 observation');
  assert.ok(shown.includes('S3 disposable local-delivery E2E PASS'), 'S3 summary on compatibility page');
  assert.ok(shown.includes('Automated GitHub PR/CI mission delivery: NOT TESTED'), 'S3 GitHub mission boundary stated');
  for (const evidence of ['2.1.329', 'Earlier bundle', 'c3a31d8', '9318309', 'e0ef88c1']) {
    assert.ok(shown.includes(evidence), `missing evidence context: ${evidence}`);
  }
  for (const statement of ['Observed (ST-03', 'Deep qualification: NOT RUN', 'No fixed or stable release is published', 'belongs to an unrelated project', 'calls no model', 'The website version is not a framework release']) {
    assert.ok(shown.includes(statement), `missing: ${statement}`);
  }
  assert.ok(shown.includes(JSON.parse(readFileSync('package.json', 'utf8')).version));
  assert.match(page.html, /<code data-revision[^>]*>[0-9a-f]{12}<\/code>|Revision not recorded\./);
});

test('required limitations are stated', () => {
  const shownOn = (slug) => textOf(pages.find((p) => p.file === join(dist, ...(slug ? ['docs', slug] : []), 'index.html')).html);
  // Each limitation is required on the page that owns it; the homepage keeps the ones a first reader needs.
  for (const [slug, statements] of [
    ['', ['No benchmark has been run', 'it is not a sandbox', 'is not a plugin and does not run it', 'nothing is published to a package index', 'Tested on Linux only']],
    ['framework', ['does not sandbox or confine an agent']],
    ['methodology', ['Today, work is human-supervised']],
    ['security', ['there is no fixed release', 'GHSA-5hj5-xmjj-r779', 'GHSA-4p2r-qg5r-v8h6', 'What to do now']],
    ['installation', ['there is no fixed release', 'Not verified.', 'There is no plugin or editor extension', 'No tested integration']],
    ['examples', ['Documented workflow']],
  ]) for (const statement of statements) assert.ok(shownOn(slug).includes(statement), `${slug || 'home'} missing: ${statement}`);
  // The detail behind these summaries lives in the canonical documents the page links to.
  for (const path of ['QUALIFICATION_MATRIX.md']) assert.ok(home.includes(`${repoUrl}/blob/main/${path}`), path);
});

test('the verification excerpts are the real output of the bounded example', () => {
  const { outputs, demo } = exampleOutput();
  for (const [name, output] of Object.entries(outputs)) {
    assert.equal(readFileSync(`src/data/verify-${name}.txt`, 'utf8'), output, `${name}: run node scripts/example-output.mjs --write`);
  }
  assert.deepEqual(JSON.parse(readFileSync('src/data/demo.json', 'utf8')), demo, 'demo data: run node scripts/example-output.mjs --write');
});

test('the demonstration is labelled, and its statements about the example hold', () => {
  for (const statement of ['Demonstration', 'Not an app or an agent runtime', 'It is not acceptance', 'the two existing tests do not try a missing name']) {
    assert.ok(text.includes(statement), `missing: ${statement}`);
  }
  assert.doesNotMatch(readFileSync(join(repo, 'examples/first-five-minutes/tests/test_greeter.py'), 'utf8'), /None|greet\(\)/);
});

test('third-party logos are the recorded official files, used locally, with their terms', () => {
  const assets = JSON.parse(readFileSync('src/data/assets.json', 'utf8'));
  assert.deepEqual(readdirSync('public/ecosystem').sort(), assets.used.map((a) => a.file.split('/').pop()).sort());
  for (const asset of assets.used) {
    assert.equal(createHash('sha256').update(readFileSync(asset.file)).digest('hex'), asset.sha256, asset.file);
    for (const key of ['owner', 'source', 'terms', 'permission', 'condition', 'use', 'retrieved']) assert.ok(asset[key], `${asset.file}: ${key}`);
    assert.doesNotMatch(readFileSync(asset.file, 'utf8'), /<script|\son\w+=|<foreignObject|href="(?!#)/, asset.file);
  }
  // The GitHub mark only appears inside links to this repository.
  const links = [...home.matchAll(/<a [^>]*href="([^"]*)"[^>]*>(?:(?!<\/a>)[\s\S])*?<\/a>/g)].filter((m) => m[0].includes('/ecosystem/github-'));
  assert.ok(links.length >= 1);
  for (const [, href] of links) assert.equal(href, repoUrl);
  assert.equal((home.match(/\/ecosystem\/github-/g) ?? []).length, links.length * 2);
});

test('logos are credited, and names without a logo carry their blocker', () => {
  const assets = JSON.parse(readFileSync('src/data/assets.json', 'utf8'));
  const compatibility = textOf(pages.find((p) => p.file === join(dist, 'docs', 'compatibility', 'index.html')).html);
  for (const credit of ['Git Logo by Jason Long', 'Creative Commons Attribution 3.0', 'Larry Ewing (lewing@isc.tamu.edu) and The GIMP', 'registered trademark of Linus Torvalds', 'Python Software Foundation']) {
    assert.ok(compatibility.includes(credit), `missing credit: ${credit}`);
  }
  for (const item of [...assets.shownAsText, ...assets.providers.shownAsText]) {
    for (const key of ['terms', 'quote', 'blocker', 'permissionRoute', 'disposition']) assert.ok(item[key], `${item.name}: ${key}`);
    assert.ok(compatibility.includes(item.name), `${item.name} is named`);
  }
});

test('every documentation page is built, linked from the homepage and searchable', () => {
  for (const { slug } of docsPages) {
    assert.ok(existsSync(join(dist, 'docs', slug, 'index.html')), slug);
    assert.ok(home.includes(`${basePath}/docs/${slug}/`), `homepage link to ${slug}`);
  }
  assert.ok(existsSync(join(dist, 'pagefind/pagefind.js')), 'search index');
});

test('every copyable command or file excerpt is made of lines from repository files', () => {
  const sources = [
    'docs/QUICKSTART.md', 'examples/small-fix/README.md', 'examples/small-fix/normalize.py',
  ].flatMap((path) => readFileSync(join(repo, path), 'utf8').split('\n'))
    .flatMap((l) => [l.trim(), l.replace(/[ \t]{2,}# .*$/, '').trim()]); // a trailing comment may be left out
  const copied = pages.flatMap((p) => [...p.html.matchAll(/data-code="([^"]*)"/g)].map((m) => decode(m[1])));
  assert.ok(copied.length >= 10);
  for (const block of copied) {
    for (const line of block.split('\n').map((l) => l.trim()).filter(Boolean)) assert.ok(sources.includes(line), `not in a repository file: ${line}`);
  }
});

test('operational records are not published', () => {
  for (const page of pages) assert.doesNotMatch(page.html, /docs\/(engineering|product)\/|EVIDENCE_INDEX|OWNER_DECISION|\bOD-\d+\b|TAKO|Private Project/, page.file);
});

const unsupportedClaims = [
  /production[- ]ready/i, /\bguarantee/i, /\bproven\b/i, /fully autonomous/i, /\bindustry[- ]leading\b/i,
  /\btrusted by\b/i, /\btestimonial/i, /\bcertified\b/i, /\b(is|the) (open )?industry standard\b/i,
  /\d+(\.\d+)?\s?(x|×)\s(faster|cheaper|more)/i, /\d+\s?%\s(faster|fewer|less|more|reduction)/i,
  /\b(sandboxes|confines|isolates) (your|the|any) (coding )?agent\b/i, /\bworks with (any|every|all) (AI )?(coding )?agents?\b/i,
  /\bautonomous acceptance\b/i, /\baccepts (changes|work) (for you|automatically)\b/i,
];
const readmeText = () => readFileSync(join(repo, 'README.md'), 'utf8');

test('unsupported claims are absent', () => {
  for (const claim of unsupportedClaims) {
    for (const page of pages) assert.doesNotMatch(textOf(page.html), claim, page.file);
    assert.doesNotMatch(readmeText(), claim, 'README.md');
  }
});

test('CI runs the website checks for every repository file the site links to', () => {
  const ci = readFileSync(join(repo, '.github/workflows/ci.yml'), 'utf8');
  const trigger = new RegExp(ci.match(/grep -qE '(\^\(website[^']+)'/)[1]);
  const linked = pages.flatMap((p) => attrs(p.html)).filter((a) => a.value.startsWith(`${repoUrl}/blob/main/`))
    .map((a) => a.value.slice(`${repoUrl}/blob/main/`.length).split('#')[0]);
  for (const path of [...linked, 'README.md', 'pyproject.toml', 'website/package.json', 'examples/small-fix/normalize.py', 'scripts/verify_scope.py', '.github/workflows/pages.yml']) assert.match(path, trigger);
});

const pngSize = (path) => { const b = readFileSync(path); assert.equal(b.toString('latin1', 1, 4), 'PNG', path); return [b.readUInt32BE(16), b.readUInt32BE(20)]; };
const variants = ['on-dark', 'on-light', 'black', 'white'];

test('brand downloads are complete, self-contained and the only published brand', () => {
  for (const variant of variants) {
    for (const kind of ['symbol', 'wordmark']) {
      const svg = readFileSync(`public/brand/${kind}-${variant}.svg`, 'utf8');
      const [, width] = svg.match(/^<svg [^>]*viewBox="0 0 (\d+) 32"/);
      assert.doesNotMatch(svg, /<text|<image|<script|href=|url\(|currentColor/, `${kind}-${variant}`);
      assert.deepEqual(pngSize(`public/brand/${kind}-${variant}.png`), kind === 'symbol' ? [512, 512] : [width * 8, 256]);
    }
  }
  for (const name of ['symbol-geo-on-dark', 'symbol-geo-on-light', 'wordmark-geo-on-dark', 'wordmark-geo-on-light']) {
    const svg = readFileSync(`public/brand/${name}.svg`, 'utf8');
    assert.match(svg, /^<svg [^>]*viewBox="0 0 \d+ 32"/, name);
    assert.doesNotMatch(svg, /<text|<image|<script|href=|url\(|currentColor/, name);
  }
  for (const size of [16, 32, 180]) assert.deepEqual(pngSize(`public/brand/favicon-${size}.png`), [size, size]);
  assert.ok(existsSync(join(dist, 'brand/favicon.svg')));
  assert.ok(home.includes(`href="${basePath}/brand/"`), 'footer link to brand assets');
  assert.ok(!files.some((f) => /strata/i.test(f)));
});

test('brand colours shown are the colours in use', () => {
  const used = [
    readFileSync('src/styles/tokens.css', 'utf8'),
    readFileSync('src/styles/theme.css', 'utf8'),
    ...['symbol-on-dark', 'wordmark-on-dark', 'symbol-on-light', 'wordmark-on-light'].map((n) => readFileSync(`public/brand/${n}.svg`, 'utf8')),
  ].join(' ').toUpperCase();
  for (const { hex } of JSON.parse(JSON.stringify(brandColors))) assert.ok(used.includes(hex), hex);
  // Regression guard (VIS-03): legacy Teal accent must not appear in active theme CSS.
  assert.doesNotMatch(readFileSync('src/styles/theme.css', 'utf8'), /#14b8a6/i);
  // Regression guard (VIS-02): brand page must not reference legacy FORGI robot mascot sprites.
  const brandHtml = readFileSync(join(dist, 'brand/index.html'), 'utf8');
  assert.doesNotMatch(brandHtml, /mascot-idle\.svg|FORGI mascot/i);
});

const routeOf = (file) => `${basePath}/${file.slice(dist.length + 1).replace(/index\.html$/, '')}`;
const meta = (html, key) => [...html.matchAll(new RegExp(`<meta (?:property|name)="${key}" content="([^"]*)"`, 'g'))].map((m) => decode(m[1]));
const published = pages.filter((p) => !p.file.endsWith('404.html'));

test('every page has its own title and description, a canonical URL and a social preview', () => {
  const seen = { title: new Set(), description: new Set() };
  for (const { file, html } of published) {
    const titles = [...html.matchAll(/<title>([^<]*)<\/title>/g)];
    assert.equal(titles.length, 1, file);
    const [description, ...extra] = meta(html, 'description');
    assert.ok(description?.length >= 25 && description.length <= 200 && !extra.length, `${file}: description "${description}"`);
    for (const [kind, value] of [['title', titles[0][1]], ['description', description]]) {
      assert.ok(!seen[kind].has(value), `${file}: repeated ${kind}`);
      seen[kind].add(value);
    }
    const url = `${siteOrigin}${routeOf(file)}`;
    assert.deepEqual([...html.matchAll(/<link rel="canonical" href="([^"]*)"/g)].map((m) => m[1]), [url], file);
    assert.deepEqual(meta(html, 'og:url'), [url], file);
    assert.equal(meta(html, 'og:title').length, 1, file);
    assert.deepEqual(meta(html, 'og:image'), [`${siteOrigin}${basePath}/social-card.png`], file);
    assert.deepEqual(meta(html, 'twitter:card'), ['summary_large_image'], file);
    assert.doesNotMatch(html, /name="robots" content="noindex/, file);
  }
  assert.deepEqual(pngSize(join(dist, 'social-card.png')), [1200, 630]);
});

test('sitemap lists exactly the published pages, robots.txt points to it and the 404 page is not indexed', () => {
  const index = readFileSync(join(dist, 'sitemap-index.xml'), 'utf8');
  const parts = [...index.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1].slice(`${siteOrigin}${basePath}/`.length));
  const listed = parts.flatMap((p) => [...readFileSync(join(dist, p), 'utf8').matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]));
  assert.deepEqual(listed.sort(), published.map((p) => `${siteOrigin}${routeOf(p.file)}`).sort());
  assert.ok(readFileSync(join(dist, 'robots.txt'), 'utf8').includes(`Sitemap: ${siteOrigin}${basePath}/sitemap-index.xml`));
  assert.match(pages.find((p) => p.file.endsWith('404.html')).html, /name="robots" content="noindex"/);
});

test('publication is manual, from main only, with pinned actions and minimal permissions', () => {
  const workflow = readFileSync(join(repo, '.github/workflows/pages.yml'), 'utf8');
  assert.match(workflow, /^on:\n  workflow_dispatch:\n    inputs:\n      release_tag:\n(        .*\n)+      correction_reason:\n(        .*\n)+\n/m);
  assert.match(workflow, /give exactly one of release_tag or correction_reason/);
  assert.match(workflow, /needs: authorize/);
  // Only the dispatched main commit is checked out; a release must point at it.
  assert.doesNotMatch(workflow, /^ +ref:/m);
  assert.ok(workflow.includes('[[ "$tagged" == "$MAIN_SHA" ]] || refuse'));
  assert.doesNotMatch(workflow, /\b(push|pull_request|schedule|workflow_run|release):|contents: write|secrets\./);
  for (const [, ref] of workflow.matchAll(/uses: (\S+)/g)) assert.match(ref, /@[0-9a-f]{40}$/);
  assert.match(workflow, /if: github\.ref == 'refs\/heads\/main'/);
  assert.deepEqual([...workflow.matchAll(/^ +([a-z-]+): (read|write)$/gm)].map((m) => `${m[1]}:${m[2]}`), ['contents:read', 'pages:write', 'id-token:write']);
});

const forbidden = [
  ['legacy primary CLI command', /\b(?:ai-sdlc|forgi)\s+(?:verify|init|baseline|doctor|result-template|status|adapter|delivery|measure|experience|--version)\b/],
  ['legacy wheel filename', /\b(?:ai_sdlc_lite|forgi_sdlc)\b/],
  ['obsolete public product name', /\b(?:AI-SDLC\s+Lite|FORGI)\b/],
  ['legacy repository or Pages URL', /(?:github\.com\/mmontielpz\/ai-sdlc-lite|mmontielpz\.github\.io\/ai-sdlc-lite)\b/],
  ['outdated qualification banner', /No agent is qualified|Not independently qualified|No support is scheduled|Smoke observed/],
  ['qualification overclaim before deep verification', /4 Linux CLI providers qualified|4 native Linux CLIs qualified|Linux x86_64 qualified|Linux qualified \(ST-03\)|Linux qualified \(G3\/G10\)/],
  ['unsupported PyPI install command', /\bpip install kuwaken\b/],
  ['retired command name', /(?<![-./\w])(?<!-m )kuwaken (init|verify|baseline|doctor)\b/],
];

test('rendered HTML enforces canonical KUWAKEN identity, CLI commands, URLs, and README consistency', () => {
  for (const { file, html } of pages) {
    const rendered = textOf(html);
    for (const [label, pattern] of forbidden) {
      assert.doesNotMatch(rendered, pattern, `${file} contains ${label}`);
    }
  }
  const readme = readmeText();
  for (const [label, pattern] of forbidden) assert.doesNotMatch(readme, pattern, `README.md contains ${label}`);
  for (const phrase of ['Engineering the agentic era.', 'Your AI. Your workflow. One quality gate.']) {
    assert.ok(text.includes(phrase), `homepage missing: ${phrase}`);
    assert.ok(readme.includes(phrase), `README missing: ${phrase}`);
  }
  const examples = textOf(pages.find((p) => p.file === join(dist, 'docs', 'examples', 'index.html')).html);
  assert.ok(examples.includes('kw verify --repo repo'), 'interactive outcome shows the current command');
});

// Negative controls: the bans above must reject each of these, or they prove nothing.
test('the claim bans reject unsupported statements', () => {
  const rejected = [
    'KUWAKEN is production-ready.', 'We guarantee correct code.', 'A proven method.', 'Fully autonomous delivery.',
    'It is 3x faster.', '40% fewer defects.', 'It sandboxes your agent.', 'Works with any coding agent.',
    'Autonomous acceptance is included.', 'It accepts changes automatically.', 'Certified for every team.',
  ];
  for (const claim of rejected) assert.ok(unsupportedClaims.some((p) => p.test(claim)), `not rejected: ${claim}`);
  const forbiddenText = [
    'run forgi verify', 'install ai_sdlc_lite', 'FORGI is here', 'Linux x86_64 qualified', '4 native Linux CLIs qualified',
    'pip install kuwaken', 'run kuwaken verify', 'No agent is qualified', 'https://github.com/mmontielpz/ai-sdlc-lite',
  ];
  for (const claim of forbiddenText) assert.ok(forbidden.some(([, p]) => p.test(claim)), `not rejected: ${claim}`);
  for (const honest of ['run kw verify', 'python3 -m kuwaken init', 'It is not a sandbox.', 'Deep qualification has not been run.', 'Keep your agent.']) {
    assert.ok(![...unsupportedClaims, ...forbidden.map(([, p]) => p)].some((p) => p.test(honest)), `wrongly rejected: ${honest}`);
  }
});
