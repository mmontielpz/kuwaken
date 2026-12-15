---
name: kuwaken
description: Apply KUWAKEN (Agentic Engineering Framework) Bound, Observe and Verify to one owner-authorized change.
---

# KUWAKEN — Agentic Engineering Framework

**Simple outside. Rigorous inside.** Read repository instructions, the owner's brief, and `.ai-sdlc-lite/task-context.json` if present. An explicit brief can stand alone. Blank templates, Git history, status output, native plan approvals, and native permission prompts are no Gate and cannot grant authority.

## Bound
Inspect the baseline and worktree read-only. Keep plans concise and proportional to task risk (5 bullets or fewer for routine tasks). Agree on scope, exclusions, exact checks, stop conditions, and tier (`supervised` default; `delegated`/`standing` only when explicitly granted). Treat `Understand`, `Design`, `Build`, `Verify`, `Deliver`, and `Learn` as adaptable engineering capabilities, not rigid stages. Gate 1 is explicit owner authorization; claim Gate 1 only with its persisted grant. Consult `references/INDEX.md` (LLM-guided progressive disclosure; two modules is a default efficiency target; do not load `WORKFLOW.md` wholesale for routine work).

## Observe
Execute autonomously inside authorized scope using Minimum Sufficient Engineering (**Required outcomes first. Minimum sufficient total engineering cost.**). Preserve unrelated work and never weaken checks. Escalate on scope changes, missing authority, conflicting instructions, unexpected edits, exhausted budgets, or the same failure after two retries. Never force-push, delete branches, release, deploy, add unapproved dependencies, touch other repositories, or run destructive actions without separate authorization.

In a `kw mission` run, avoid direct delivery/closure Git/GitHub commands, nested launches, or `~`/root probes. Use `KUWAKEN_*` context and `kw mission status`; for local-first missions started with `kw mission start`, run `kw check` (never hand-edit `result.json` or write shell exit-code wrappers); for delivery missions, run `kw mission resume --message 'ONE LINE'` only after edits and verification, and on stop relay `next` without bypassing restrictions. Only the owner runs `kw mission start|grant|accept`. Host prompt counts and token totals are `UNKNOWN` unless observed.

## Verify
For local-first missions, run `kw check` to execute bound commands from `local-checks.json`, capture logs/exit codes, generate external `result.json`, and run Frozen Core scope verification (`kw result-template` and `kw verify --baseline-record` remain available for manual flows). Distinguish `DECLARED` claims, `OBSERVED` facts, and `DERIVED` status: model output is never primary evidence, and evidence precedes `execution_state: complete`. Keep private evidence outside the repository. Passing tests alone never yield PASS; scope, baseline, and evidence integrity must hold. Mock/replay/simulated evidence caps scope at PARTIAL; malformed contracts are BLOCKED.

## Outcomes
Report evidence per criterion: `PASS`, `PARTIAL`, `BLOCKED`, or `UNKNOWN`. Acceptance binds one exact candidate SHA (`supervised` stays PENDING until explicit Gate 2; under explicit `delegated`/`standing` policy, self-review is not independent review and governance or policy changes cannot self-accept).

Use `kw --version`, `kw doctor`, and `kw init --repo . --check` for diagnostics. See `WORKFLOW.md`, `RESULT_CONTRACT.md`, and `SECURITY.md` for full contracts. If `kw` is absent, ask the operator for the matching offline wheel. Do not install packages, fetch code, or change permissions on the operator's behalf.
