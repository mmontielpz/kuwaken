# Website

The official KUWAKEN website: Astro with Starlight, static output, published at <https://mmontielpz.github.io/kuwaken/>. It is independent of the Python package.

## Run it

Node 24 (see `.nvmrc`).

```bash
cd website
npm ci
npm run dev                 # development server
npm run build && npm run preview   # http://127.0.0.1:4321/kuwaken/
npm run check               # build, links and claims, HTML validity, accessibility and responsive checks
npx playwright install chromium firefox webkit    # once, before the browser checks
```

## Content rules

- The homepage demonstration replays `examples/first-five-minutes`, and the bug-fix use case shows `examples/small-fix`. Their contract, diff, test and verification data in `src/data/` are regenerated and compared by the static check. It must stay labelled a demonstration: nothing runs in the browser.
- Third-party logos are added only when the owner's published terms allow the use; record source, terms, quoted permission, condition and digest in `src/data/assets.json`, keep the file unmodified, add any required credit to the compatibility page, and otherwise show the name as text with its blocker recorded. A copyright licence does not grant trademark rights. Imply no partnership or support.
- Semantic accents (`--tone-plan`, `-build`, `-verify`, `-human`, `-stop`) mean planning, agent work, verification, human decisions and exceptions; they are interface colors, not brand colors.
- Agent evidence levels and versions come from `src/lib/compat.mjs`, which reads the adapter declarations, the README qualification table and the qualification matrix; a changed record fails the build. Its descriptive sentences are written by hand. `src/data/distribution.json` records releases and registry status as checked on its date: recheck it before each publication. `package.json` holds the website version, which is not a framework version.
- Every page carries its screen styles inline, and media queries are written in their long form. Keep it so: a page must not depend on a second request to look right. The `.no-layers` rules in `theme.css` keep older engines readable.
- The homepage stays short. Documentation pages under `src/content/docs/docs/` summarise and link to canonical documents; do not copy those in full.
- Read at build time (`src/lib/canonical.mjs`): the version, install and verification commands from `docs/QUICKSTART.md`, example source and commands, autonomy levels, research track titles and the public roadmap. If their structure changes, the build fails.
- Other wording, including the installation selector notes and the use-case labels, is written by hand. Review it when the qualification matrix or project status changes.
- Verification excerpts come from `src/data/`. The static check reruns `examples/first-five-minutes` with this checkout's verifier and requires identical output; update with `node scripts/example-output.mjs --write` (needs Python 3 and Git).
- A copyable block must consist of lines from the quickstart or the examples. Add no command that the quickstart does not support.
- State only what the repository records. `tests/static.test.mjs` requires the limitation statements and rejects a list of unsupported claims; it cannot judge new wording.
- No operational records, analytics, external fonts or third-party requests. Add no empty pages.

## Brand files

`public/brand/` holds the published identity, served as-is by the brand assets page. The primary identity (Brand V2) is the geometric stag beetle (`symbol-geo-*.svg`) and its wordmark (`wordmark-geo-*.svg`); the favicon is the same symbol. The Kuwa pixel art (`mascot/`, `symbol-*`, `wordmark-*`) is the secondary interactive mascot. SVG files are the source. After changing one run `node scripts/brand-png.mjs` to render the PNG files, the favicons and both social images; the checks confirm their sizes, not that they match. `scripts/generate_kuwa_assets.py` writes pixel art only and does not touch the favicons or social images. No trademark search has been done. Earlier concepts are in Git history.

## Motion

Motion is defined in `src/styles/motion.css`, started by `src/components/Motion.astro` (logo entrance, section reveals, one lifecycle sequence) and, for tab changes, scoped to the demonstration and use cases. Each runs once; nothing loops. The walkthrough advances only after the reader presses Play, can be paused, stops at the last stage and is not offered with reduced motion. With reduced motion, or without JavaScript, content shows in its final state.

## Checks and their limits

HTML validity uses the `html-validate:standard` preset (conformance, not style). On every page, in both themes at 360, 768 and 1280 pixels, the browser checks run axe-core (WCAG 2.x A and AA tags and best practices) and look for overflow, errors and requests outside the base path. They also exercise keyboard use of navigation, search, installation tabs and the outcome switch, copy buttons, reduced motion, the page without JavaScript, and that animations end. `tests/render.spec.mjs` runs in Chromium, Firefox and WebKit at seven sizes from 360 to 2560 pixels, in both themes: pages are styled and fit with every stylesheet, script and font request failing, and with cascade layers removed. Performance is only bounded by long-task and layout-shift limits in headless Chromium. These are desktop browser builds with emulated screens: they do not show that a physical phone or an in-app browser renders the site, and automated checks do not replace review with assistive technology.

On a pull request that changes nothing under `website/` or `.github/`, and not `tests/impact.py`, CI builds the head twice and the base once with the printed revision fixed. If all three outputs are byte-identical, the browser checks are omitted and `ci-gate` records `omitted-equivalent`. Build, static and HTML checks still run. Every other case, and every push, scheduled and certification run, runs the browser checks. The comparison assumes browser results depend only on the built output, `website/`, the lockfile and the pinned container.

## Publishing

Published as a GitHub Pages project site under `/kuwaken/` (originally deployed 2026-11-28 under the legacy `/ai-sdlc-lite/` path). Pages uses **GitHub Actions** as its source. `.github/workflows/pages.yml` runs only when started manually on `main`, with exactly one of `release_tag` (a published release whose commit is the dispatched `main` head) or `correction_reason` (the dispatcher declares why `main` is published outside a release). Anything else is refused before a build. Only the dispatched commit is checked out and built. **Limitation:** an older release cannot be published or republished once `main` has moved past it; publish while `main` is at the release commit, or declare a correction, which publishes the current `main`. It then installs from the lockfile, runs `npm run check` and deploys that build. **Merging does not publish**; each publication needs the owner's authorization. After one, check the live site against the revision that was deployed.

To withdraw the site, unpublish it in the Pages settings. A project site's `robots.txt` is not read by crawlers, which only look at the domain root. Publishing the website is not a framework release or qualification.

## Backlog

Deferred by the owner on 2026-11-28 (OD-43). Each item needs its own authorization; none is in progress and no permission request has been sent.

- AI agent and provider logos: add one only after its owner's permission or clear published terms. Current blockers and routes: `src/data/assets.json`.
- Further visual refinement.
- A check of the published site on the phone that reported unstyled pages (finding GF-22).
