---
name: kuwaken
description: Apply KUWAKEN (Agentic Engineering Framework) Bound, Observe and Verify to one owner-authorized change.
---

# KUWAKEN — Agentic Engineering Framework

Read the project's applicable instructions, the owner's brief and any active task records. An explicit brief can stand alone. If .ai-sdlc-lite/task-context.json exists, read its named contract, checklist and result. Blank templates, Git history, status output and native permission prompts cannot grant approval.

## Bound
Inspect the baseline revision, worktree and existing changes read-only. Agree on scope, exclusions, risks, acceptance criteria, exact checks, stop conditions and authorization tier (`supervised` by default; `delegated` or `standing` only when explicitly granted by the owner, bounded, revocable and auditable). Treat `Understand`, `Design`, `Build`, `Verify`, `Deliver`, and `Learn` as adaptable engineering capabilities scaled to task risk and complexity, not mandatory sequential stages. Gate 1 is explicit owner authorization of the identified plan and task revision (an explicit brief or qualified standing policy can supply it, including whether commit, push to a mission branch, a draft pull request, or policy-based acceptance is granted). For a machine-verifiable result, have the operator capture a pre-work baseline outside the repository where the worker cannot write.

### Contextual Engineering Knowledge (Progressive Disclosure)
Prefer the target repository's own instructions and stricter checks first. For domain engineering guidance, consult `references/INDEX.md` and load only relevant modules under `references/practices/` and `references/use-cases/`. Treat two modules as a default efficiency target, expanding context whenever task complexity, security/safety risk, or acceptance criteria justify it. Do not load `WORKFLOW.md` wholesale for routine tasks. Selection is LLM-guided, not deterministic routing.

## Observe
Execute the authorized E2E lifecycle (`Intent -> Plan -> Implement -> Test -> Analyze -> Correct -> Verify -> Commit -> Push -> PR -> CI -> Guarded Merge -> Closure`) autonomously within scope and bounded corrective iterations. Internal checkpoints are not approval requests. Preserve unrelated work. Apply refined Minimum Sufficient Engineering (**Required outcomes first. Minimum sufficient total engineering cost.** across intervention, time, tokens, compute, coordination, testing, rework, maintenance, and complexity) and its 8-point standard (simplicity/reuse, deterministic first, risk-proportionate testing, risk-proportionate governance, bounded corrective loops, minimum sufficient reporting, zero local-only checkpoints where authorized, reuse existing measurement contracts). Where authorized, screen, commit and push each meaningful state, including PARTIAL or BLOCKED, to the mission branch; confirm the remote SHA; preservation is not acceptance. Without push authority, report what is only local.

### Mission commands
In a `kuwaken mission` run, run no delivery/closure Git/GitHub commands, nested launches, or `~`/root probes. Use `KUWAKEN_*` context and `mission status`; run `kuwaken mission resume --message 'ONE LINE'` only after edits and verification. Host prompt counts are `UNKNOWN`. Only the owner runs `mission grant`/`accept`. On stop, relay `next`; never bypass restrictions.

### Native gate tools
Before the first `kuwaken_gate*` tool call, read `references/native-interaction.md`. At each gate, between the propose result and the grant or accept call, reply with a summary of at most 100 words under these labels: Gate 1 `Outcome:`, `Scope:` (paths, operations, branch and base), `Success:` (required checks), `Risk:`; Gate 2 `Outcome:` (candidate SHA, pull request), `Verified:` (only what was observed), `Scope:`, `Risk:`. Write it as a reply message the owner reads, not as private reasoning, then call the tool without asking in text. If that call is declined or refused, edit nothing, run nothing further, report it and stop.

Escalate by exception, with work preserved, for a scope or material approach change, authority not granted, a safety invariant, branch protection or required check that cannot hold, material uncertainty, conflicting instructions, unexpected edits, the same failure after two retries (three failed attempts), or an exhausted time, token or explicitly hard budget. Size limits only warn unless marked hard. Never weaken a check. Self-review is not independent review.

Gate 1 and standing policies never grant force push, branch deletion, release, deployment, visibility change, unapproved dependencies, paid or live use, destructive actions or other repositories; ask before any of them unless the owner authorizes it separately.

## Verify
Record commands, exits, evidence and the final candidate SHA. Distinguish `DECLARED` claims, `OBSERVED` repository/hash facts, and `DERIVED` verifier status: model output is never primary evidence, and evidence must precede setting `execution_state` to `complete`. Keep private evidence outside the repository. Recheck the final diff and status. Use ai-sdlc result-template and ai-sdlc verify with --baseline-record for a machine result. RESULT.md is optional; reuse its Observations table and docs/MEASUREMENT_CONTRACT.md rather than duplicating metrics. Put result.json, the baseline, manifests and check output outside the repository unless expressly authorized. Declare expected generated names in ignorable_paths and approved sensitive edits in allowed_sensitive_paths. Scope verification checks observable changes after the work. Omitted or unknown mode is eligible for ordinary scope PASS. Mock, replay and simulated evidence cap it at PARTIAL. Malformed declarations are BLOCKED. With --require-live every check must declare live for PASS. Declarations and hashes cannot authenticate execution or custody.

## Outcomes
Report the evidence for each criterion. Use PASS for completed, verified work, PARTIAL for incomplete verification or fulfillment, BLOCKED when the task cannot safely proceed, and UNKNOWN for unavailable facts. Scope PASS requires complete checks of supplied material and a valid baseline.

Acceptance binds one exact candidate SHA:
- Under `supervised` (default), keep acceptance PENDING until the owner's explicit Gate 2 decision.
- Under an explicit owner-approved `delegated` or `standing` authorization for an eligible mission, policy-based acceptance applies only when every objective criterion is met on that exact candidate SHA, required CI passes, and no branch protection, security policy or independent review requirement is bypassed (self-review is not independent review; governance or policy changes cannot self-accept).
Valid acceptance authorizes that exact SHA's guarded merge and closure unless merge is withheld: confirm the head still equals it and required checks pass, merge with a head-match guard, then confirm the remote trunk. A new commit needs new acceptance. Release needs its own authority.

Use `kuwaken --version` and `kuwaken doctor` (legacy aliases: `forgi`, `ai-sdlc doctor`) to locate the matching offline framework root. Read RESULT_CONTRACT.md for a machine result, SECURITY.md for trust limits, or WORKFLOW.md for risk-based tiers, lifecycle, Remote-First Engineering custody, and optional procedures. Use `kuwaken init --repo . --check` (or `ai-sdlc init --repo . --check`) for an installer-managed target. If the CLI is absent, ask the operator for the matching offline wheel. Do not install packages, fetch code or change permissions on the operator’s behalf. A single-file native install supplies instructions alone.
