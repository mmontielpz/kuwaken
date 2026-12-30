import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import { siteOrigin, basePath } from './src/lib/links.mjs';

// GitHub Pages project site. Publishing is manual (.github/workflows/pages.yml) and needs the owner to enable Pages.
const card = `${siteOrigin}${basePath}/social-card.png`;
const cardAlt = 'KUWAKEN — Agentic Engineering Framework. Engineering the agentic era. Experimental.';
export default defineConfig({
  site: siteOrigin,
  base: basePath,
  trailingSlash: 'always',
  // Styles travel inside each page: a stylesheet request that fails or is stale cannot leave it unstyled.
  build: { inlineStylesheets: 'always' },
  // Write media queries in the long form that browsers before 2022-2023 also read.
  vite: { build: { cssTarget: ['chrome90', 'safari14', 'firefox90'] } },
  integrations: [
    starlight({
      title: 'KUWAKEN',
      description:
        'KUWAKEN — Engineering the agentic era. A lightweight, provider-agnostic Agentic Engineering Framework for governed and verifiable development with native AI coding agents. Experimental Alpha.',
      favicon: '/brand/favicon.svg',
      head: [
        { tag: 'link', attrs: { rel: 'icon', type: 'image/png', sizes: '32x32', href: `${basePath}/brand/favicon-32.png` } },
        { tag: 'link', attrs: { rel: 'apple-touch-icon', sizes: '180x180', href: `${basePath}/brand/favicon-180.png` } },
        ...[
          ['property', 'og:image', card], ['property', 'og:image:width', '1200'], ['property', 'og:image:height', '630'],
          ['property', 'og:image:alt', cardAlt], ['name', 'twitter:image', card], ['name', 'twitter:image:alt', cardAlt],
        ].map(([key, name, content]) => ({ tag: 'meta', attrs: { [key]: name, content } })),
      ],
      customCss: [
        '@fontsource-variable/inter', '@fontsource-variable/jetbrains-mono', './src/styles/tokens.css', './src/styles/theme.css', './src/styles/motion.css',
      ],
      components: {
        Banner: './src/components/Banner.astro',
        Head: './src/components/Head.astro',
        Header: './src/components/Header.astro',
        Footer: './src/components/Footer.astro',
        PageTitle: './src/components/PageTitle.astro',
      },
      sidebar: [
        { label: 'Start', items: ['docs/getting-started', 'docs/installation', 'docs/security'] },
        { label: 'Concepts', items: ['docs/methodology', 'docs/framework', 'docs/examples'] },
        { label: 'Project', items: ['docs/compatibility', 'docs/research', 'docs/roadmap', 'docs/contributing'] },
      ],
      // Code blocks use src/components/CodeBlock.astro: conforming markup and no extra renderer.
      expressiveCode: false,
      credits: false,
    }),
  ],
});
