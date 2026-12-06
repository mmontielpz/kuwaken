# Working with KUWAKEN

Use one bounded task at a time. This guide helps a human and an agent navigate the process; the canonical contracts remain [AGENTS.md](AGENTS.md), [TASK.md](TASK.md), [CHECKLIST.md](CHECKLIST.md), [RESULT.md](templates/RESULT.md), and [RESULT_CONTRACT.md](RESULT_CONTRACT.md). See [README.md](README.md) for BOV, lifecycle concepts, and outcome definitions. Preserve existing project instructions and work when adopting the process.

## Daily workflow at a glance

Autonomous E2E lifecycle:

`Intent -> Plan -> Implement -> Test -> Analyze -> Correct -> Verify -> Commit -> Push -> PR -> CI -> Guarded Merge -> Closure`

Two ordinary human gates under the default `supervised` tier, or policy-based acceptance under an explicit owner-approved `delegated` or `standing` tier ([risk-based authorization tiers](#risk-based-authorization-tiers)). Internal checkpoints and bounded corrective iterations (`Test -> Analyze -> Correct -> Verify`, and `CI -> Analyze -> Correct -> Verify -> Push` on an authorized PR branch) run autonomously without intermediate approval requests ([autonomy between the two gates](#autonomy-between-the-two-gates)).

1. **Bound (Intent → Plan / Gate 1):** the owner authorizes the mission, scope, exclusions, constraints, objective checks, and authorization tier (`supervised` by default). An explicit brief or qualified standing policy can supply Gate 1; ask first only when it is materially ambiguous.
2. **Baseline (required for `PASS`):** before edits, capture `kuwaken baseline --repo . --out /outside/baseline.json` once: by the operator, or by the agent when delegated (then it is unauthenticated).
3. **Observe (Implement → Test → Analyze → Correct):** work inside scope, analyzing failures and self-correcting within bounded iterations (at most two unsuccessful retries of the same failure, plus any hard budget). Keep evidence outside the repository.
4. **Verify & preserve (Verify → Commit → Push → PR → CI):** run `kuwaken verify --repo . --result /outside/result.json --baseline-record /outside/baseline.json` (add `kuwaken seal` + `--evidence-manifest` when hash sealing is required) and the agreed checks on the exact candidate SHA. Commit, push, open/update the PR, and observe CI where authorized.
5. **Accept, merge, and close (Gate 2 or policy-based acceptance → Guarded Merge → Closure):** under `supervised` (default), report one concise handoff and stop at Gate 2 until the owner accepts or rejects the exact SHA. Under an eligible `delegated` or `standing` authorization, evaluate policy-based acceptance on the exact candidate SHA with required CI green; if every condition holds, execute guarded merge (`--match-head-commit <sha>`) and confirm remote trunk closure; on any exception, stop and escalate to the owner.

- **Lightweight delivery-boundary mode:** For small self-contained changes where full ceremony is unnecessary, use `kuwaken baseline` → bounded work → `kuwaken result-template` → `kuwaken seal` (optional) → `kuwaken verify` while keeping Gate 1 authorization and Gate 2 / policy acceptance intact.

### Adaptive engineering capabilities

`Understand`, `Design`, `Build`, `Verify`, `Deliver`, and `Learn` are **adaptable engineering capabilities**, not mandatory sequential stages or rigid ceremony gates. Scale planning depth, contextual knowledge loading (`references/INDEX.md`), verification rigor, and reporting proportionally to task risk, complexity, and blast radius using grounded Minimum Sufficient Intelligence (MSI) rather than rigid keyword classifiers or one-size-fits-all pipelines. Within authorized scope, perform bounded replanning and corrective iteration when new evidence appears; escalate immediately on scope changes, safety or policy conflicts, or repeated failure (two unsuccessful retries / three failed attempts).

## Risk-based authorization tiers

Governance scales with risk while keeping human ownership, safety invariants, and auditability intact. All tiers are **bounded** (explicit scope, exclusions, constraints, and budget), **revocable** (the owner may revoke or tighten authority at any time, immediately halting unmerged actions), **auditable** (recorded authorization reference, exact candidate SHA, check/CI evidence, and acceptance basis), and **exception-driven** (any ambiguity, boundary breach, or unresolvable failure stops and escalates to human review). When a task or brief omits a tier, it defaults to `supervised` (preserving full `2.0.0.dev1`/`2.0.0.dev2` behavior).

| Tier | Entry authorization | Acceptance & guarded merge | Typical scope | Revocation & escalation |
| --- | --- | --- | --- | --- |
| `supervised` (default) | Explicit human Gate 1 per mission | Explicit human Gate 2 acceptance of exact candidate SHA | High-risk, governance, security, architecture, release, or unqualified repos | Owner stops or rejects at Gate 2; any exception escalates immediately |
| `delegated` | Explicit human Gate 1 per mission naming the acceptance policy | Policy-based acceptance on exact candidate SHA when all objective criteria and required CI pass | Bounded medium/low-risk missions in repos with CI and branch protection | Owner revokes at any time; any policy failure or ambiguity escalates to human Gate 2 |
| `standing` | Explicit owner-approved standing policy (with scope, budget, expiry/review cadence, and prior qualification) | Policy-based acceptance on exact candidate SHA within the standing policy's narrow class | Narrowly bounded, routine low-risk work in qualified repositories | Immediate owner revocation; any exception or boundary breach reverts to `supervised` |

**Four-axis trust model & maturity separation:** Keep four axes distinct when evaluating autonomy: (1) **Methodological Authorization** (`supervised`, `delegated`, `standing`), (2) **Runtime Enforcement** (sandboxes, tool permissions, branch protection), (3) **Environment Capability** (available tools, CI, test harnesses), and (4) **Qualification Evidence** (observed empirical track record). Authorization tiers are separate from internal product maturity levels (`L0`–`L7`, with `L3-A`/`L3-B`/`L3-C` proposed minimum qualification samples used as internal planning benchmarks, never statistical proof or automatic authority). Bounded low-risk read-only audits, documentation corrections, and deterministic verification tasks are eligible for owner-approved `delegated` authorization when objective criteria and required CI hold; governance, security, architecture, and policy changes remain `supervised`.

### Policy-based acceptance (eligible missions only)

Policy-based acceptance is valid **only** when explicitly authorized by the owner under `delegated` or `standing` for an eligible mission, and **all** of the following hold:

1. **Objective criteria met:** every acceptance criterion in the task or standing policy is verifiable and satisfied with recorded evidence.
2. **Exact candidate SHA:** acceptance binds one exact commit SHA, confirmed unchanged via a head-match guard (`--match-head-commit <sha>`); any subsequent commit invalidates prior acceptance.
3. **Required CI and verification green:** all required CI checks and deterministic scope verification (`kuwaken verify`) pass on that exact SHA.
4. **No safety or policy bypass:** branch protection, repository rulesets, security policies, and secret screening are never bypassed or weakened.
5. **Independent review preserved:** where independent review is required by the policy or repository rules, an independent reviewer or independent check must supply it. **Self-review is not independent review.**
6. **No self-authorization:** changes to governance contracts, acceptance policies, security rules, or framework authorization logic (including `2.0.0.dev3` itself) are ineligible for policy-based self-acceptance and always require human Gate 2.

### Agentic Engineering Life Cycle (proposed reference model)

`Define → Bound → Execute → Verify → Deliver → Evolve` is a proposed reference model, not a mandatory sequence or a new layer. BOV and the two ordinary gates are unchanged: `Define` and `Bound` end at Gate 1, `Execute` and `Verify` run autonomously within scope (with bounded corrective iteration, at most two retries of the same failure), and `Deliver` ends at exact-candidate Gate 2, merge, and reconciliation. `Evolve` turns recorded evidence and measurements into improvements between missions. It does not authorize autonomous changes to policies, permissions or security controls, which always need explicit owner authorization. No claim of scientific novelty or standardization is made. See [VISION.md](https://github.com/mmontielpz/kuwaken/blob/main/VISION.md).

### Proposed risk-proportional execution profiles (target, not implemented)

Profiles are proposed presets over the existing tiers, custody options and checks, not a new layer. No profile is enforced by code today, and none changes the safety invariants above. Observed facts, policy declarations and technically enforced controls stay distinct in every profile.

| Profile | Fits | Gates | Custody and verification |
| --- | --- | --- | --- |
| Lightweight | Reversible, low-risk changes (for example documentation) | Two ordinary gates | Automatic baseline outside the repository; deterministic checks and CI. No privileged custody. Assurance boundary stated in the report |
| Standard | Ordinary engineering missions | Two ordinary gates: Gate 1 and exact-candidate Gate 2 | Automatic baseline, scope verification, required CI, post-merge reconciliation. Operator-controlled custody only when the Gate 1 brief requires it |
| High Assurance | Critical systems, security-sensitive changes, release qualification | Two gates plus any explicitly required independent review | Operator-controlled custody, independent evidence and candidate-specific qualification, as the brief states |

Independent custody is proportional to risk and to explicit requirements; privileged preparation is never a default for ordinary missions. A governance or acceptance-policy change always needs human Gate 2, whatever the profile.

## Autonomy between the two gates

| Control | Grants | Never grants |
| --- | --- | --- |
| Gate 1 (`supervised`) | In-scope edits, checks, bounded self-correction; commit, ordinary push to the named mission branch, and draft PR where listed; stated budget | Merge, policy-based acceptance, force push, deletion, release, deployment, visibility change, dependency, paid or live use, destructive action, other repositories |
| Gate 1 (`delegated`) or owner-approved `standing` policy | All of the above within the stated bounds, plus policy-based acceptance and guarded merge/closure for eligible missions when objective criteria, exact SHA, required CI, and independent review rules all hold | Bypassing branch protection, security policies, or independent review; self-acceptance of governance/policy changes; force push, deletion, release, deployment, visibility change, unapproved dependency, paid or live use, destructive action, other repositories |
| Gate 2 (human acceptance) | Acceptance of one exact SHA, and its guarded merge and closure unless the owner withholds merge | Release, deployment, or any later commit |
| Automated controls (CI, scope verification, secret screen, budget warning, push confirmation) | Stop or inform; supply required objective evidence for an owner-authorized acceptance policy | Authority on their own, or acceptance without an active owner authorization |

Authority not written in Gate 1 or an active standing policy is not granted. Proceed without asking on planning, implementation choices in scope, tests, bounded corrective iterations (`Test -> Analyze -> Correct -> Verify`, and `CI -> Analyze -> Correct -> Verify -> Push` on an authorized PR branch), defects the agent introduced, and documentation. Escalate by exception, with the work already preserved, for: a scope or material approach change; authority not granted; a safety invariant, branch protection, or required check that cannot hold; uncertainty that changes the outcome; conflicting instructions; the same failure after two retries (three failed attempts); or an exhausted time, token, iteration, or explicitly hard budget. Size limits only warn unless the authorization marks them hard. Never weaken a check.

At each meaningful state, and before any stop, screen, commit and push where granted, then confirm the remote SHA with `git ls-remote`. Keep PARTIAL, BLOCKED and rejected work. Before handoff or policy evaluation, read the full diff against every criterion, test risky behavior with a negative case, and fix what fails. Self-review is not independent review; require separate review whenever Gate 1, the standing policy, or repository rules name it for the risk. Widen authorization tiers only by explicit owner decision backed by qualification evidence (see [QUALIFICATION.md](QUALIFICATION.md)). Git, CI and files carry the state, so any provider or a new session can resume.

## Evidence custody and result artifacts

- **`result.json` vs `RESULT.md`:** `result.json` (`ai-sdlc-lite-result/1`, defined in [RESULT_CONTRACT.md](RESULT_CONTRACT.md)) is the machine-verifiable contract checked by `kuwaken verify`. Mandatory fields are `schema`, `task_id`, `baseline_sha`, `baseline_dirty_paths`, `allowed_paths`, `modified_paths`, `verification`, and `claimed_status`; `modified_paths` and `verification[].exit_code` must reflect observed evidence. `RESULT.md` is optional human-readable documentation.
- **External custody:** Store `baseline.json`, `manifest.json`, `result.json`, and command output (`out.txt`) outside the repository (unless explicitly allowed). Files created inside the repository count as workspace changes, and `kuwaken baseline` refuses to write inside the repository.
- **Baseline & ignored files (`PARTIAL`):** `--baseline-record` cross-checks `baseline_sha`, `baseline_dirty_paths`, and `baseline_ignored_paths` against the recorded pre-task state. A pre-existing dirty file that is unchanged since the record (content, index entry, executable bit, symlink target) stays `PARTIAL` rather than `BLOCKED` even outside `allowed_paths` (for a file Git does not track, only with `--hash-untracked` on both commands, because untracked contents are otherwise not read); any change to it, or a record that cannot prove it unchanged, is `BLOCKED` (see [RESULT_CONTRACT.md](RESULT_CONTRACT.md)). Without `--baseline-record` the outcome is at most `PARTIAL` (`baseline_record_missing`). The record is not authenticated: it is trustworthy only if the agent could not write it. Declare expected ignored build/cache artifacts in `ignorable_paths` (e.g. `**/__pycache__/**`, or `website/dist/**` for a build that rewrites hash-named files there); anything not declared is `BLOCKED` as `ignored_path_unapproved`. `result-template --baseline-record` prints the directories that already hold ignored files at baseline to help choose them.
- **Sensitive paths & unverified claims:** Test files and governance files (`AGENTS.md`, `.github/`, etc.) require explicit approval in `allowed_sensitive_paths`; `allowed_paths` alone is insufficient. Missing required evidence blocks verification. A scope PASS records the verifier’s checks on the supplied material. Command execution and custody require separate evidence.

## Deliver one useful increment

With an AI Coding Agent, choose the smallest useful vertical slice: one observable outcome carried through the relevant behavior, implementation, and checks. Keep one authoritative task brief and one result record; link them from issues and reviews instead of copying their contents. Reuse relevant context and verification evidence when it still applies to the identified snapshot; recheck affected evidence after changes.

Apply Bound → Observe → Verify within each slice, then use user or reviewer feedback to choose the next slice. Keep checks proportionate to risk and maturity without weakening agreed criteria. Apply refined Minimum Sufficient Engineering: **Required outcomes first. Minimum sufficient total engineering cost.** Balance human intervention, elapsed time, tokens/context, compute, coordination, testing, rework, maintenance, and operational complexity without enforcing a single fixed priority order or making unmeasured efficiency claims; avoid infrastructure or documentation that does not help deliver or assess the slice.

A technically verified PoC, Prototype, or Pilot is not automatically production-ready. State the maturity and limits of the delivered increment. Production readiness is a separate decision about its intended use; technical PASS and human acceptance of the increment do not establish it or authorize deployment. This distinction adds no mandatory phase or approval gate.

## Minimum Sufficient Engineering

Use the least that reliably does the job, without weakening correctness, safety, recoverability or human authority. This formalizes an 8-point standard extending [Deliver one useful increment](#deliver-one-useful-increment) without adding a phase, record or gate.

1. **Simplicity and reuse (KISS, YAGNI, DRY):** choose the simplest design that meets agreed criteria, keep one source of truth per concern, and reuse plain Git, CI and existing tools before adding framework or project code.
2. **Deterministic first:** run deterministic scripts, linters, tests, CI and `kuwaken verify` before spending model reasoning or human review effort.
3. **Risk-proportionate verification (minimum sufficient testing):** match test depth to risk and impact — fast local checks, impact-based regression, full regression in CI, and qualification when required. Never remove or silently skip an agreed check to save time.
4. **Risk-proportionate governance:** use the lowest-friction owner-authorized tier (`supervised`, `delegated`, `standing`) that preserves safety invariants, branch protection and accountability; escalate by exception rather than routine ceremony.
5. **Bounded corrective iterations:** diagnose root causes and self-correct autonomously within scope, stopping after two unsuccessful retries of the same failure (three failed attempts) or a hard budget boundary rather than thrashing.
6. **Minimum sufficient reporting:** report the outcome, exact candidate SHA, evidence links, limits and next decision. Link canonical records instead of copying; keep unavailable facts `UNKNOWN`.
7. **Zero local-only work at checkpoints (preservation is not acceptance):** screen, commit and push each meaningful checkpoint where authorized, confirming the remote SHA; otherwise state what exists only locally. A pushed branch, draft PR or passing check grants no merge, release or acceptance on its own.
8. **Reuse existing measurement contracts:** record efficiency and quality (`M1`–`M5`, elapsed time, tokens, billed cost, retries, rework cycles, corrective vs. governance interventions) in the existing [RESULT.md Observations table](templates/RESULT.md#observations) and [measurement contract](docs/MEASUREMENT_CONTRACT.md) (`ai-sdlc-measurement/1`) rather than inventing duplicate metrics.
9. **One active increment:** one authorized increment, one temporary branch, one pull request; the remote returns to `main` only afterwards. The policy is defined once in [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md#branch--release-governance-d04).

### Experience-driven evolution

Continuous methodology improvement follows the closed loop `Build -> Observe -> Measure -> Learn -> Improve -> Validate`, reusing the existing `/1` experience journal (`kuwaken experience`) and `docs/MEASUREMENT_CONTRACT.md` (`ai-sdlc-measurement/1`) without introducing duplicate telemetry or breaking schema changes. Promote methodology or autonomy changes only from observed evidence, never from speculative efficiency claims.

## 1. Bound the task

The human states the objective, scope, exclusions, constraints, and observable acceptance criteria in the active task contract or an explicit mission brief. Identify its revision and the exact task/result paths. Blank template fields grant no authority.

Ask the agent to inspect instructions, repository status, baseline revision, relevant files, and existing checks without editing. The agent proposes a small design, implementation steps, exact verification commands with expected outcomes, risks, and stop conditions. If no suitable check exists, agree on a repeatable check first.

Suggested request:

> Read the applicable repository instructions and the named task contract. Inspect without editing, preserve existing changes, and report the baseline, proposed plan, exact checks, risks, and stop conditions. Stop before implementation unless this revision and plan already have explicit approval.

### Optional project and visual context

Use existing project instructions and the active task for project-specific context; the Skill and on-demand framework documents provide process guidance, not product requirements. For UI work, optionally name approved brand guidelines, assets, screenshots or design references in that same task, with observable visual acceptance criteria. No new document or approval gate is required.

Inspect only authorized references and cite the source and revision for brand-specific claims. If references are unavailable or conflict, report the gap rather than inventing brand rules. Distinguish source observations and design inferences from runtime or visual verification; report viewport, checked behavior and evidence for visual checks, and leave untested appearance or usability claims unverified. Reuse already retrieved context and preserve project assets unless their modification is explicitly in scope.

### Read-only reconnaissance

Bound the questions, approved sources or paths, and exclusions before retrieving content. Read-only access can still expose sensitive information. Exclude credentials, production-derived personal information, data exports, raw transcripts, and sensitive historical handoffs; linked archives are not automatically in scope.

- Start with minimal revision and path metadata, then applicable project instructions and only the content needed for the approved questions. Do not execute project scripts or tests as part of inspection unless authorized.
- Reuse content already retrieved for the same repository, revision, path or endpoint. Filter that content before fetching it again. Batch independent approved reads; avoid broad recursive content dumps. Record a reason for a repeat read, such as a failed retrieval or changed revision.
- Integrate repository instructions and retain stricter project checks. A repository Git convention does not independently authorize a commit. Surface material conflicts and stop affected work instead of overriding requirements. BOV authorization defines task authority; repository instructions add project requirements; CLI permissions control tool prompts; sandbox or service restrictions constrain actual access. See [bounded autonomy](#bounded-autonomy-and-operational-permissions).
- If sensitive material appears, stop affected reading. Do not reopen, quote, or copy its contents into evidence. Report a sanitized incident category and request an owner decision before continuing that affected work.
- Label findings as source observations, inferences, or untested claims. Code inspection alone does not verify runtime behavior, UI appearance, responsiveness, or usability.

Reuse the existing [RESULT.md evidence fields](templates/RESULT.md#acceptance-evidence--verify) for sanitized source/revision references, commands, retrieval justifications, permission observations, and limitations. State the counting window for prompts or repeated reads; incomplete screenshots are not a complete session count. Keep unavailable timing and usage UNKNOWN using the existing [measurement guidance](#outcome--time--tokens). These practices use the existing approval boundaries and stop conditions.

## 2. Approve the plan

The human explicitly approves the identified task revision and plan. Record the approval reference. An approved mission brief may serve as the contract; do not ask the human to repeat approval that already covers the work. Resolve instruction conflicts before affected implementation. Suggested decision:

> I approve task <ID>, revision <revision>, its scope, constraints and checks. Work autonomously within them; commit and push to <mission branch> and keep a draft pull request; stop at Gate 2. No merge or release.

## 3. Observe implementation

The agent implements only the approved scope and records actual changes, check attempts, failures, and limitations in the named result record. Stop affected work for scope growth, material approach changes, conflicting instructions, unexpected changes to files needed for editing, unavailable required permissions, or verification that cannot be completed within the approved plan. Preserve evidence and obtain a revised decision instead of weakening checks.

### Timeboxed BOV micro-cycles

Optional: use only when Gate 1 asks for timeboxing. Each cycle then has one objective and one check, with a default target of **3 minutes** and a maximum of **5 minutes per cycle** (the task may set shorter ones and states its total budget). One initial human plan approval covers all in-scope micro-slices. Record this checkpoint in the existing [result fields](templates/RESULT.md), measuring time from recorded boundaries or UNKNOWN; do not send it as a request:

```text
MICRO-SLICE: N
ELAPSED: measured / UNKNOWN
STATUS: PASS / PARTIAL / BLOCKED
CHANGES: files affected
VERIFICATION: evidence
NEXT: next bounded action
RISKS: new or unchanged
```

Timing is **advisory**, not an enforced timeout, unless the execution tool provides and verifies that enforcement. At a budget boundary, do not start more work under it; keep outstanding work PARTIAL or BLOCKED, and do not kill a running operation in a way that corrupts files or leaves uncontrolled children.

With or without timeboxing, stop after **two unsuccessful retries of the same failure**: the original attempt plus two retries is three failed attempts. Record each; do not reset the count or rerun an unchanged failing command without a reason. Do not weaken agreed checks to fit a budget. Final human delivery acceptance remains separate and PENDING until explicitly given; no merge, deployment or release is implied.

## Zero-friction defaults for small tasks

A plain developer request can serve as the bounded task. A missing `.ai-sdlc-lite/task-context.json` never blocks work. Before proposing edits, confirm the workspace is writable (the installer reports `WRITE PREFLIGHT`); if read-only, report that instead of proposing edits. For small tasks, chat-only result reporting is the default; use RESULT.md when the user asks or the task needs a durable record. One BOV plan approval covers in-scope work; native provider permission prompts are a separate control and are not BOV approvals. Safety boundaries are unchanged.

## Authority, context and checkpoint

**Authority per concern.** Keep one source of truth per concern: vision and roadmap, decisions, operational state, the authorized task (`TASK.md`), results and evidence (`RESULT.md`), and qualification status. Do not copy decisions or status into other files; point to the authority and date any summary. Git is authoritative for technical repository state. `TASK.md` and explicit approval evidence are authoritative for authorized scope and gate decisions. A commit, `kuwaken status` output or a checkpoint never grants authorization.

**Context loading (progressive).** At session start load only the project's own instructions, the installed Skill entry, the checkpoint if one exists, and `kuwaken status`; load the active `TASK.md` and `RESULT.md` when a task exists. Load on demand: sections of this workflow (reconnaissance, micro-cycles, bounded autonomy), [RESULT_CONTRACT.md](RESULT_CONTRACT.md) when writing `result.json`, [SECURITY.md](SECURITY.md) for permission questions. Treat the roadmap, qualification and decision history, changelog and earlier task records as historical and read them only when the task needs them. The framework files bundled under the Skill are reference material, not required reading. Keep framework methodology, project instructions, active task context and historical evidence separate.

**Checkpoint (optional for small tasks; use it for multi-session or interrupted work).** When work is on a pull-request branch, pushed commits and the pull request description replace this file. A replace-in-place Markdown file of at most 50 lines, by default `.ai-sdlc-lite/CHECKPOINT.md` in the project, with these fields: as-of date (do not copy branch or HEAD; run `kuwaken status`); pinned baseline SHA; last verified base (the SHA the work was verified against plus the task id, never the hash of the commit that contains the checkpoint); active task (id, revision, `TASK.md` path); gate states copied from the approval evidence; blockers; pending decision IDs; the next authorized action in one sentence; references. It holds pointers only, never decisions, qualification results or history (history lives in Git). Update it at a gate decision, an interruption or hand-off, and when a blocker or pending decision changes. A checkpoint update is a change like any other: list the file in the task's allowed paths and verify it. Do not update it after Gate 2 to avoid verification; use a separate scoped task. On resume read the checkpoint, `TASK.md`, `RESULT.md` and `kuwaken status`; if they disagree, Git and the approval evidence win and the checkpoint is rewritten.

**Evidence dimensions (not gates).** When the plan is approved, declare which apply: IMPLEMENTED (the change exists), VERIFIED (the stated checks ran; say who ran them), INTEGRATED (it works in its real composition, such as the installed package or the merged branch), VALIDATED (real-world behavior confirmed in the intended environment), HUMAN ACCEPTED (the explicit Gate 2 decision). Small tasks default to IMPLEMENTED, VERIFIED and HUMAN ACCEPTED; the others are NOT APPLICABLE with a reason unless the plan says otherwise. Per-dimension outcomes are PASS, FAIL, PARTIAL, BLOCKED, NOT RUN, UNKNOWN or NOT APPLICABLE; the task outcome stays PASS, PARTIAL or BLOCKED. Never upgrade historical evidence retroactively.

## Bounded autonomy and operational permissions

Three controls are distinct: **BOV authorization** approves the task revision, scope, plan, and checks; **CLI permissions** determine which tool requests can run without another operational prompt; **sandbox enforcement** restricts actual filesystem, network, and command access. A prompt or Skill does not enforce those restrictions. Granting a tool permission does not expand task scope, and blocked access does not authorize a bypass.

Use the narrowest supported permissions for the approved work. Operators may choose invocation-scoped options without changing global settings; the framework does not configure permissions automatically.

| Client | Operational controls and limits |
| --- | --- |
| Codex | For an operator-started local session, `--sandbox workspace-write --ask-for-approval on-request` retains sandboxing while supporting routine workspace work. It does not enforce a task's individual file allowlist or guarantee zero prompts. Managed host policies may override available choices. See the [official CLI reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli). |
| Copilot CLI | Narrow invocation-scoped `--allow-tool` rules can reduce repeated prompts. Version 1.0.109 help supports `write(absolute-path)` for individual edit-tool targets; these rules do not constrain shell commands. Broad shell or interpreter rules may permit more than the intended test. Repository “remember” choices can persist settings; avoid them when only session authority is intended. Tool permissions do not establish that an OS sandbox is enabled or available. See [tool permissions](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/configure-copilot-cli) and [local sandboxing](https://docs.github.com/en/copilot/how-tos/cloud-and-local-sandboxes/using-local-sandboxing). |

Restrict opt-in rules to explicitly authorized files and exact reviewed verification commands for the approved task. Do not grant repository-wide writes, broad interpreter or shell access, use unrestricted allow-all modes, or disable sandboxing to remove prompts. Global settings changes require separate explicit authorization. Native CLI prompts may remain even with a narrow profile; do not claim they can always be eliminated. Required operational prompts are separate from the two BOV human decisions; no new workflow gate, global configuration, or mandatory tooling is introduced.

## Operating two agents: setup, delivery, handoff and recovery

For internal experimental use with Claude Code, and with Codex observationally (no support or qualification claim). These steps use existing files and commands. They were rehearsed offline and then observed once, on one synthetic task, with Claude Code 2.1.332 and Codex CLI 0.172.0 on Linux (2026-11-30); that is an observation, not a qualification.

### Set up a project once

1. Use a standard clone, not a linked worktree: a linked worktree keeps Git metadata outside the project, which sandboxes and `kuwaken delivery` do not handle.
2. Install the Skill for each agent used: `kuwaken init --repo . --target claude-code --apply` and, for Codex, `--target agents`.
3. **Commit the installed Skill files, or list them in `.git/info/exclude`, before the first baseline.** Left untracked, they count as unapproved changes to governance paths and verification is `BLOCKED`.
4. Keep baselines, results, evidence and experience records outside every Git work tree.

### Start and verify a task

1. The operator captures `kuwaken baseline` **once**, before the first edit. Every later session and agent verifies against that record. Never recapture after work started: with uncommitted partial work the new record cannot give `PASS`, and after a commit it can pass while leaving that work out of the comparison.
2. List the checkpoint file in `allowed_paths` unless it is excluded from Git before the baseline.
3. The agent sets `execution_state` to `in_progress` first and `complete` last.
4. Verification is independent only when someone other than the implementing agent re-runs the required checks and `verify` and reads the diff. A second agent's review is recorded as such; it is not an independent person.

### Hand off, interrupt, resume

| Situation | Outgoing session | Incoming session |
|---|---|---|
| Planned handoff | update the checkpoint; leave changes in the working tree or commit only if authorized; stop | as below |
| Usage limit announced | same, with what is done, what is missing and the next action | wait, or hand off; a new provider is a new attempt |
| Abrupt stop | nothing can be assumed | trust Git and the approval evidence over the checkpoint; rewrite the checkpoint |

State in the handoff which approval the successor works under. A step limit written into the checkpoint (for example "do not do the last part yet") binds the successor, which should stop and ask. `verify` cannot tell that work was interrupted: it relies on `execution_state` in the result, so whoever writes the result must not declare unfinished work `complete`. An agent that cannot read the baseline record should say so; the operator runs `verify`.

Incoming session, same or other provider: read `AGENTS.md`, `TASK.md`, the checkpoint and `RESULT.md`; run `kuwaken status`, `git status` and `git diff` against the baseline commit; confirm the Gate 1 approval covers this task revision; continue only inside it. Never reset, clean or discard partial work without the owner. Run only one writing session per clone. Resuming the same provider session (`claude --resume`, `codex resume`) is optional and never replaces these reads. Interrupted work stays `BLOCKED` (`incomplete_execution`) until completed and checked.

### Deliver an exact commit

1. Verify, then commit on a topic branch (authorized only by the brief).
2. Push the identified commit, not a moving name: `git push origin <sha>:refs/heads/<topic>`; confirm with `git ls-remote origin refs/heads/<topic>`.
3. Open the pull request and wait for required checks on that SHA.
4. After Gate 2 accepts that SHA (or an authorized policy-based acceptance holds for an eligible mission), confirm the head still equals it and required checks pass; then, unless merge was withheld, run `gh pr ready <number>` and `gh pr merge <number> --merge --match-head-commit <sha>`, confirm the remote trunk contains it and record closure on the pull request. Delete a branch only through an existing repository setting or when Gate 2 says so. Any new commit needs renewed verification and acceptance. Where the trunk cannot be protected, these checks are guards, not enforcement.

### Autonomous CI recovery and resumable closure

Lessons from operating the autonomous E2E lifecycle (`Commit -> Push -> PR -> CI -> Guarded Merge -> Closure`) across sandboxed agent sessions and host credentials:

- **Host and sandbox boundaries:** Keep model execution sandboxed without GitHub credentials. Consolidate unavoidable host operations (exact-SHA push, PR update, CI polling/rerun, guarded merge, trunk CI confirmation, and temporary branch cleanup) into one idempotent, fail-closed executable script rather than ad-hoc manual commands.
- **Exact-SHA verification and remote custody:** Always push `<sha>:refs/heads/<topic>`, verify `git ls-remote` equals `<sha>`, verify PR `headRefOid == <sha>`, and merge with `--match-head-commit <sha>`. After merge, verify `git merge-base --is-ancestor <sha> origin/main` and merged tree identity before deleting a merged temporary branch.
- **CI discovery race conditions:** A newly pushed commit or merged PR can take several seconds before GitHub Actions registers its workflow run. Poll for run discovery with bounded retries (for example, up to 12 attempts × 5 seconds) and fail closed if no run appears rather than assuming success.
- **Failure classification and cancelled-workflow recovery (OPT-04):** Distinguish transient cancellations (such as `cancel-in-progress` concurrency overlap or runner/download timeout in an untouched job) from genuine code/test failures. Always track exact candidate SHA and workflow run IDs (`gh run watch <id>`). Do not trigger redundant reruns when a valid successful run already exists for that exact candidate SHA; when required checks are genuinely incomplete or failed due to transient runner cancellation with no repository defect, run at most two bounded `--failed` retries on the unchanged candidate. On any non-cancelled failure, capture failed logs, stop fail-closed, diagnose root cause, and never weaken CI or bypass required checks.
- **Local preflight, isolated builds, and Remote-First Engineering (OPT-02):** Before pushing, run a fast `< 10s` targeted preflight (`git diff --check`, affected unit tests, `test_distribution.py` when packaging/Skill paths change, and `website` `check:static` when linked docs change). Build wheels from a clean temporary clone or `git archive` rather than inside the active working tree so ignored `build/` or `*.egg-info/` artifacts never contaminate `kuwaken verify`. For authorized implementation missions, treat the local machine as a working environment only: completion requires verified remote custody of durable project artifacts (public-safe code/docs in the protected remote repository; sanitized restricted evidence in the authorized private evidence repository with SHA-256 manifests).
- **Resumable execution:** Check current PR and trunk state (`OPEN` vs `MERGED`, existing remote SHA, existing `main` CI run) so re-running the host closure script after an interruption resumes safely from the last verified step without duplicate pushes or redundant `ready_for_review` events.

Use the provider's native credential handling. Never paste tokens into prompts, files or command lines. Prefer a credential limited to the one repository where one is configured; otherwise treat each push as account-wide authority and keep the protected branch rules on.

### Codex permissions

Observed with `codex sandbox` on Codex CLI 0.172.0, Linux, without a model session:

- The plain workspace profile cannot write `.git`, so `git add` and `git commit` fail.
- A profile that adds `.git` write access, with hooks and config read-only, allows commits; writes outside the project stay refused.
- With the network proxy that enforces a domain allowlist, the sandbox cannot reach a desktop keyring, so `gh` returns HTTP 401. With the proxy off, authentication worked but the domain allowlist was **not** enforced.

Keep the proxy and sandbox on, and run push and pull-request commands on the host through a native approval prompt (or run them yourself). The launch below changes no settings file; whether an interactive session applies it the same way is not yet verified. Replace `$REPO` with the absolute project path.

```bash
codex -C "$REPO" -a on-request \
  -c "permissions.asl={extends=\":workspace\",filesystem={\"$REPO/.git\"=\"write\",\"$REPO/.git/hooks\"=\"read\",\"$REPO/.git/config\"=\"read\"},network={enabled=true,domains={\"github.com\"=\"allow\",\"api.github.com\"=\"allow\"}}}" \
  -c 'default_permissions="asl"' -c features.network_proxy=true
```

For non-interactive runs, `codex exec` was observed with the user configuration ignored (`--ignore-user-config`), approval `never`, and a permission profile that extends `:workspace`, keeps `.git` read-only and sets `deny` on sensitive home paths. Pass the same options to every `codex exec resume`; the resumed turns recorded the same policy and refused denied paths. That profile still leaves temporary directories writable, and paths it does not list stay readable.

With `.git/config` read-only, push without `-u`. Approve only the exact command shown; do not approve broad `git`, `gh` or shell prefixes. A managed policy may override these options.

### Claude Code permissions

Start in the project clone with the default or `acceptEdits` permission mode and allow the exact verification commands for that session (`--allowedTools`). Do not use `bypassPermissions`. Delivery uses the host's Git credential helper.

## 4. Verify and hand off

Run the agreed checks against the final implementation snapshot. Record exact commands, working directory, environment, exit codes, and relevant output. Distinguish baseline, final, reused, and not-run evidence. Recheck affected evidence after further implementation changes. Map evidence to every acceptance criterion, inspect the final diff and status, and use [CHECKLIST.md](CHECKLIST.md).

Report PASS, PARTIAL, or BLOCKED using the README definitions. Report unavailable facts and measurements as UNKNOWN. Keep elapsed time, retries, observed token categories, billed units, and actual monetary cost separate with sources and measurement windows. Do not infer charges from tokens.

By default, report the evidence and identified delivery snapshot, leave human acceptance PENDING, and stop without an interactive acceptance prompt. The human separately accepts or rejects the identified reviewed snapshot. Retain an explicit acceptance checkpoint when requested by the owner or required by project policy for high-risk delivery. This changes the reporting interaction, not who can accept the work; silence and technical PASS never imply acceptance. Technical PASS and acceptance do not authorize commits, pushes, merges, deployment, publication, tags, paid services, dependencies, or destructive operations beyond the active authorization. Record Deploy as not performed when unauthorized and identify remaining Maintain work or why none is needed.

## Outcome / Time / Tokens

Reuse the existing [RESULT.md fields](templates/RESULT.md#observations). Measurement is optional; missing or unreliable attribution is UNKNOWN, never an assumed zero. Do not delay delivery to build collection infrastructure or add an approval gate.

- **Outcome first:** record delivered behavior, criterion evidence, technical result, and limitations against the checked snapshot. Reuse evidence that still applies and recheck affected evidence after changes. Human acceptance remains separate.
- **Time second:** define the window explicitly. Full task elapsed time runs from before the task prompt through completion of the final delivery response, including planning, approval waiting, implementation, checks, and reporting; exclude fixture preparation or label a different window. The operator captures boundaries outside the agent's response. If only part is observed, label that interval; full delivery time remains UNKNOWN. Elapsed time is not active agent time or human effort; report those only when separately measured.
- **Tokens third:** use reliable native observations with source, categories, session identity, and start/end boundaries. Label task usage separately from session totals. Subtract counters only when established as cumulative for the same uninterrupted session and task window; counter resets, mixed activity, or missing boundaries make task usage UNKNOWN. An agent cannot include its unfinished final response in a complete usage claim.

Record retries separately by named operation, retaining failed attempts. Keep provider-billed units and actual monetary cost separate from tokens, session totals, and retries; each needs its own source and covered window. Do not infer charges from tokens, reconstruct unavailable historical measurements, or claim development acceleration or savings from a single slice.

When observable, record wall-clock elapsed time, observed active execution intervals and human waiting intervals separately in the existing result fields. Name each interval and source; do not infer active execution by subtracting unknown waiting, or count unobserved work as active. Record native CLI permission prompts separately from BOV plan-approval prompts, with categories and counting boundaries. A complete observed window is required to report zero prompts; missing or partial observations are UNKNOWN. No extra instrumentation is required. Report checkpoints at micro-cycle boundaries, not as approval requests; reuse still-valid evidence and avoid redundant checks.

For native permission counts, cite a complete operator-maintained count or CLI trace that includes the permission UI. The agent's tool results or lack of visible prompts are not reliable evidence of zero: operational confirmations may occur outside its context. If only partial operator observations exist, label them as partial and leave the complete count UNKNOWN. Keep those observations separate from BOV approval counts; do not reproduce sensitive transcripts.

For pilot measurement (time to accepted task, corrective interventions, rework cycles, tokens and provider-reported cost, instruction conflicts) use the Observations rows of `RESULT.md`. Record unsuccessful, blocked, abandoned and rejected tasks too, with their terminal status, and read efficiency figures only together with verification and acceptance outcomes. See `docs/research/BENCHMARK_PROTOCOL.md` in the framework repository.

## Optional GitHub mapping

Use this mapping when the project works through GitHub. Local tasks use the same BOV controls without requiring an issue, branch, PR, or merge. Existing repository rules govern the collaboration steps and permissions.

| Step | BOV application |
| --- | --- |
| Task | Bound one slice with scope, criteria, checks, and an approved plan revision. An explicitly approved issue brief may supply the contract; a separate issue is optional. |
| Branch | Isolate the task from unrelated changes, identify the base revision, and preserve existing working changes. |
| Change | Implement the approved slice; record material decisions and stop for scope growth. |
| Tests | Run agreed checks against the final snapshot; record commands, outcomes, and limitations in the result record. |
| PR | Link the task and result; summarize the problem, resulting behavior, and remaining limitations. |
| Review | Inspect the diff and criterion evidence; the human explicitly accepts or rejects the identified snapshot. Recheck affected evidence after review changes. |
| Merge | Follow repository rules and explicit merge authorization for the target and reviewed revision. A merge does not authorize release or deployment. |
| Closure | After integration, synchronize the accepted revision with the canonical remote and record closure, or record a temporary exception with its reason and expiry. Closure is an operational postcondition, not a third human gate. |

### Repository-first lifecycle and closure

Order: authorized task or issue, Gate 1, scoped implementation, verification and review, Gate 2, integration, remote synchronization and closure. Gate 1 authorizes implementation. Gate 2 accepts the verified implementation and authorizes integration; it does not require an already merged pull request. Closure confirms that the integrated revision is synchronized with the canonical remote. A change accepted locally but not synchronized is not remotely closed, and after the repository-first transition it must not stay exclusively local indefinitely. Synchronization and publication still need their own explicit authorization.

A pull-request checklist is advisory and human-reviewed unless a mechanism enforces it. GitHub's approving-review count (zero for the current one-maintainer model) is separate from the human acceptance recorded at Gate 2. This is the AI-SDLC Lite project's own GitHub practice (see [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/9d086d439af29f05a140f0dc69e59b2c35a1a37c/CONTRIBUTING.md)); the framework contracts do not require GitHub, and any Git platform with equivalent mechanisms satisfies them. Before starting work, verify the authorized baseline and recover context from the canonical records, never from earlier conversations.

Permission to implement does not imply permission to commit, push, or create a PR. The approved brief can explicitly authorize those actions together within scope; do not ask again for authority already granted. A Gate 2 acceptance of an exact SHA includes its guarded merge and closure unless the owner withholds merge; release remains separate. Repository permissions and required reviews/checks still apply; release authority remains separate. No GitHub CLI, CI, templates, or additional tooling is required by this mapping.

**Canonical state and supersession.** A later explicit owner-authorized decision supersedes earlier planning records. Canonical state reflects the effective decision while preserving historical traceability: record the amendment, rationale and provenance, keep the previous revision, and never silently rewrite historical evidence.

## Reuse and optional Skill

Preserve completed task/result records and evidence before reusing their paths. For task-specific paths, name them explicitly so the agent does not mistake root templates for the active task.

The reusable result source is [templates/RESULT.md](templates/RESULT.md); root RESULT.md may contain a historical execution report. Preserve its bytes and name a task-specific result path for new work. The task initializer uses the template from the offline framework root; existing task records keep their local result paths. Existing installed bundles and historical records are not automatically migrated.

The optional [KUWAKEN Skill](.agents/skills/kuwaken/SKILL.md) (legacy slug: `ai-sdlc-lite`) points agents to these documents. Explicit Codex invocation with `$ai-sdlc-lite` was demonstrated in the inspected session; [QUALIFICATION.md](QUALIFICATION.md) records the historical evidence and recovered scope incident. See the [README install steps](README.md#install) for setup and [compatibility and qualification](README.md#compatibility-and-qualification) for current provider limits. The Skill adds no authority or enforcement. No global configuration is required by this guide. The two human gates remain the default (`supervised` tier); higher tiers require explicit owner authorization.
