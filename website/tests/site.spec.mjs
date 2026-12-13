import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { basePath, docsPages, nav } from '../src/lib/links.mjs';

const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'];
const routes = ['./', ...docsPages.map((d) => `./docs/${d.slug}/`), './brand/'];
const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

function watch(page) {
  const problems = [];
  page.on('pageerror', (error) => problems.push(`script error: ${error.message}`));
  page.on('console', (message) => { if (message.type() === 'error') problems.push(`console: ${message.text()}`); });
  page.on('requestfailed', (request) => problems.push(`failed: ${request.url()}`));
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.protocol === 'data:' || url.protocol === 'blob:') return;
    if (url.hostname !== '127.0.0.1') problems.push(`external request: ${url}`);
    else if (!url.pathname.startsWith(`${basePath}/`)) problems.push(`outside base path: ${url.pathname}`);
  });
  page.on('response', (response) => { if (response.status() >= 400) problems.push(`${response.status()}: ${response.url()}`); });
  return problems;
}

for (const scheme of ['dark', 'light']) {
  test.describe(`${scheme} theme`, () => {
    // Reduced motion shows the final state, so contrast is checked on the content as it settles.
    test.use({ colorScheme: scheme, reducedMotion: 'reduce' });

    for (const route of routes) {
      test(`${route} loads locally, fits and has no accessibility violations`, async ({ page }) => {
        const problems = watch(page);
        await page.goto(route, { waitUntil: 'networkidle' });
        await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
        await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
        expect(await overflow(page)).toBe(0);
        const result = await new AxeBuilder({ page }).withTags(tags).analyze();
        expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);
        expect(await page.evaluate(() => document.fonts.check('16px "Inter Variable"'))).toBe(true);
        expect(problems).toEqual([]);
      });
    }
  });
}

test('header navigation is visible and does not cover the heading', async ({ page }) => {
  for (const route of ['./', './docs/installation/']) {
    await page.goto(route);
    const menu = page.getByRole('navigation', { name: 'Site', exact: true });
    for (const { label, wide } of nav) {
      const link = menu.getByRole('link', { name: label, exact: true });
      if (wide && page.viewportSize().width < 480) continue;
      await expect(link).toBeVisible();
      const box = await link.boundingBox();
      expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize().width);
      expect(box.height).toBeGreaterThanOrEqual(24);
    }
    const header = await page.locator('header.header').boundingBox();
    const title = await page.getByRole('heading', { level: 1 }).boundingBox();
    expect(title.y).toBeGreaterThanOrEqual(header.y + header.height);
  }
});

test('states its experimental status near the top', async ({ page }) => {
  await page.goto('./');
  await expect(page.getByText('Experimental', { exact: true }).first()).toBeInViewport();
});

test('theme can be chosen by the reader', async ({ page }) => {
  await page.goto('./');
  await page.locator('footer starlight-theme-select select, .site-footer starlight-theme-select select').first().selectOption('light');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
});

test('keyboard: skip link, installation tabs and verification outcome', async ({ page }) => {
  await page.goto('./');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused();

  const more = page.locator('summary', { hasText: 'Install the CLI and connect your agent' });
  await more.focus();
  await page.keyboard.press('Enter');
  const first = page.getByRole('tab', { name: 'Claude Code' });
  await first.focus();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('tab', { name: 'Codex' })).toHaveAttribute('aria-selected', 'true');
  const codex = page.getByRole('tabpanel', { name: 'Codex' });
  await expect(codex).toContainText('Observed (ST-03).');
  await expect(codex).toContainText('ST-03 minimum live observation on Codex 0.172.0');

  const blocked = page.getByRole('radio', { name: 'Blocked' });
  await expect(blocked).toBeChecked();
  const outcome = page.getByRole('group', { name: 'Verification outcome' });
  await expect(outcome).toContainText('$ kuwaken verify --repo repo');
  await expect(outcome).not.toContainText('ai-sdlc verify');
  await blocked.focus();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('radio', { name: 'Pass' })).toBeChecked();
  await expect(outcome.getByText('Status: PASS (computed: PASS, claimed: PASS)')).toBeVisible();
  await expect(outcome).toContainText('$ kuwaken verify --repo repo');
  await expect(outcome).not.toContainText('ai-sdlc verify');
  await expect(outcome.getByText('Status: BLOCKED', { exact: false })).toBeHidden();
});

test('keyboard: the demonstration and the use cases', async ({ page }) => {
  await page.goto('./');
  const intent = page.getByRole('tab', { name: 'Intent' });
  await expect(intent).toHaveAttribute('aria-selected', 'true');
  await intent.focus();
  for (const name of ['Bound', 'Build', 'Evidence', 'Decide']) {
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('tab', { name })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('tabpanel', { name })).toBeVisible();
  }
  await expect(page.getByRole('tabpanel', { name: 'Intent' })).toBeHidden();
  const accept = page.getByRole('button', { name: 'Accept' });
  await accept.focus();
  await page.keyboard.press('Enter');
  await expect(accept).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText('Accepted in this demonstration.', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Next stage' }).click();
  await expect(intent).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Tab');

  const bug = page.getByRole('tab', { name: 'Bug fixing' });
  await bug.focus();
  await expect(page.getByRole('tabpanel', { name: 'Bug fixing' })).toContainText('3 of 5 pass');
  await page.keyboard.press('End');
  await expect(page.getByRole('tabpanel', { name: 'Brownfield engineering' })).toContainText('not qualified');
});

test('demonstration stages keep the page still and fit', async ({ page }) => {
  await page.goto('./', { waitUntil: 'networkidle' });
  const below = page.locator('#lifecycle');
  const position = () => below.evaluate((e) => e.getBoundingClientRect().top + window.scrollY);
  const start = await position();
  for (const name of ['Bound', 'Build', 'Evidence', 'Decide']) {
    await page.getByRole('tab', { name }).click();
    expect(await position()).toBe(start);
    expect(await overflow(page)).toBe(0);
  }
});

for (const scheme of ['dark', 'light']) {
  test.describe(`${scheme} stages`, () => {
    test.use({ colorScheme: scheme, reducedMotion: 'reduce' });
    test('every demonstration stage and use case is accessible', async ({ page }) => {
      await page.goto('./', { waitUntil: 'networkidle' });
      for (const name of ['Bound', 'Build', 'Evidence', 'Decide', 'Feature implementation', 'Brownfield engineering']) {
        await page.getByRole('tab', { name }).click();
        const result = await new AxeBuilder({ page }).withTags(tags).analyze();
        expect(result.violations.map((v) => `${name} ${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);
      }
    });
  });
}

test('the walkthrough plays only when asked, pauses and ends', async ({ page }) => {
  await page.clock.install();
  await page.goto('./');
  const selected = page.locator('[data-demo] [role="tab"][aria-selected="true"]');
  await page.clock.runFor(10000);
  await expect(selected).toHaveText(/Intent/);
  const play = page.getByRole('button', { name: 'Play walkthrough' });
  await play.click();
  await page.clock.runFor(2300);
  await expect(selected).toHaveText(/Bound/);
  await page.getByRole('button', { name: 'Pause' }).click();
  await page.clock.runFor(10000);
  await expect(selected).toHaveText(/Bound/);
  await play.click();
  await page.clock.runFor(20000);
  await expect(selected).toHaveText(/Decide/);
  await expect(play).toBeVisible();
});

test('copy buttons put the shown command on the clipboard', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto('./docs/installation/');
  const claude = page.getByRole('tabpanel', { name: 'Claude Code' }).getByRole('button', { name: 'Copy commands' });
  await claude.focus();
  await page.keyboard.press('Enter');
  await expect(claude).toHaveText('Copied');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    'kuwaken init');
  expect(await page.locator('.codeblock button[data-code]').count()).toBeGreaterThanOrEqual(7);
});

test('search finds a documentation page from the keyboard', async ({ page }) => {
  const problems = watch(page);
  await page.goto('./', { waitUntil: 'networkidle' });
  await page.keyboard.press('Control+k');
  const input = page.getByRole('searchbox').or(page.locator('dialog input[type="text"]')).first();
  await expect(input).toBeFocused();
  await page.keyboard.type('brownfield');
  const hit = page.locator(`dialog a[href^="${basePath}/docs/examples/"]`).first();
  await expect(hit).toBeVisible();
  await hit.focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/docs\/examples\//);
  expect(problems).toEqual([]);
});

test('documentation navigation reaches every page', async ({ page }) => {
  await page.goto('./docs/getting-started/');
  if (page.viewportSize().width < 800) {
    const toggle = page.locator('button[popovertarget="starlight__sidebar"]');
    await toggle.focus();
    await page.keyboard.press('Enter');
  }
  for (const { label, slug } of docsPages) {
    const link = page.locator('#starlight__sidebar').getByRole('link', { name: label, exact: true });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute('href', `${basePath}/docs/${slug}/`);
  }
});

const hiddenParts = (page) => page.evaluate(() =>
  [...document.querySelectorAll('.home [data-animate], .home [data-animate] *, .logo *')]
    .filter((e) => e.getClientRects().length && getComputedStyle(e).opacity === '0' && e.tagName !== 'INPUT').length);

test.describe('reduced motion', () => {
  test.use({ reducedMotion: 'reduce' });
  test('shows the final state at once, with no animation or replay control', async ({ page }) => {
    await page.goto('./', { waitUntil: 'networkidle' });
    expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
    expect(await page.locator('[data-motion]').count()).toBe(0);
    await expect(page.getByRole('button', { name: 'Replay' })).toBeHidden();
    await expect(page.getByRole('button', { name: 'Play walkthrough' })).toBeHidden();
    expect(await hiddenParts(page)).toBe(0);
  });
});

test.describe('without JavaScript', () => {
  test.use({ javaScriptEnabled: false });
  test('all homepage content is visible', async ({ page }) => {
    await page.goto('./', { waitUntil: 'networkidle' });
    await page.waitForTimeout(1500); // the CSS-only logo entrance
    expect(await hiddenParts(page)).toBe(0);
    // Every demonstration stage and use case shows, one after another; no dead controls appear.
    for (const heading of ['Agree the bounds', 'You decide', 'One useful slice at a time', 'Keep work in progress safe to see']) {
      await expect(page.getByRole('heading', { name: heading })).toBeVisible();
    }
    await expect(page.getByRole('tablist', { name: 'Use cases' })).toBeHidden();
    await expect(page.getByRole('button', { name: /Play|Next stage|Accept/ })).toHaveCount(0);
  });
});

test('motion runs once, ends, replays and does not block the page', async ({ page }) => {
  await page.addInitScript(() => {
    window.longTasks = [];
    new PerformanceObserver((list) => window.longTasks.push(...list.getEntries().map((e) => e.duration))).observe({ type: 'longtask', buffered: true });
  });
  await page.goto('./', { waitUntil: 'networkidle' });
  const section = page.locator('[data-animate="sequence"]');
  await section.locator('h2').scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 400);
  await expect(section).toHaveAttribute('data-motion', 'play');
  const running = () => page.evaluate(() => document.getAnimations().filter((a) => a.playState === 'running').length);
  expect(await running()).toBeGreaterThan(0);
  await expect.poll(running, { timeout: 6000 }).toBe(0);
  const endless = () => page.evaluate(() => document.getAnimations().filter((a) => a.effect.getTiming().iterations === Infinity).length);
  expect(await endless()).toBe(0);
  await page.getByRole('button', { name: 'Replay' }).click();
  expect(await running()).toBeGreaterThan(0);
  await expect.poll(running, { timeout: 6000 }).toBe(0);
  // Scroll through the page; every section must end up visible.
  for (let y = 0; y < await page.evaluate(() => document.body.scrollHeight); y += 400) {
    await page.mouse.wheel(0, 400);
    await page.waitForTimeout(60);
  }
  await expect.poll(running, { timeout: 6000 }).toBe(0);
  expect(await hiddenParts(page)).toBe(0);
  expect(await page.evaluate(() => Math.max(0, ...window.longTasks))).toBeLessThan(200);
});

test('brand page: every download is served and colours copy', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto('./', { waitUntil: 'networkidle' });
  await page.getByRole('link', { name: 'Brand assets' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Brand assets');
  const expectedDownloads = [
    ...[16, 24, 32, 64].flatMap((size) => [
      `kuwaken-kuwa-${size}.svg`,
      `kuwaken-kuwa-${size}.png`,
    ]),
    ...['symbol', 'wordmark'].flatMap((kind) =>
      ['on-dark', 'on-light', 'black', 'white'].flatMap((v) => [
        `kuwaken-${kind}-${v}.svg`,
        `kuwaken-${kind}-${v}.png`,
      ])),
    ...['symbol-geo', 'wordmark-geo'].flatMap((kind) => ['on-dark', 'on-light'].map((v) => `kuwaken-${kind}-${v}.svg`)),
    'kuwaken-favicon-16.png',
    'kuwaken-favicon-32.png',
    'kuwaken-favicon-180.png',
    'kuwaken-favicon.svg',
  ];
  const links = await page.locator('a[download]').evaluateAll((all) => all.map((a) => [a.getAttribute('href'), a.getAttribute('download')]));
  expect(links.length).toBe(expectedDownloads.length);
  expect(new Set(links.map(([, name]) => name))).toEqual(new Set(expectedDownloads));
  for (const [href] of links) {
    const response = await page.request.get(href);
    expect(response.status(), href).toBe(200);
    expect(response.headers()['content-type'], href).toContain(href.endsWith('.png') ? 'image/png' : 'image/svg+xml');
  }
  expect(await page.locator('.assets img').evaluateAll((all) => all.filter((i) => !i.complete || !i.naturalWidth).length)).toBe(0);
  // Regression guard (VIS-01): header wordmark uses theme-aware CSS variables so KUWA/KEN contrast in both dark & light themes.
  const themedShapes = await page.locator('.home-link svg [style*="--sl-color-white"], .home-link svg [style*="--site-accent"]').count();
  expect(themedShapes).toBeGreaterThan(10);
  const download = page.waitForEvent('download');
  await page.locator('a[download="kuwaken-symbol-on-dark.svg"]').click();
  expect((await download).suggestedFilename()).toBe('kuwaken-symbol-on-dark.svg');
  const copy = page.getByRole('button', { name: 'Copy Ice Cyan #18D4FF' });
  await copy.focus();
  await page.keyboard.press('Enter');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('#18D4FF');
});

// A slow phone can paint the demonstration before its script has run. It must already have its final shape.
test('the demonstration has its final shape before its script runs', async ({ page }) => {
  const shape = () => page.evaluate(() => ['.demo', '.demo .stages', '.demo .bottom']
    .map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [s, Math.round(r.top), Math.round(r.height)]; }));
  await page.goto('./', { waitUntil: 'networkidle' });
  await page.evaluate(() => document.fonts.ready);
  const ready = await shape();
  await page.route((url) => url.pathname.endsWith('/'), async (route) => {
    const response = await route.fetch();
    const body = (await response.text()).replace(/<script>(?:(?!<\/script>)[\s\S])*?\[data-(?:tabs|demo)\][\s\S]*?<\/script>/g, '');
    await route.fulfill({ response, body });
  });
  await page.reload({ waitUntil: 'networkidle' });
  await page.evaluate(() => document.fonts.ready);
  await expect(page.locator('[data-demo][data-ready]')).toHaveCount(0);
  expect(await shape()).toEqual(ready);
});

test('the homepage holds still while it loads on a slow processor', async ({ page }) => {
  const session = await page.context().newCDPSession(page);
  await session.send('Emulation.setCPUThrottlingRate', { rate: 10 });
  await page.addInitScript(() => {
    window.shift = 0;
    new PerformanceObserver((list) => list.getEntries().forEach((e) => { if (!e.hadRecentInput) window.shift += e.value; })).observe({ type: 'layout-shift', buffered: true });
  });
  await page.goto('./', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1000);
  expect(await page.evaluate(() => window.shift)).toBeLessThan(0.1);
});

test('unknown addresses show the 404 page', async ({ page }) => {
  const response = await page.goto('./no-such-page/');
  expect(response.status()).toBe(404);
  await expect(page.getByRole('navigation', { name: 'Site', exact: true })).toBeVisible();
});
