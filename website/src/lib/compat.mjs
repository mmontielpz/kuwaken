// Compatibility, version and release facts, read from repository files at build time. A reader throws when the
// expected record is missing or changes shape, so a status cannot be shown after its source stops saying it.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import distribution from '../data/distribution.json' with { type: 'json' };
import { read, version } from './canonical.mjs';

const fail = (what) => { throw new Error(`compatibility record not found: ${what}`); };
const adapter = (id) => JSON.parse(read(`adapters/agents/${id}/provider-adapter.json`));

/** The operator-orchestrated smoke from the earlier Skill bundle. */
function claudeSmoke() {
  const [, date, version, platform] = read('QUALIFICATION_MATRIX.md')
    .match(/^\*\*(\d{4}-\d\d-\d\d)\.\*\*[^\n]*?Claude Code ([\d.]+) \(`[\w.-]+`\) (\w+) smoke \(operator-orchestrated,/m)
    ?? fail('operator-orchestrated Claude Code smoke note');
  return { date, version, platform };
}

/** One agent-recorded synthetic smoke on the four-file bundle. */
export function smokeObservation() {
  const [, date, claude, codex, revision] = read('QUALIFICATION_MATRIX.md')
    .match(/^\*\*(\d{4}-\d\d-\d\d) \(live smoke and handoff observation; no row edited; no qualification change\)\.\*\* Claude Code ([\d.]+) \(`[\w.-]+`\) and Codex CLI ([\d.]+) \(`[\w.-]+`\) on a Linux development workstation, [^\n]*?framework `([0-9a-f]+)`; one synthetic task; non-interactive runs,[^\n]*?operated, checked and recorded by an agent/m)
    ?? fail('agent-recorded synthetic smoke note');
  return { date, claude, codex, revision };
}

/** Version string an adapter declaration records as observed. None of them claims compatibility or qualification. */
function observed(id) {
  const record = adapter(id);
  if (record.provider_version.compatibility_claim !== 'none' || record.qualification.deep !== 'NOT_RUN') fail(`${id} declaration changed`);
  return record.provider_version.observed;
}

/** One entry per agent. `level` is the strongest evidence the repository holds. */
export function agents() {
  const smoke = claudeSmoke();
  const observation = smokeObservation();
  const observedScope = `One non-interactive synthetic task on Linux, recorded by an agent on ${observation.date} at ${observation.revision}.`;
  return [
    { name: 'Claude Code', tone: 'verify', level: 'Observed (ST-03 + G3/G10)', version: observed('claude-code'),
      documented: 'Native Skill target (.claude/skills/kuwaken/).',
      observed: `ST-03 minimum live observation on Linux (${observed('claude-code')}) + scoped human clean-room G3/G10 sign-off (e0ef88c1). Earlier synthetic observation: ${observation.claude} at ${observation.revision}.`,
      tested: `Earlier bundle: operator-orchestrated smoke passed on ${smoke.platform} with ${smoke.version} on ${smoke.date}.`,
      qualified: 'Deep qualification: NOT RUN. Scoped ST-03 + human G3/G10 (e0ef88c1) on Linux x86_64 only; macOS/Windows untested.' },
    { name: 'OpenAI Codex', tone: 'plan', level: 'Observed (ST-03)', version: observed('codex'),
      documented: 'Canonical Skill target (.agents/skills/kuwaken/) + read-only adapter declaration.',
      observed: `ST-03 minimum live observation on Linux (${observed('codex')}) within native --sandbox workspace-write (.git read-only); S3 disposable local-delivery E2E PASS with Codex 0.174.0 (local bare origin, real human TTY approval, read-only recovery) and S4 assisted self-dogfooding (partial orchestration). Earlier synthetic observation: ${observation.codex} at ${observation.revision}.`,
      tested: `ST-03 shared fixture (5/5 tests, verify PASS, fail-closed BLOCKED) + S3 disposable local-Git E2E PASS (SUPERVISED / POLICY_ONLY). Automated GitHub PR/CI mission delivery: NOT TESTED.`,
      qualified: 'Deep qualification: NOT RUN. Scoped ST-03 and S3 local-delivery observations on Linux x86_64 only; GitHub mission automation and macOS/Windows untested.' },
    { name: 'Google Antigravity', tone: 'plan', level: 'Observed (ST-03)', version: observed('agy'),
      documented: 'Canonical Skill target (.agents/skills/kuwaken/) + adapter declaration.',
      observed: `ST-03 minimum live observation on Linux (${observed('agy')}) with structured JSON output and --print-timeout.`,
      tested: 'ST-03 shared fixture (5/5 tests, verify PASS, fail-closed BLOCKED).',
      qualified: 'Deep qualification: NOT RUN. Scoped ST-03 observation on Linux x86_64 only; macOS/Windows untested.' },
    { name: 'GitHub Copilot CLI', tone: 'plan', level: 'Observed (ST-03 · PENDING_M05)', version: observed('copilot'),
      documented: 'Canonical Skill target (.agents/skills/kuwaken/) + native `copilot skill list` discovery.',
      observed: `ST-03 minimum live observation on Linux (${observed('copilot')}) + non-interactive smoke; PENDING_M05 / autonomous HOLD.`,
      tested: 'ST-03 shared fixture (5/5 tests, verify PASS, fail-closed BLOCKED); interactive TTY and OS sandbox not tested.',
      qualified: 'Deep qualification: NOT RUN (PENDING_M05). Scoped ST-03 observation on Linux x86_64 only; macOS/Windows untested.' },
    { name: 'Gemini CLI', tone: 'none', level: 'Not tested', documented: 'No.', observed: 'No.', tested: 'No.', qualified: 'No.' },
  ];
}

/** Fragment under which the compatibility page shows an agent. */
export const anchor = (name) => name.toLowerCase().replaceAll(' ', '-');

const extractJobBlock = (workflow, jobName) => {
  const lines = workflow.split('\n');
  const blocks = [];
  for (let i = 0; i < lines.length; i++) {
    if (/^  [a-z0-9_-]+:$/.test(lines[i]) && lines[i + 1] === `    name: ${jobName}`) {
      let end = i + 2;
      while (end < lines.length && !/^  [a-z0-9_-]+:$/.test(lines[end]) && !/^[a-z0-9_-]+:/.test(lines[end])) {
        end++;
      }
      blocks.push(lines.slice(i + 2, end).join('\n'));
    }
  }
  if (blocks.length !== 1) fail(`CI job: ${jobName}`);
  return blocks[0];
};

const extractJobPythonMinor = (block, jobName) => {
  const versions = new Set();
  for (const m of block.matchAll(/python-version:\s*'(\d+\.\d+)(?:\.\d+)?'/g)) versions.add(m[1]);
  for (const m of block.matchAll(/kuwaken-python-(\d+\.\d+)\.\d+/g)) versions.add(m[1]);
  for (const m of block.matchAll(/python-(\d+\.\d+)\.\d+-linux-/g)) versions.add(m[1]);
  for (const m of block.matchAll(/sys\.version_info\[:3\]\s*(?:!=|==)\s*\((\d+),\s*(\d+),\s*\d+\)/g)) {
    versions.add(`${m[1]}.${m[2]}`);
  }
  if (versions.size !== 1) fail(`CI Python version for ${jobName}`);
  return [...versions][0];
};

/** Python versions declared by the CI workflow, checked against the jobs that run them. */
export const ciPython = (workflow = read('.github/workflows/ci.yml')) => {
  const recorded = workflow.match(/^# {3}primary: "([\d.]+)"\n# {3}compatibility: "([\d.]+)"/m);
  if (!recorded) fail('CI Python matrix');
  const primary = extractJobPythonMinor(extractJobBlock(workflow, 'deterministic (3.14)'), 'deterministic (3.14)');
  const compatibility = extractJobPythonMinor(extractJobBlock(workflow, 'deterministic (3.9)'), 'deterministic (3.9)');
  if (recorded[1] !== primary || recorded[2] !== compatibility) fail('CI Python matrix');
  return { primary, compatibility };
};

export const websiteVersion = () => JSON.parse(readFileSync('package.json', 'utf8')).version;

/** The commit this build was made from: set by GitHub Actions, otherwise asked of Git. */
export function revision() {
  const given = process.env.GITHUB_SHA;
  if (given) return given;
  try {
    return execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return 'unrecorded';
  }
}

export { distribution, version };
