export const siteOrigin = 'https://miguelmontiel.com';
export const basePath = process.env.SITE_BASE_PATH || '/kuwaken';
export const repoUrl = 'https://github.com/mmontielpz/kuwaken';
/** Canonical document on the default branch. The static check requires the file and anchor to exist. */
export const doc = (path) => `${repoUrl}/blob/main/${path}`;
/** A documentation page on this site. */
export const page = (slug) => `${basePath}/docs/${slug}/`;

export const docsPages = [
  { slug: 'getting-started', label: 'Getting started', summary: 'Your first bounded task' },
  { slug: 'installation', label: 'Installation', summary: 'Build, install, connect' },
  { slug: 'security', label: 'Security', summary: 'Known vulnerabilities' },
  { slug: 'methodology', label: 'Methodology', summary: 'Bound, Observe, Verify' },
  { slug: 'framework', label: 'Components', summary: 'CLI, Skill, contracts' },
  { slug: 'examples', label: 'Examples', summary: 'Evidence you can rerun' },
  { slug: 'compatibility', label: 'Compatibility', summary: 'Versions, agents, releases' },
  { slug: 'research', label: 'Research', summary: 'Open questions' },
  { slug: 'roadmap', label: 'Roadmap', summary: 'Today and next' },
  { slug: 'contributing', label: 'Contributing', summary: 'Propose a change' },
];

export const nav = [
  { label: 'Docs', href: page('getting-started') },
  { label: 'Examples', href: page('examples'), wide: true },
  { label: 'GitHub', href: repoUrl },
];
