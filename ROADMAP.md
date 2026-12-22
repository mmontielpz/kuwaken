# KUWAKEN: roadmap

## Product-First Experimental Mini MVP Plan (proposed reconciliation 2026-12-13 — requires explicit owner authorization)

Operational direction: **Build → Use → Observe → Improve**. KUWAKEN is preserved as a **Lightweight Deterministic Agentic Engineering Orchestrator**, independently operational without `KARASU`. All accepted milestones (`M00`–`M04-D`, `ST-00`–`ST-04`), capability IDs (`K-001`–`K-022`), accepted engineering guarantees, historical limitations, and deferred research proposals (`HARNESS-MATURITY-001`, `KUWAKEN-BENCHMARK-001`, `KB-PILOT-001`, `HY-11`–`HY-15`, `Inspect AI`/`Harbor`) remain preserved unchanged below. Nothing deferred is marked completed, and this section authorizes no implementation, merge, release, publication, or runtime promotion on its own.

### Active vs. Deferred Workstreams

| Workstream | Status | Focus |
|---|---|---|
| **Track A — Minimum Experimental Engineering Core** | `ACTIVE` (Highest Priority) | Correctness, governance, lifecycle, durable persistence, controlled delivery, disposable E2E qualification |
| **Track B — Minimum Product Experience & Public Readiness** | `ACTIVE` (Independent Parallel) | Accurate README, honest website claims, existing branding, minimum quickstart & bootstrap |
| **Track C — Research, Benchmarks & Advanced Optimization** | `DEFERRED` | Preserved artifacts (`HARNESS-MATURITY-001`, `KUWAKEN-BENCHMARK-001`, `KB-PILOT-001`, `HY-11`–`HY-15`, `Inspect AI`/`Harbor`); resumes after operational maturity and real usage |

### Experimental Mini MVP Execution Sequence

| Stage | Experimental Scope | Deferred / Post-Experimental (Preserved, Not Completed) |
|---|---|---|
| **Stage 1 — Experimental Core** | 1. `M-LIFECYCLE-01A` (`MISSION-CHECK-SCOPE-01`) · 2. `M-CORE-MIN-01` (grant commit-point order, parent-dir `fsync`, `ClosureJournal` ordering, `AUD-04` closure replacement-ref protection) · 3. Explicitly documented manual recovery fallback (`SUPERVISED / POLICY_ONLY`, single cooperating operator, read-only reconciliation, zero auto-replay) · 4. Reproducible offline runtime promotion with rollback · 5. One disposable-project E2E qualification with 1 native provider | Full `M-SAFETY-01` (`AUD-03`/`05`), full `M-SAFETY-02` (`AUD-06`/`12`, `(dev, ino)` lock hardening), `M-LIFECYCLE-02` (`DELIVERY-CONTINUATION-01` automated multi-attempt continuation) |
| **Stage 2 — First Useful Self-Dogfooding** | Use the accepted promoted runtime against a separate candidate workspace for low-risk bounded supervised missions (a candidate never authorizes, accepts, installs, or promotes itself); record wall time, human interventions, retries, verification/delivery/recovery outcomes, and observable resources | Second-provider parity (`Q2`), streamlined CLI aliases (`kw init`/`kw agy`), public PyPI distribution (`M06`), broad refactoring |
| **Stage 3 — Product Iteration & Hardening** | Prioritize full `M-SAFETY-01/02`, `M-LIFECYCLE-02`, provider bootstrap DX, and second-provider qualification from observed self-dogfooding friction | Full adversarial isolation, distributed execution, `KARASU` (`M07`) |
| **Stage 4 — Research & Scientific Qualification** | `DEFERRED` — `HARNESS-MATURITY-001`, `KUWAKEN-BENCHMARK-001`, `KB-PILOT-001`, `HY-11`–`HY-15`, `Inspect AI`/`Harbor`, publication (`M08`–`M10`) | Explicitly NOT Mini MVP prerequisites |

## Canonical milestone sequence M00–M09 (owner-ratified 2026-12-03; aligned by KUWAKEN-STRATEGIC-ALIGNMENT-001)

Planning record only: it authorizes no implementation, merge, release, publication or KARASU work, and each mission needs its own authorization. The canonical roadmap and capability backlog are kept outside the repository; this section mirrors their effective state through `M10` (synced 2026-12-04 after Mission A merge `852f8127`). Milestone identities, capability IDs, dependencies, accepted priorities and historical limitations are unchanged. Historical identifiers (`ST-00`–`ST-06`, `M-01`–`M-14`) below are preserved and never renamed.

| ID | Milestone (aligned label) | State |
|---|---|---|
| M00 | DX Excellence | `CLOSED` (PR #77; branch-deletion cause `UNKNOWN`, K-007) |
| M01 | Foundation Audit | `CLOSED` |
| M02 | Distribution Provenance | `CLOSED_SCOPED` (implementation `ACCEPTED_SCOPED`; full distribution qualification `PARTIAL`; historical ST-03 lifecycle `BLOCKED`; qualified alpha `NOT_AUTHORIZED`) |
| M03-01 | Capability Preflight | `CLOSED_SCOPED` (PR #79; AC-7 accepted within local Fish/Bash fixture; wheel packaging corrected in PR #87) |
| M03-02 | Automatic Evidence & Measurement | `MERGED` (PR #81; trunk code prospectively accepted at `ec6e99f1`; unauthorized historical merge remains an incident, no retroactive authorization) |
| M03-03 | Autonomous Delivery & Recovery | `CLOSED_SCOPED` (`M03-03A` at `ac947fc4`, `M03-03B` PR #83; performance targets and omitted paths remain unverified) |
| M03-04 | Progressive Governance & Permissions | `CLOSED_PARTIAL` (`ACCEPT_SCOPED` mechanisms only; Copilot optimization `NOT_ESTABLISHED`; sandbox/PTY `BLOCKED`) |
| M04 | Installation & Developer Experience | `CLOSED — ACCEPT_SCOPED` (PR #84, merge `edbd0b06`; `pipx` `UNKNOWN`; isolation `NOT VERIFIED`) |
| M04-B | Technical Debt & Repository Consolidation | `OPEN` (A1 PR #85 and Final Consolidation Mission A PR #92 `CLOSED_SCOPED`; E1, E4–E8 remainder and K-016 open) |
| M04-C | Resumable Engineering Lifecycle | `CLOSED_SCOPED` (merge `56d13796`; `POLICY_ONLY` gates; seamless authorization and isolation remain open) |
| M04-D | Token & Resource Efficiency Optimization | `CLOSED_SCOPED` (lean verification/autonomy measurements recorded; non-omission PR CI above 180 s, repeatability on a single observation and tokens/cost `UNKNOWN` remain) |
| M05 | Multi-Provider Hardening, E2E Testing, and Qualification | Qualification pending (candidate-specific per provider/version/platform; Copilot `PENDING_M05`) |
| M06 | Security, Release Readiness, Repository Excellence, Qualified Alpha, and Public Distribution | `NOT_AUTHORIZED` (`M06-A` readiness, `M06-B` repository/website, `M06-C` qualified Alpha, `M06-D` Skills Marketplace, `M06-E` proposed pre-integration benchmark) |
| M07 | KARASU Development and KUWAKEN Integration | `HOLD` |
| M08 | Multi-Domain Validation and Benchmarking | `PROPOSED` |
| M09 | Official Community Launch | `PROPOSED` (separate from M06 package availability) |
| M10 | Scientific Publication | `PROPOSED` (traceable research evidence and separate publication authority) |

**Priorities within existing capabilities.** Automatic baseline capture, reusable evidence custody, canonical mission state, continuous verification and minimal human intervention are delivered by the existing capabilities below, with no new IDs.

| Capability | Priority | Milestone |
|---|---|---|
| K-001 Capability Preflight | P0 | M03-01 |
| K-002 Capability Classification | P1 | M03-01 |
| K-003 Artifact Identity | P0 | M02 → M03-02 |
| K-004 Distribution Provenance | P0 | M02 |
| K-005 Independent Evidence | P0 | M03-02 |
| K-006 Native Delivery | P1 | M03-03 |
| K-007 Delivery Reconciliation | P0 | M03-03 |
| K-008 Artifact-first Reporting | P1 | M03-02 |
| K-009 Mission Recovery | P0 | M03-03 |
| K-010 Approval Ergonomics | P1 | M03-01 → M03-04 |
| K-011 Optional Execution Profiles | P1 | M03-04 |
| K-012 Provider Qualification | P0 | M03-04 mechanisms; M05 complete |
| K-013 (+K-018) Native harness capability and version identity | P0 | M03-01 |
| K-014 (+K-015) Mission-scoped permission profiles | P1 | M03-04 |
| K-016 (+K-017) Secure provider bootstrap and legacy Skill migration | P1 | M04 |
| K-019 (+K-020) Technical isolation and credential scope verification | P0 | M03-01 / M03-04 |
| K-021 (+K-022) Portable capability definitions and budget ledger | P2 | M03-02 |

**Deterministic Lightweight Orchestrator (OD-52).** A core capability delivered through the existing resumable lifecycle and delivery capabilities (M04-C, M03-03; K-007, K-009), with no new milestone. Immediate target: balanced operational maturity of 8/10, sufficient to build KARASU using KUWAKEN; 9/10 engineering excellence follows from real use and measurement. The scale is a judgment, not a measurement. Planned slices, each needing its own authorization: S0 live self-dogfooding; S1 enforced local verification; S2 post-commit recovery; S3 bounded correction.

The owner elevated K-007 to P0 on 2026-12-03 (previous revision preserved externally). The target developer experience (two ordinary gates, no redundant approvals, no blanket permissions) is a qualification target, not a demonstrated capability. [Dogfooding Case Study #001](docs/research/RESEARCH_AGENDA.md#9-dogfooding-case-study-001-m03-01-capability-preflight) feeds M03-02 to M03-04. Branch and release workflow: [CONTRIBUTING.md](CONTRIBUTING.md#branch--release-governance-d04).

## KUWAKEN Experimental Alpha Operational Roadmap (`ST-00`–`ST-06`, owner-approved 2026-12-02)

Immediate operational sequence to transition **FORGI** (*The Adaptive AI-SDLC*) into **KUWAKEN** (*Agentic Engineering Framework*, proposed experimental version `2.0.0a1`, MIT license) for minimum sufficient open-source alpha distribution and subsequent **KARASU** adoption. Blocks are milestones, not mandatory separate missions or PRs; group compatible work to minimize total engineering cost, CI runs, and owner interventions. **Master Roadmap V3** below remains preserved on **HOLD** as long-term product vision beyond alpha scope.

| Milestone | Scope | Status |
| --- | --- | --- |
| **ST-00 — Foundation and Delivery Audit** | FORGI Phase 01 Foundation (`PR #66`, `PR #67`, `PR #68` `main@5816d7a8`, tree `c950338d`) + Engineering Delivery Excellence audit (`CI/website` pinned Playwright container `3m34s`, full CI `3m46s`). | **CLOSED_ACCEPTED / PASS** |
| **ST-01 — Strategic Roadmap and Launch Readiness** | Roadmap sync (`ST-00`–`ST-06`), minimum `KUWAKEN` naming qualification (`CONDITIONAL_GO`), release gap analysis, repo/branch inventory, 4-provider readiness matrix, scoped remote custody (`mmontielpz/ai-sdlc-lite-evidence@4889d2d8`), and ST-02 plan. | **CLOSED_ACCEPTED** (PR #69, `main@96350de1`) |
| **ST-02 — KUWAKEN Migration and Engineering Consolidation** | Complete identity migration (`kuwaken` `2.0.0a1`, CLI `kuwaken` + legacy `forgi`/`ai-sdlc`, Skill `kuwaken`, `adapters/agents/agy/`), original Kuwa beetle SVG/pixel/terminal/WebP/social assets, website identity, Modified Option A optimizations (`OPT-01` `pages.yml` container pin, `OPT-02` `<10s` preflight & clean wheel build, `OPT-04` CI recovery guidance, `OPT-06` doc consolidation), **Frozen Engineering Core**, and alpha feature freeze. | **CLOSED_ACCEPTED** (PR #70, `main@a3911f47`, tree `5f0331ed`) |
| **ST-03 — Native Multi-Provider Qualification** | Reusable minimum live qualification protocol across all 4 mandatory P0 providers: **Claude Code**, **Codex**, **Antigravity / AGY**, and **GitHub Copilot** (native CLI/auth only; zero direct commercial APIs or paid credits; `docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md`). | **CLOSED_ACCEPTED** (PR #71, `main@945d3b7a`, 4/4 PASS; independent human `G3`/`G10` pending) |
| **ST-04 — Repository Consolidation and OSS Readiness** | Public UX simplification (`TD-UX-001`), repo/branch hygiene, OSS governance & `RG-1`–`RG-8` readiness (`docs/release/ST05-RELEASE-READINESS.md`), future `/kuwaken` base-path fixes, Remote-First custody (`mmontielpz/ai-sdlc-lite-evidence` + `OD-36`), clean-room recovery, independent human `G3`/`G10` (`CLOSED_ACCEPTED`), and `TD-PERF-001` record. | **CLOSED_ACCEPTED** (PR #72, `main@1ae86c8d`; human `G3`/`G10` `CLOSED_ACCEPTED`, `RG-4 PASS`) |
| **ST-05A — Public Presence** | Canonical `mmontielpz/kuwaken` repository rename, metadata/social preview, and `https://mmontielpz.github.io/kuwaken/` GitHub Pages deployment (experimental source availability only; zero PyPI/release claims). | **CURRENT MISSION** (`KUWAKEN-ST05A-PUBLIC-PRESENCE-001`, owner-authorized) |
| **ST-05B — Package Distribution** | Formal `2.0.0a1` PyPI package publication, GitHub pre-release/tag, `CODE_OF_CONDUCT.md` private contact, archived branch retirement decision, `OD-36` disposition, and forward-fix release policy (`RG-2`/`RG-7`/`RG-8`). | **Deferred / Gated** (pending owner authorization) |
| **ST-06 — KARASU Adoption** | Reactivate **KARASU** using the versioned `kuwaken` alpha release as the first strategic consumer and real engineering feedback source. **TAKO**, **KERN**, and other projects remain on **HOLD**. | **Planned** (post-alpha) |

- **Modified Option A Optimizations:** Include `OPT-01` (`pages.yml` pinned Playwright container), `OPT-02` (`<10s` preflight & isolated wheel builds), `OPT-04` (CI recovery avoiding redundant reruns), and `OPT-06` (doc deduplication) in `ST-02`. Defer `OPT-03` (Python test parallelization), `OPT-05` (website CI splitting), `OPT-07` (`ME-02` runtime `contract_digest`), `OPT-08` (post-merge CI deduplication), and formal scientific benchmarking (`OPT-09` split: mandatory minimum live provider qualification in `ST-03` vs. deferred scientific benchmarking).
- **Frozen Engineering Core:** Stabilize `scripts/verify_scope.py`, `/1` schemas, `registry_version: 1`, golden fixtures, stdlib-only Python `>=3.9` core, immutable CI pins, historical evidence/baselines, and alpha feature scope; unfreeze only for security vulnerabilities, critical correctness defects, compatibility blockers, or coordinated dependency updates.
- **Long-Term HOLD (preserved, deferred beyond alpha):** Comprehensive Engineering Use Case Library, Advanced Engineering Lab, comprehensive architecture redesign, advanced CPU/RAM/algorithm optimization, full cross-platform qualification, specialized knowledge packs, additional providers, local model integrations, advanced autonomy, comprehensive product experience redesign, and formal scientific research/publication.

## Master Roadmap V3 (owner-approved 2026-12-02; preserved on HOLD beyond alpha scope)

Single active program structure for **FORGI** (*The Adaptive AI-SDLC*). Phases advance by exit evidence, not dates, and authorize no release, publication, or implementation on their own.

| Phase | Program Scope | Current Status |
| --- | --- | --- |
| **01. Foundation** | Identity (`FORGI` / `forgi-sdlc` / dual CLI / canonical Skill), deterministic verifier, BOV governance, native `references/` Engineering Knowledge Foundation (`WP-1`–`WP-3`), and adaptive methodology evolution (`ME-01`–`ME-08`). | **In progress** (PR #66 & PR #67 `CLOSED_ACCEPTED`; `FORGI-ADAPTIVE-METHODOLOGY-EVOLUTION-001` in review) |
| **02. Product Engineering** | Core FORGI product capabilities, provider integrations (Claude Code, Codex, GitHub Copilot, AGY), Engineering Use Case Library expansion driven by real demand, and internal `L0`–`L7` maturity progression (`L3-A`/`L3-B`/`L3-C` proposed minimum qualification samples, separate from authorization tiers). | **Next** (after Foundation closure) |
| **03. Engineering Excellence** | Deep architectural, code, and security audits; performance and resource optimization; justified technical debt paydown; and technical qualification (`G3`/`G10`, person-recorded smoke, offline/remote custody `OD-36`). | **Planned** |
| **04. Product Experience** | Branding, visual identity, design system, website, documentation, onboarding, and open-source governance (CoC contact, trademark clearance, attributions, legacy branch retirement notice). | **Planned** |
| **05. Public Release** | Release engineering, `RG-1`..`RG-8` gate closure, public package publication (`forgi-sdlc`), and public launch — strictly pending explicit owner release authorization (`OD-10`). | **Gated / Not authorized** |

- **Scientific Research (Transversal, non-release-blocking):** Controlled benchmarks (`BENCHMARK_PROTOCOL.md`), comparative methodology studies (`COMPARISON.md`), empirical autonomy/efficiency evaluation (`M1`–`M5`, `R01`–`R08`, `HY-01`–`HY-10`), and scientific publication run transversally across phases and do **not** block public release.

## Strategic Horizons H1–H6 and Current Sequence (horizons aligned 2026-11-27, AI-SDLC-LITE-STRATEGIC-DOCS-ALIGNMENT-001)

**Current status:** `2.0.0.dev3` candidate (`EXPERIMENTAL`; frozen `2.0.0.dev1` baseline preserved; `Q1` PASS, `Q2` PARTIAL, `Q3` NOT_MET, `G3`/`G10` PENDING). See `VISION.md`, `docs/research/RESEARCH_AGENDA.md`, `docs/engineering/ENGINEERING_BASELINE.md`, `docs/engineering/FINDINGS_REGISTER.csv`, and `docs/engineering/METRICS_CATALOG.csv`.

This is the single active strategic roadmap. Horizons `H1`–`H6` (OD-15) give direction; they are **not** executable missions, carry **no dates**, and are advanced by exit evidence, not by time. Identifiers are preserved: horizons H1–H6, finding priorities P0–P3, gates `G1`–`G10`, tracks `R01`–`R08`, metrics `M1`–`M5`, missions `M-01`–`M-14` (accepted Deep Audit, finding IDs `DA-*`), decisions `OD-*`/`D*`/`RG-*`. The strategic identity (North Star, pillars SP-01–SP-06) is in `VISION.md`. Historical stages, Part A/B and decisions D1–D14 below are unchanged; "P0–P6" in Part B means phases, not finding priorities.

**Current position (updated 2026-12-02, PR #66 & PR #67 closed, Master Roadmap V3 active):**
- **PR #66 (`FORGI-IDENTITY-MIGRATION-001`) `CLOSED_ACCEPTED` (`main@cce7b89a`, tree `8471925b`):** Commercial brand **FORGI** (*The Adaptive AI-SDLC*), distribution `forgi-sdlc`, dual CLI (`forgi` + legacy `ai-sdlc`), preserved `ai_sdlc` Python namespace and `/1` contracts, canonical `.agents/skills/forgi/SKILL.md` with fail-closed legacy Skill migration, and preserved canonical 48×48 pixel-art robot mascot.
- **PR #67 (`FORGI-ENGINEERING-KNOWLEDGE-IMPLEMENTATION-001`) `CLOSED_ACCEPTED` (`main@dc404fb9`, tree `38f989fb`):** Native `references/` progressive-disclosure Engineering Knowledge Foundation (`WP-1`–`WP-3`: 3 practice modules + 3 initial **Engineering Use Case Library** playbooks: `repository-audit`, `repository-migration`, `website-engineering`, explicitly separating historical dogfooding from qualified experiments) with zero new runtime dependencies or schemas.
- **Adaptive Methodology Evolution (`FORGI-ADAPTIVE-METHODOLOGY-EVOLUTION-001`, in review):** Evolves `WORKFLOW.md`, `RESULT_CONTRACT.md`, and `.agents/skills/forgi/SKILL.md` with adaptable capabilities (`Understand`, `Design`, `Build`, `Verify`, `Deliver`, `Learn`), four-axis trust & `L0–L7` separation, refined MSE, `DECLARED`/`OBSERVED`/`DERIVED` provenance, closed-loop experience evolution, 8-scenario offline validation, and Master Roadmap V3 synchronization.
- **Engineering Lab & Qualification:** `Q1` deterministic CI PASS; `Q2` PARTIAL (`G3`/`G10` independent human clean-room PENDING); `Q3` NOT_MET (0 real pilots). Remaining public-release blockers: formal trademark screening (IMPI/USPTO/EUIPO/WIPO Classes 9/42/41 covering `FORGI`/`Forigi`/`FORGE`), `OD-36` custody follow-up (due 2026-12-27), `G3`/`G10`, person-recorded smoke, CoC contact, and `RG-1`..`RG-8`.
- **Historical baseline record (`2026-12-01`):** `2.0.0.dev1` remains the frozen `EXPERIMENTAL` baseline, `2.0.0.dev2` added two-gate operational evolution and Minimum Sufficient Engineering, and `2.0.0.dev3` (`AI-SDLC-LITE-AUTONOMOUS-GOVERNANCE-001`) introduced risk-based authorization tiers (`supervised`, `delegated`, `standing`), policy-based acceptance for eligible missions, the autonomous E2E lifecycle with bounded corrective iterations, and the formalized 8-point Minimum Sufficient Engineering standard while preserving `dev1`/`dev2` verifier and schema compatibility. H1 is in progress: the framework, verifier correctness changes (PR #50), distribution (PR #51), project website, open-source presentation (PR #53), offline measurement contract (PR #54, OD-46), and benchmark design without runs (PR #55, OD-47, OD-48) are integrated; release engineering, platform and agent qualification, and independent-person evidence are open. **No implementation mission is authorized by this roadmap, and public distribution is not currently authorized** (OD-10). Both human gates (`supervised` default) and `G1`–`G10` stay in force; no qualification exception is approved.

### Sequence through W01 (OD-28, recorded 2026-11-27)

**Amendment (OD-38, 2026-11-28).** W01 is **on hold**; its first slice is recorded as PARTIAL and not accepted. W02 is prioritized and no longer waits for W01. Completion of W01 is no longer a specific prerequisite for the experimental release. This replaces the ordering in steps 4 to 6 below, which are preserved as the earlier record. Release gates (including `G7` in full), qualification criteria, research and evidence requirements are unchanged, and nothing here authorizes implementation, publication or release.

This sequence records order only and authorizes nothing; each step needs its own approval. OD-28 places W01 before the experimental public release, which amends the order of stages 4 and 5 in the stage sequence below; that text is preserved.

1. S9a (decisions, evidence anchors, roadmap alignment): Gate 1, implementation, Gate 2, integration, then synchronization confirmed as the closure postcondition.
2. Evidence custody execution and restore (separate Gate 1), with the M-02 slice beside it.
3. S9b: custody status and M-01 closure.
4. M064-A (W01 scope and measurement), W01 preflight (live execution and RG-6 budget separately authorized), then W01.
5. After W01: W02, the official website of the methodology and framework ecosystem (OD-32). M-13 follows the focused M-12 complement (OD-33) and pre-registration. The relative order of W02 and M-13 is open.
6. Experimental release only when the release policy and gates permit (OD-10, OD-32).

At most two missions are active at once. W01 requires step 1 integrated, a pilot evidence custody decision (OD-29), M064-A and preflight. Completing steps 2 and 3 first is preferred, not required.

### M-01 closure criteria (OD-29, OD-30; recorded 2026-11-27)

**M-01 closed on 2026-11-27**: final change accepted at Gate 2 and merged (`f2b28672af8b398e11fc9d66033f5aaae4c050ca`), post-merge CI run `46081647064` passed, local and remote `main` synchronized, and the restore repeated against `main`. Open follow-ups are listed below the table.

| ID | Criterion | State at closure |
|---|---|---|
| C1 | `main` is default and its ruleset is read back at closure | met: read back 2026-11-27 |
| C2 | legacy `master` and `develop` frozen and retained, decision recorded, `master` install URL preserved | met (OD-30) |
| C3 | essential evidence in the approved private repository, anchored by digest in the public index | met: 8 essential evidence IDs uploaded and verified; anchors are on `main` |
| C4 | restore of all essential evidence in a clean environment (fresh clones, no original evidence folders), digests matching public anchors, legacy tip checks passing, record reviewed at Gate 2 | met: restored from the private repository into an empty directory, before and after integration, and accepted at Gate 2; same machine only, an independent machine was not tested |
| C5 | available originals in restricted storage with verified copies, or a recorded owner exception (OD-21) | met by recorded exception until 2026-12-27 (OD-36): encrypted local package verified; **offline and remote copies outstanding** |
| C6 | missing records listed as `MISSING_OR_UNKNOWN` and accepted at closure | met: listed and accepted at Gate 2 |
| C7 | current documents reconciled through pull requests with `ci-gate` | met: integrated |

The final change gets Gate 2 before integration. Remote synchronization is then confirmed as the closure postcondition, not as a further approval. Closure does not require branch deletion, optional evidence migration, sanitized copies, bundle upload, immutable releases or tag protection (M-04). Rejection of direct pushes, force-pushes and deletion is `NOT_TESTED`; closing with that limitation needs owner acceptance.

### Horizons

| H | Direction | Exit evidence (advances the horizon) | Pillars |
|---|---|---|---|
| H1 | Professional Foundation: a credible, secure, maintainable pre-release on Ubuntu 24.04 with Claude Code evidence, for the Developer Preview audience (OD-17) | accepted release path, gates met or release policy resolved, current claims table, owner-approved release decision | SP-04, SP-06, SP-02 |
| H2 | Efficient Agentic Engineering: measure, against a native-agent control and with failures included, whether BOV improves quality-adjusted cost | pre-registered pilot or benchmark data (`M1`–`M5` plus candidates), reported with null and negative results | SP-01, SP-05 |
| H3 | Multi-Agent Interoperability: same task and evidence contracts across agents; value of multi-agent roles tested, not assumed | two agents observed on one contract; multi-agent arm result against single-agent | SP-02, SP-03 |
| H4 | Adaptive Engineering Intelligence: experience-driven adaptation and routing tested | effect or null result on rework and time | SP-03, SP-01 |
| H5 | Autonomous Engineering: bounded autonomy classes with preserved accountability (`A3`–`A5` are research candidates, OD-16) | escaped-defect and intervention data plus an explicit owner decision | SP-03, SP-04 |
| H6 | Open Industry Standard (ambition): independently implementable specification, conformance and community | independent implementation and external adoption evidence | SP-06, SP-02 |

H2 research is **not** blocked on completing H1: early measurement and pilot design may proceed before any public release (framework overhead, `M1`–`M5`, efficiency observations as early as practical), each needing its own execution authorization. W01 was selected as the first real-world pilot; it is on hold without acceptance, and W02 is prioritized (OD-38). A single pilot supports no causal claim.

### Priority consolidation (OD-45, 2026-11-29)

This table places the current priorities on the existing horizons, tracks, hypotheses and missions. It adds no mission, gate or authorization, sets no order, and replaces no hypothesis, protocol or release criterion. Nothing in the "state" column is a qualification claim.

| Priority | H | Existing anchors | State today |
|---|---|---|---|
| Measurement and observability | H2 | `M1`–`M5`, `METRICS_CATALOG.csv`, `R01`, `GF-09`–`GF-11` | defined; experimental record contract and offline tool integrated (OD-46); not captured consistently, no benchmark data |
| Deterministic verification benchmarking | H2 | `R07`, `docs/research/VERIFICATION_STUDY.md` | synthetic regression study exists; not a research result |
| Native-versus-framework controlled experiments | H2 | `HY-01`–`HY-05`, `BENCHMARK_PROTOCOL.md`, M-13 | no runs; design integrated in `BENCHMARK_PROTOCOL.md` (OD-47); needs an independent evaluator (OD-48), pre-registration and authorization (RG-6) |
| Comparative methodology benchmarking | H2 | `COMPARISON.md`, M-13 | preliminary qualitative comparison; no runs |
| Minimum sufficient governance and a Fast Path | H2 | MSI, SP-01, `R01`, `HY-04` | Fast Path is an undesigned candidate; no gate may be weakened without an owner decision |
| Provider-neutral delivery continuity | H3 | SP-02, `adapters/`, delivery and result contracts | declarations and contracts only; no provider qualified |
| Multi-agent delegation, coordination and independent verification | H3 | `A3`, SP-03, `R07` | research candidate; no orchestration is implemented |
| Multi-agent benchmarking | H3 | `HY-06` | not started; a single agent remains the comparison |
| Experience-driven engineering | H4 | `R06`, `HY-07`, `GF-04` | local journal is experimental; no analysis or adaptation |
| Adaptive strategy selection | H4 | `R03`, `R04`, `L0`–`L4`, `GF-18` | conceptual |
| Progressive bounded autonomy | H5 | `A3`–`A5`, `HY-08` (OD-16) | `A1` and `A2` only; both human gates retained |
| Independent qualification | H1, repeated for each later claim | `G3`, `G10`, M-07, M-11, `GF-06` | not met |
| Scientific reproducibility and publication | H2 to H6 | `R08`, `HY-10`, stage 11 | no publication; no scientific contribution claimed |

Publication follows evidence, not a date. An individual contribution may be published on its own once its protocol, data, limitations and reproduction route are mature and the owner authorizes it; stage 11 below remains the consolidated benchmark publication. `G1`–`G10` and release decisions are unaffected.

### Internal experimental baseline and dogfooding (OD-49, 2026-11-30)

Current direction within H1 and H2; it adds no horizon, gate or release authorization, and the release sequence, qualification and `G1`–`G10` stay as written. Order: operational readiness (OPERATIONAL-READINESS-001, integrated, PR #56); freeze one identified internal baseline (the V1 Experimental tier, `tasks/AI-SDLC-LITE-OPERATIONAL-READINESS-001/FREEZE_CHECKLIST.md`); use it on separately authorized projects in stages (disposable rehearsal; one low-risk project; a brownfield project; both agents with real handoffs; at least four unlike uses); collect observations without changing the frozen framework except under the controlled patch policy; decide the next version from that evidence. Dogfooding counts toward `G7` only if recorded to its standard. Each step needs its own authorization. Freeze preparation is in review (OD-50); no baseline is frozen and no dogfooding has started.

### Delegated autonomy qualification strategy and proposed KARUSU validation program (2026-12-01 — proposed, unauthorized)

Within H2 and H5, `2.0.0.dev3` defines risk-based authorization tiers (`supervised`, `delegated`, `standing`) and policy-based acceptance for eligible missions without weakening branch protection, security policies, or independent review (self-review is not independent review). Higher autonomy (`delegated` and `standing`) is **not** active by default and requires qualification evidence before owner activation (see `QUALIFICATION.md`).

A staged **KARUSU validation program** is proposed to gather real-world evidence across heterogeneous workloads before granting higher autonomy: (1) local intelligence, (2) UI/UX, (3) JACK, (4) TAKO, (5) existing applied AI products, (6) websites, and (7) self-hosted engineering. All observations reuse existing `RESULT.md` and `docs/MEASUREMENT_CONTRACT.md` (`M1`–`M5`) contracts rather than duplicating metrics. **This program is proposed only:** nothing in KARUSU is modified, no run is authorized here, and each stage requires explicit owner authorization.

### Next queued mission: `AI-SDLC-LITE-REPOSITORY-CONSOLIDATION-001` (NOT YET AUTHORIZED)

Recorded as the next planned mission following Gate 2 closure of `AI-SDLC-LITE-AUTONOMOUS-GOVERNANCE-001`: repository audit, legacy branch retirement, `README.md`, documentation, website, release readiness, and autonomous qualification. **Status: queued only; not authorized and not executed.**

### Product-driven evolution and preliminary competitive research agenda (2026-12-01 — PRELIMINARY, NOT AUTHORIZED)

AI-SDLC Lite will evolve through real-world software engineering projects — including KARUSU, JACK, TAKO, and future open-source or commercial products — using an experience-driven loop:

`Build → Observe → Measure → Learn → Improve → Validate`

Real product delivery and empirical evidence come **before** competitive claims or speculative framework expansion. Once sufficient real-world project experience exists, future comparative research should evaluate comparable workflows against:

- Native coding agents without a framework
- AWS AI-DLC
- AI-SDLC Framework
- Spec Kit
- BMAD Method
- OpenSpec
- AI-SDLC Lite
- KARUSU-assisted engineering

**Status:** Preliminary research agenda only; **not** an authorized benchmark campaign, and no competitive superiority claim is made.

### Existing stage sequence (accepted 2026-11-21; unchanged) with horizon mapping

1. **Framework Foundation** *(Implemented on `develop`)* — Deterministic `ai-sdlc` CLI, BOV contracts, wheel distribution, worktree `init` & Skill lifecycle.
2. **Open Source Readiness** *(Implemented on `develop`)* — Repository/branch hygiene, redesigned `README.md`, canonical Mermaid diagrams, minimal governance, engineering baseline (`GF-02` local triage optional).
3. **Research & Competitive Intelligence** *(`R001` `PARTIAL` closeout; `0` benchmark runs)* — Formalized tracks `R01`–`R08`, [RESEARCH_TODO.md](https://github.com/mmontielpz/ai-sdlc-lite/blob/main/docs/research/RESEARCH_TODO.md), [COMPARISON.md](https://github.com/mmontielpz/ai-sdlc-lite/blob/main/docs/research/COMPARISON.md) (preliminary qualitative comparison), and [BENCHMARK_PROTOCOL.md](https://github.com/mmontielpz/ai-sdlc-lite/blob/main/docs/research/BENCHMARK_PROTOCOL.md).
4. **Experimental Public Release** *(Planned, pending owner `RG-2`/`RG-3`)* — Release from `main` (`GF-05`; the earlier develop → master promotion plan is superseded by OD-24), address/disclose `G3`/`G10` (`GF-06`), and publish pre-release wheel + SHA-256.
5. **Website Projects & Products (First Real-World Domain, before JACK; M064 Ready)** — Transitioning immediately to `W01` under supervised Gate 1 / Gate 2 using frozen `2.0.0.dev1` (research completion is not a prerequisite); candidate progression across greenfield, incremental changes, maintenance, bug fixing, and refactoring (`GF-07`, `GF-09`, `GF-10`, `GF-12`):
   - `W01` — Static website
   - `W02` — Product/documentation website
   - `W03` — Dynamic website
   - `W04` — Full-stack web application
   - `W05` — AI-powered web application
   *(Candidate projects, not rigid delivery commitments.)*
6. **Controlled Benchmarking** — Repeated-run, statistically grounded comparisons and Pareto frontier / ablation studies (`GF-11`, `GF-17`).
7. **Evidence-Driven Framework Optimization** — Targeted framework improvements justified by Website & benchmark evidence (`GF-01`, `GF-03`, `GF-04`, `GF-08` — exploratory candidates, not commitments).
8. **Adaptive SLM/LLM Execution Research** — Explore conceptual `L0`–`L4` routing and Minimum Sufficient Intelligence (`GF-18`).
9. **Experience-Driven Adaptation** — Cross-project Experience analysis and safe policy adaptation (`GF-04`, `GF-18`).
10. **Cross-Domain Generalization** — Later domains after Website: **JACK**, **TAKO**, **Private Project A**, and **Physical AI** (`GF-16` if cross-OS demand arises).
11. **Scientific Publication** — Reproducible benchmark package and arXiv preprint.

Horizon mapping: stages 1, 2, 4 → H1 (stage 4 is the Developer Preview ladder step; naming and policy open, see below); 3, 5, 6 → H2 (W01 is the first evidence source; W02 also supports H1 communication); 7 → H2 then H3; 8, 9 → H4; 10 → H4–H5 (GQ/private-project stay outside the critical path, OD-09); 11 → H2 for demonstrated results, H6 for a specification. Tracks: `R01`, `R02`, `R05` → H2; `R07` → H1–H3; `R03`, `R04`, `R06` → H4; `R08` → H2 to H5.

### Mission index (Deep Audit `M-01`–`M-14`; authorization is recorded per mission)

Classes: **Committed** (owner-accepted sequence), **Proposed** (near-term, needs its own Gate 1), **Conditional** (only on a trigger or decision), **Research** (needs separate execution authorization). Priority and findings are those of the accepted audit.

| Mission | H | Class | Priority · findings | Dependency / note |
|---|---|---|---|---|
| M-01 GOV-TRUNK-001 | H1 | **Closed 2026-11-27** (criteria above); open follow-up: restricted copies by 2026-12-27 (OD-36); push and deletion rejection NOT_TESTED | P0 · DA-D09-01..03, DA-D10-04, DA-D08-04 | trunk `main` (OD-24, OD-26); legacy branches frozen and retained (OD-30); custody per OD-29, OD-35, OD-36; before any tag |
| M-02 SEC-DOC-001: Security, Privacy and Information Governance | H1 | Minimum slice (classification, pilot data handling, verifier disclosure) integrated; remaining scope open, including a follow-up content review that needs its own Gate 1 | P1 · DA-D08-01(R1), -04, -05, -06 | documentation only; discloses current untracked-content behaviour; adds information classification, evidence privacy, commit identity and retention |
| M-03 VERIFIER-UNTRACKED-001: verifier confidentiality and scope integrity | H1 | Correction integrated 2026-11-28 (OD-40, PR #44); not independently reviewed; release-blocker status not yet declared closed | P1 · DA-D08-01 | untracked contents are read only with authorization; ignored contents are not compared and file names are recorded; deterministic scope verification must not be weakened |
| M-04 RELEASE-ENG-001 | H1 | Proposed | P1 · DA-D10-01..03, DA-D09-05/06 | needs RG-1, RG-2, RG-3 and the release-policy decision |
| M-05 OSS-HYGIENE-001 | H1 | Partly addressed by PROFESSIONAL-OSS-READINESS-001 (2026-11-29, PR #53) | P2 · DA-D11-01/02 | community files; a private conduct contact and hosted settings still need the owner |
| M-06 PLATFORM-PREFLIGHT-001 (resumes WSL2-001, suspended) | H1 | Deferred (OD-31); suspended work and evidence preserved | P1 · DA-D06-01 | WSL2 claim only if observed; needs the hygiene decision first |
| M-07 AGENT-QUAL-001 | H1 | Proposed | P1 · DA-D04-01/02, DA-D07-03 | live budget and authorization pending (RG-6); one exact Claude Code version |
| M-08 DOCS-IA-001 | H1 | Partly addressed by PROFESSIONAL-OSS-READINESS-001 (2026-11-29, PR #53) | P1 · DA-D01-01/02, DA-D12-01..03 | `README.md` rewritten; root files not relocated; remaining findings not re-assessed |
| M-09 W01 | H2 | **On hold** (OD-38); first slice PARTIAL, not accepted | P1 · DA-D03-03, DA-D13-02 | static personal website; resumption needs separate authorizations |
| M-10 SITE-W02 | H2 | **Published** 2026-11-28 (OD-42, PR #45); Website 1.1.0 published (OD-43, PR #47); closed | P2 · DA-D12, DA-D14-01 | no longer waits for W01 (OD-38); `website/`, Astro and Starlight (OD-41); no release or qualification claim |
| M-11 INDEP-QUAL-001 | H1 | Proposed | P1 · DA-D13-02, DA-D05-01 | independent person (RG-8) for `G3`/`G10` |
| M-12 BENCH-RESEARCH-001 | H2 | Completed: accepted 2026-11-27 with limitations (EB-07 and part of EB-03 unresolved; no benchmark run) | P2 | focused non-blocking complement before M-13 pre-registration (OD-33); network access needs authorization |
| M-13 BENCH-001 | H2 (arms later H3/H4) | Research | P3 · DA-D13-01 | needs pre-registration and execution authorization |
| M-14 ARCH-DEBT-001 | H1 | Conditional | P3 · DA-D02-01..04 | only when its triggers occur |

Candidate shortest path to a Developer Preview (owner decisions, then M-01, M-02, reduced M-08, reduced M-04, M-07, M-11, with M-03 as a candidate blocker) is estimated in the accepted audit at about 7–13.5 working days; that estimate is unvalidated and no date follows from it. Keep at most two active missions at once, documentation before code.

### Owner direction recorded here (not decisions; no OD number assigned)

- **Security posture:** secure-by-default is the intended posture. The verifier's reading and SHA-256 hashing of all untracked files (DA-D08-01) is a **candidate public-release blocker** until its confidentiality and scope-integrity implications are resolved; fail-closed behaviour with explicit authorization for additional inspection modes is to be evaluated. No implementation is approved, and deterministic scope verification must not be weakened. Until resolved, public claims must not present the verifier as safe on arbitrary working trees. **Update 2026-11-28:** the correction approved in OD-40 is integrated (PR #44). The text above is the earlier record; the limitation on public claims stays.
- **Governance (OD-20, OD-24, OD-26, OD-29, OD-30):** Repository-First Governance is operational for code and documentation: `main` is the default branch and canonical trunk, protected by an active ruleset (PR, strict `ci-gate`, no bypass actors, no force-push or deletion), merge commits only. Legacy `master` and `develop` are frozen by a second active ruleset and retained; eventual retirement needs the OD-30 conditions and separate authorization. Essential evidence is held in a private companion repository and restricted originals remain local until 2026-12-27 (OD-36). Immutable releases and tag protection remain pending and each needs its own approved plan. M-01 closure follows the criteria above.
- **Release policy:** the existing contradiction between `docs/engineering/ENGINEERING_BASELINE.md` and `docs/product/RELEASE_GATES_RECONCILED.md` must be resolved before public distribution. "Developer Preview" does not bypass security, correctness or qualification requirements, and private evaluation stays distinct from public distribution. No blanket exception is approved.
- **Platforms (OD-31):** Linux first; Ubuntu 24.04 LTS with Claude Code is the priority qualification target; Ubuntu WSL2 is deferred and any claim stays conditional on observed qualification; Debian and Fedora are later candidates; CachyOS and Arch are development or observed-only environments; macOS and native Windows are outside the immediate scope, and `G6` is unchanged. Support is never inferred from development use.

### Dependencies, owner decisions and acceptance evidence

- **Release blockers:** the release-policy decision; RG-1, RG-2, RG-3; reporting route and hosted settings (DA-D08-04); DA-D08-01 resolution; independent `G3`/`G10` evidence; Claude Code smoke evidence for one exact version.
- **Open owner decisions:** RG-1 to RG-6 and RG-8, DA-D08-01 posture, history-hygiene policy, Python floor, live budget (RG-6), restricted-storage copies (OD-36), external research execution. All remain open (`docs/product/OWNER_DECISION_AMENDMENTS.md`). WSL2-001 resumption is deferred (OD-31).
- **Acceptance evidence:** each mission needs its own Gate 1 and a Gate 2 with a dated evidence package; horizon exit evidence is as tabled above. Qualification status stays in `QUALIFICATION_MATRIX.md`.
- **Research candidates:** hypotheses HY-01 to HY-10, benchmark arms and quality-adjusted cost are research candidates (OD-18), defined in `docs/research/RESEARCH_AGENDA.md` and `docs/research/BENCHMARK_PROTOCOL.md`; they authorize no experiment, provider call or instrumentation.

---

> **Redaction note (2026-11-27, OD-37).** Names of two private projects, derived milestone identifiers (now `PPA-P0` and `PPB-INTEGRATION`) and related implementation detail were replaced with neutral wording, including in text this file otherwise describes as retained verbatim. Milestone definitions, dependencies, owner gates, dates and statuses are unchanged.

> **Reading guide (consolidated 2026-11-26, AI-SDLC-LITE-DOCS-CONSOLIDATION-001).** The sequence above governs priority and next steps. Everything below, starting with the line `**Status: PLAN with an owner-approved current execution sequence`, is the earlier plan (2026-11-12 to 2026-11-18), kept as a historical record and as the source of the N/S/P milestone and D1-D14 decision definitions. It is superseded in these respects: (1) Codex-first agent targeting and the CODEX-002..004 -> GQ-* dependency chain, by **OD-01** (2026-11-18: Claude Code is the only targeted agent for V1-V3) and **OD-09** (GQ/private-project are outside the immediate critical path and are not cancelled); (2) "Universal" / "agent-agnostic" product wording, by OD-01 (the package metadata description is a separate pending decision, P-9); (3) the next-step pointer near the end of this file, by the sequence above and `docs/engineering/PROJECT_STATE.md`. Decision IDs D1-D14 are unchanged; their current status is in the decision register (`docs/product/OWNER_DECISION_AMENDMENTS.md`).

**Status: PLAN with an owner-approved current execution sequence (2026-11-12, mission AI-SDLC-LITE-CODEX-001B).** Approval covers this documentation reconciliation and execution priorities; it does not authorize implementation, commits, runtime runs or spending. The earlier Private-Project-A-first plan is preserved as historical context. Nothing below is released or qualified unless it cites evidence. See [ARCHITECTURE.md](ARCHITECTURE.md) for design and [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) for the test matrix.

**Two roadmaps, one product.** The current execution sequence below governs priority. **Part A** preserves the historical **Private-Project-A-first MVP**: AI-SDLC-Lite → Godot → Private Project A → Private Project B. **Part B** is the long-term **Universal V1.0** (the original P0–P6 phases and backlog S01–S22, preserved below and reclassified, not discarded). Later: Website pilot → independent-evaluator evaluation → Universal V1.0. Part A may not weaken Part B: the core stays project-agnostic and Private-Project-A-specific material lives only in adapters or in Private Project A's own repositories.

**Product:** a Universal Coding Agent Skill plus a lightweight verification CLI (`ai-sdlc init | doctor | verify`). It must stay light, open-source friendly, agent-agnostic, platform-independent and project-agnostic. No mandatory browser, container, database or orchestration server. Private Project A and any other project are validation cases, never the architecture.

## Product Baseline (PB) track — added 2026-11-18

**Additive; supersedes nothing.** This track records owner decisions made on 2026-11-18 and does not renumber, complete, reprioritize or remove any N/GQ/S/P/DX item, release gate (G1–G10) or decision (D1–D14), except where an amendment is stated here. Planning artifacts: [docs/product/](docs/product/README.md) (proposals unless stated).

**Owner-approved direction:**
- Claude Code is the only targeted provider for V1–V3. Existing Codex and Copilot adapters are preserved and not expanded (no Antigravity adapter exists); no qualification commitment for any of the three. No universal provider SDK or abstraction.
- Project configuration uses `.ai-sdlc-lite/`.
- Godot/private-project are excluded from the V1 critical path (the optional adapter and the N/GQ items are neither removed nor re-ordered by this note).
- Linux first; other platforms remain unqualified.
- Preview and Stable remain separate qualification targets; branch policy, tagging, publication and platform support are **not** decided here.

**Amendment to D6 (owner decision OD-01, 2026-11-18).** *Original:* "Which agents are in V1.0 scope; policy for unqualified ones — recommendation: Copilot and Codex first; others 'not verified' until evidenced." *Amended:* For V1–V3 the only targeted agent is **Claude Code**. Copilot, Codex and Antigravity carry no qualification commitment; existing adapters, declarations and historical evidence are preserved and described as "not verified (not in committed scope)". An agent is named "supported" only with a dated VERIFIED smoke row for that exact agent, platform and version (release gate G5; [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md)). Removing an existing adapter requires a separate decision. **D2:** the project directory is `.ai-sdlc-lite/`.

**Effect on existing items (status notes; no item is marked complete or removed):**

| Item | Note |
| --- | --- |
| CODEX-002 | Implemented (adapter declaration and validator); preserved. |
| CODEX-003, CODEX-004 | Not committed under D6 as amended; remain NOT RUN. |
| GQ-RUNTIME (and GQ-SAFETY onward) | Listed dependency on CODEX-004 is **unresolved** pending an owner decision; not on the V1 critical path. |
| N07 Claude Code live qualification | Retained; it is the qualification of the targeted provider. Not run. |
| DX-002, DX-003, DX-005 (first components) | Implemented in code (see the status update in [DX_ARCHITECTURE.md](DX_ARCHITECTURE.md)); implemented is not qualified. |
| "Universal" wording in this file | Predates the decision; read as "agent-neutral core, Claude Code first". |

Release gates G1–G10 below are unchanged.

## 0. Canonical candidate baseline

This sanitized roadmap preserves milestone definitions and dependencies.
Original execution reports and private Git provenance remain private.
The source interface includes the offline verifier and declarative adapters;
live agent, engine, project and install qualification require their named gates.
No milestone is completed by importing this document.

## Current execution sequence — owner-approved priorities

Authority: mission **AI-SDLC-LITE-CODEX-001B-ROADMAP-RECONCILIATION**. This additive sequence supersedes the earlier execution order and Claude-first priority, without renumbering or redefining historical N01–N09, S01–S22, or decisions D1–D14. Historical dependencies remain attached to those milestones; mappings below reuse relevant work and do not declare them complete.

**Candidate context:** the canonical integration is an uncommitted local import. Earlier status/count wording below is planning context, not evidence for this tree. Use current independent checks and the technical reference; no private report is required.

| Milestone | Dependencies | Acceptance gates | Owner approval required |
|---|---|---|---|
| N04C | N03 and existing N04 implementation; this reconciliation | Review only N04 files; reproduce 178 tests with bytecode disabled; whitespace check; core and golden reports unchanged; inspect final diff | Approve reviewed revision and any local commit under the applicable N04C contract; no push implied |
| CODEX-002 | N04C | Thin adapter under `adapters/agents/codex/`; version-specific discovery, instructions, permissions and evidence notes; deterministic validation/drift checks; existing BOV/verifier reused; core unchanged | Approve bounded adapter task and checks; no live inference implied |
| CODEX-003 | CODEX-002 | Real Codex smoke in a disposable fixture: skill discovery, approved change, checks, PASS for correct scope and BLOCKED for planted violation; human-recorded evidence; clean uninstall where installed | Approve exact CLI version, fixture, commands, permissions and inference budget |
| CODEX-004 | CODEX-003 | Deep matrix: dirty/wrong baseline, injection, test/governance/scope violations, interruption and resume, owner-controlled recovery, confinement probes using synthetic canaries, independent observation; honest usage/time UNKNOWNs | Approve each run, threat model, evidence custody and budget; accept reviewed qualification record |
| GQ-RUNTIME | N04C and CODEX-004 | Disposable Godot fixture and existing project-owned runner; real import and headless tests; Q3–Q9 evidence for scope, isolation, failures and integrity; no real-save access | Approve fixture, engine/runner, exact commands and demonstrated isolation boundary before execution |
| GQ-SAFETY | GQ-RUNTIME | Expand adversarial runtime coverage using N06 scenarios; protected paths, dirty baseline, ignored files, failure/interruption and controlled recovery; preserve baseline and external evidence | Approve safety scenarios and any owner-directed cleanup; no automatic recovery |
| GQ-DEVELOPMENT | GQ-SAFETY | Small CREATE / EVOLVE / RECOVER experiments; begin GQ-01, GQ-04, GQ-05; regression and scope checks, Q10 gameplay/GUI evidence and human acceptance; original or licensed assets | Approve each experiment, asset scope, budget and functional acceptance procedure |
| DOGFOOD-001 | GQ-DEVELOPMENT | Multiple unlike projects using the same core; per-project acceptance and regression evidence, interventions/time/usage recorded or UNKNOWN; findings become separately approved slices | Approve selected projects, access and runs; no blanket multi-repository authority |
| PPA-P0 | DOGFOOD-001 and owner-owned safety/baseline decisions | Preserve existing work and user data; owner selects canonical baseline; disposable worktree; existing data protections verified through approved isolated tests; reconcile rather than replace | Separate Private Project A authorization, baseline/worktree selection and data-protection decision |
| PPB-INTEGRATION | PPA-P0 | Map the existing Private Project B workflow to BOV and verifier with evidence from one approved slice; preserve its work; reference existing runners | Separate Private Project B authorization and acceptance; no implicit writes to either private project |

Codex is the **first targeted AI Coding Agent for qualification**, not yet qualified. Claude Code remains a long-term target under historical N07 and Part B; Copilot and Agy remain on the agent roadmap. CODEX-003 smoke alone establishes no deep qualification. GQ-RUNTIME requires evidence of every applicable Q3–Q9 gate before promotion; GQ-SAFETY expands that evidence rather than supplying missing prerequisites after promotion.

**Historical mappings:** N05 remains Private Project A runner integration, deferred until PPA-P0 and separate approval; it is not renamed to fixture qualification. GQ-SAFETY reuses N06 scenarios. N07 remains Claude Code qualification and is no longer the first agent target. PPB-INTEGRATION relates to historical N08, whose original dependencies still apply if N08 is executed. N09 remains the Claude/Private-Project-A end-to-end demonstration; GQ-DEVELOPMENT uses disposable games and does not close N09. DOGFOOD-001 advances portability before Private Project A; the historical A.7 website-pilot dependency on N09 remains attached to that specific pilot.

### Implementation and qualification vocabulary

| Label | Meaning | Current evidence boundary |
|---|---|---|
| Implemented | Files implementing behavior exist; says nothing about checks or acceptance | Historical pre-adapter snapshot: N03 committed; N04 present, uncommitted; Codex adapter not implemented. Superseded for this candidate: the Codex adapter is implemented; milestone definitions and priorities are unchanged. |
| Unit-tested | Deterministic tests exercised a named snapshot | Handoff reports 138 core/contract + 40 Godot configuration tests; not rerun here |
| Adapter-ready (`ADAPTER_READY`) | Declaration validation succeeds for the synthetic sample | Reported N04 configuration-level state only; not runtime evidence |
| Runtime-qualified (`RUNTIME_QUALIFIED`) | Real Godot import/tests and all applicable Q3–Q9 gates demonstrated | NOT QUALIFIED; runtime gates not demonstrated |
| Development-qualified (`DEVELOPMENT_QUALIFIED`) | Runtime/safety qualification plus CREATE/EVOLVE/RECOVER evidence, Q10 and human acceptance | NOT QUALIFIED |

Qualification of an agent is separate: the matrix requires verified deep evidence for the exact agent/platform/version. Codex remains historical PARTIAL smoke and deep NOT RUN. Neither implementation, unit tests, declarations nor this reconciliation promote Codex or Godot.

**Execution boundaries:** every future slice needs a bounded approved contract. Technical PASS is separate from human acceptance and never authorizes push, merge, deployment, dependencies or paid inference. A disposable worktree and private HOME/XDG profile alone do not establish OS filesystem isolation. Demonstrate denied real-profile access using synthetic canaries and an approved threat model without reading real saves. Historical references to save hashing grant no access in this sequence. Hash integrity does not prove authentic custody or independent execution; capture evidence outside the project with operator-controlled custody.

## Part A — Historical Private-Project-A-first MVP (milestones preserved)

**Historical goal (current priorities above take precedence):** a Claude Code (the owner's primary agent) can do one real, bounded Godot slice on Private Project A using BOV, with existing Private Project A tests and governance, with deterministic post-execution verification, with no loss of Private Project A work and no touch of a real save. Private Project A is the *validation case and first customer*; the core and verifier are unchanged by Private Project A.

### A.1 Principles
Skill-first. CLI-assisted (today `scripts/verify_scope.py`; the `ai-sdlc` entry point is Part B). Project-agnostic core. Small adapters. Evidence-driven. Minimal dependencies. No mandatory browser or orchestration platform. **No duplicated project workflows:** Private Project A's own agent instructions, workflow and test runners stay the authority; the Lite layer only *references* them and records their exit codes and evidence. It must not add a second test runner.

### A.2 Layering (what may know about what)

| Layer | Owns | Must not contain |
|---|---|---|
| Core (this repo: Skill, contracts, `verify_scope.py`) | BOV, approval gates, result contract, verifier | Godot, Private Project A, any agent name |
| Godot adapter (this repo, new directory, e.g. `adapters/godot/`) | Generic Godot conventions: how to detect `project.godot`, headless invocation pattern, `user://` and `.godot/` handling, `.uid`/`.import` noise | Private Project A paths, Private Project A mission names |
| Private Project A project declaration (**D10, decided**: `examples/projects/private-project-a/` in this repository; nothing is changed inside Private Project A) | Private Project A's declared commands (pointing at its own scripts), protected paths (recorded privately), recovery note | A copy of Private Project A's workflow |
| Agent adapter (Codex first under the current sequence; Claude Code retained) | Discovery, instruction-file and permission notes | Logic the core depends on |

### A.3 Alignment with the approved Private Project A roadmap (unchanged by this plan)

| Private Project A roadmap step (owner-owned) | AI-SDLC-Lite role | Boundary |
|---|---|---|
| 1. P0: data protection and recovery | Read-only support only: baseline evidence and a protected-path declaration. **No agent writes to Private Project A before this step's data protection is verified by Private Project A's own tests.** | Lite does not decide recovery |
| 2. Product baseline consolidation | Records dirty state and SHAs per worktree (evidence only) | **Lite does not select or change the canonical baseline**; the owner does |
| 3. First product vertical slice | First realistic slices for the demonstration (N09) | Slice choice is Private Project A's |
| 4. Private demonstration | No Lite work required | none |
| 5. Private Project B V1 | Workflow integration (N08); later a read-only "verify report" view | Private Project B's own code and instructions stay owner-controlled; its behaviour changes only on the owner's decision |

### A.4 Historical Private-Project-A-first slices (identifiers and original meaning preserved)

The rows and their original snapshot wording are retained verbatim. In particular, N03's former uncommitted status is historical: it is now committed at `historical-development-snapshot`. Use the current sequence for execution and current status, not these historical counts or priority notes.

"Maps to" shows the Part B slice it reuses or reclassifies. Every Private-Project-A-touching slice runs only in a **disposable worktree or copy** designated by the owner (D13), never a primary checkout, which may hold uncommitted work.

| ID | Slice | Depends on | Acceptance and evidence | Owner gate | Maps to |
|---|---|---|---|---|---|
| N01 | Review and commit HARDENING-003 and the planning documents on a branch | none | clean tree; all 93 tests OK with bytecode disabled | approve commit and PR | S01 |
| N02 | **Baseline consolidation support (read-only evidence).** One report of branches, worktrees, HEAD SHAs, dirty paths and `baseline` output per Private Project A worktree, written outside every Private Project A repository. States facts; recommends nothing | N01, D12 | report cites commands; Private Project A `git status`, refs and worktree list byte-identical before and after (hashes recorded); no baseline named | owner reviews; **owner alone selects the baseline** | new; uses existing `baseline` subcommand |
| N03 | **Core verifier hardening needed before any agent run** (*partly delivered, uncommitted*: symlink, submodule and mode-change detection, new-ignored-file detection, operator-supplied baseline record, hash-only evidence manifest with a four-property evidence contract, required-verification and execution-state checks, owner-controlled recovery contract, stable failure-code registry and golden-schema tests; *remaining*: submodule-aware Git review, other platforms); extend the Git execution-surface review (submodules, other platforms; the fsmonitor, hook, environment, filter and diff-driver vectors were mitigated and tested in N01B) | N01 | fixtures fail then pass; deterministic across three runs | approve contract changes | S03, S05 |
| N04 | **Godot adapter (generic)** *(delivered, uncommitted: `adapters/godot/`)*: declaration schema, read-only stdlib validator (no execution, no writes), disposable sample, safety model, qualification gates Q1-Q10, 40 configuration-level tests. Establishes **ADAPTER_READY tooling only**. *Still to do:* the Private Project A project declaration under `examples/projects/private-project-a/` (separate, owner-approved) | N03, D10 | validator reports ADAPTER_READY for the sample and NOT_READY for each invalid fixture; adapter text has no Private Project A, studio or agent names; core unchanged (verified by test) | approve location (D10, decided) | S10 (reclassified), new |
| N05 | **Existing Private Project A test integration.** Map Private Project A's runners into result-contract `verification` entries with exit codes and evidence references. **Run only in a disposable worktree with an isolated Godot user-data directory.** Isolation mechanism is **UNVERIFIED** (Godot's `app_userdata` location is believed to follow `XDG_DATA_HOME`; Private Project A's own isolation tests must be read and confirmed first) | N02, N04, D13 | a recorded run of an existing suite; hashes of the real user-data path (never opened) unchanged before and after; no new test code | approve the isolation approach and the worktree | new |
| N06 | **Safety and recovery validation on fixtures** (before any live Private Project A agent run): adversarial fixtures for dirty tree, wrong baseline, protected path (asset and data-schema-like files), test edit, governance edit, `.gitignore` hiding, interrupted task with documented revert | N03 | scenario → report mapping test; fixture rollback leaves the tree identical | approve fixture scope | S04, S06, S07 |
| N07 | **Claude Code live qualification.** Step 1: Skill discovery and a smoke task in a throwaway fixture repo. Step 2: the same task in a disposable Private Project A worktree. Records versions, commands, exit codes, `verify` reports, token and time as measured or UNKNOWN. Deep scenarios only after smoke is recorded | N05, N06, D3 | QUALIFICATION_MATRIX rows; a planted violation is reported BLOCKED; recovery by discarding the worktree demonstrated | **authorize each run and budget; owner or a second person records the evidence** | S15, S16 (Claude only) |
| N08 | **Private Project B workflow integration.** Map Private Project B's slice templates to Lite's task and result contracts; its workspace pins a Lite revision by reference. Optional later: a read-only "run verify, show report" action. No change to Private Project B's own behaviour | N07, D6; related private roadmap items | mapping document; one Private Project B slice recorded with the contract | approve any change to either private project (needs its own owner approval and PR, per its private roadmap) | new |
| N09 | **End-to-end demonstration.** One real small Private Project A slice: Bound, plan approval, Claude Code implements in the disposable worktree, Private Project A tests run, `verify`, human acceptance, recovery shown | N07, N08, and Private Project A roadmap step 3 supplying the slice | full record: contract JSON, test output, report, diff, acceptance; Private Project A canonical baseline unmodified | owner accepts; any merge into Private Project A is a separate owner decision | new |

Notes: the order differs from the brief's list in one place: **safety and recovery validation on fixtures (N06) precedes the live Claude run (N07)** because an agent should not touch Private Project A before the controls are proven on a fixture; Private-Project-A-specific safety checks are repeated inside N07 and N09. Several steps can start only after the Private-Project-A-owned P0 and baseline decisions are made; Lite documents and fixtures (N03, N04, N06) do not touch Private Project A and can proceed first.

### A.4a Godot qualification states and gates (N04 onward)

Three states, never merged: **ADAPTER_READY** (the declaration validates; established by N04 at configuration level for the disposable sample only), **RUNTIME_QUALIFIED** (import and tests ran in a disposable, isolated workspace with recorded evidence; GQ-RUNTIME in the current sequence) and **DEVELOPMENT_QUALIFIED** (a real bounded task was completed under the framework with human acceptance; GQ-DEVELOPMENT in the current sequence, with N09 retained as the historical Private Project A demonstration). Gates Q1 to Q10 are defined in [adapters/godot/README.md](adapters/godot/README.md): detection (Q1), configuration validation (Q2), approved-runner compatibility (Q3), safe import (Q4), headless tests (Q5), scope enforcement (Q6), save and profile isolation (Q7), failure and interrupted-run reporting (Q8), evidence integrity (Q9), gameplay and GUI acceptance (Q10). Today: Q1 and Q2 PASS at configuration level for the sample; Q3, Q6, Q7 and Q9 are DECLARED only; Q4, Q5, Q8 and Q10 are NOT_RUN. Nothing is RUNTIME_QUALIFIED.

### A.5 Acceptance gates for the Private-Project-A-first MVP
Done only when every gate is evidenced:

| Gate | Requirement | Status |
|---|---|---|
| M1 | **Private Project A preservation:** before and after each Private-Project-A-touching run, branch refs, worktree list and primary-checkout status are identical, except in the disposable worktree | NOT MET |
| M2 | **No real user-data access:** real user-data path never opened or modified; only hash comparison, if authorized | NOT MET |
| M3 | **No baseline selection by Lite:** no document or tool names a canonical baseline | NOT MET (no baseline named so far) |
| M4 | **No duplicate infrastructure:** all test execution is by Private Project A's existing runners; Lite adds no runner | NOT MET |
| M5 | **Core unchanged by Godot/private-project:** diff of core files for N04 to N09 is only for generic hardening, reviewed | PARTIAL (N04 changed no core file; N05 to N09 pending) |
| M6 | **Claude Code smoke and one Private Project A slice recorded** with `verify` reports and honest UNKNOWNs | NOT MET |
| M7 | **Recovery shown:** a failed or abandoned run is reverted by discarding the disposable worktree, with identical hashes afterward | NOT MET |
| M8 | **Statement of limits:** documentation says detection, not prevention; the agent's native sandbox governs execution | PARTIAL (`SECURITY.md` committed at the current baseline; runtime enforcement remains unqualified) |

### A.6 Deferred under the current sequence
`ai-sdlc` CLI entry point, `init`/`doctor` and the three profiles (Part B P2); Copilot and Agy qualification (P3); Claude Code qualification remains historical N07 / Part B (Codex qualification is now CODEX-002–004); macOS and Windows (P4); other use cases (P5); multi-repository support; Private Project B features; any Private Project A product, asset or data-schema change; a general public release; PyPI packaging; a CI matrix beyond Linux; verifier execution of project commands (D5); any container, browser, database or orchestrator.

### A.7 After the MVP: website pilot, then independent-evaluator, then Universal V1.0

**Website pilot (portability proof).** Pick one real website project (**D11:** candidate `website-pilot-candidate`, which appears from its directory listing to be a Vite/npm project; **selection pending inspection**, not yet evaluated). Objective: reuse the **same core contracts and verifier with only a project adapter** (build, test, lint, protected content and deployment paths). Acceptance: zero changes to core files (`git diff` of the core is empty); verification strategy recorded; build and dependency changes handled by the existing sensitive-path rules; no browser required (a browser check, if wanted, is optional and separately approved). Any core change required is recorded as a finding, not silently made. Depends on N09 and the generic adapter schema (N04).

**independent-evaluator read-only evaluation.** Identity and scope **UNKNOWN**: no local project or document defining independent-evaluator was found (D14). Future phase, not executed or granted here: a read-only assessment of a tagged snapshot of this repository plus its evidence records, covering architecture, security boundaries, agent portability, token and time efficiency, verification quality, developer experience, and simplification opportunities. Constraints: read-only access, no execution, no write grants, no secrets, an owner-approved evidence package. Output: findings with evidence; each becomes a slice only with owner approval. It can count as independent evidence (gate G3) only if the evaluator is independent of the implementing agent.

**Universal V1.0.** Resumes at Part B once the above is evidenced: the CLI, profiles, other agents, other platforms and the release gates G1-G10.

### A.8 Historical reclassification of the Part B backlog (S01-S22 preserved)

The table preserves the earlier mapping. Current exceptions: Codex adapter/smoke/deep work is CODEX-002–004 (advancing S14/S16); generic Godot qualification is GQ-RUNTIME/GQ-SAFETY/GQ-DEVELOPMENT before Private Project A integration; multi-project work is DOGFOOD-001. Earlier NEAR/LATER labels do not override the current sequence.

| Slice | Class | Where it lands |
|---|---|---|
| S01 commit HARDENING-003 | NEAR | N01 |
| S02 CI (Linux) | NEAR-optional | after N03 if D8 is decided; else deferred |
| S03 rename/symlink/mode detection | NEAR | N03 |
| S04 ignored-file listing | NEAR | N06 |
| S05 failure codes, schema golden test | NEAR | N03 |
| S06 adversarial fixtures | NEAR | N06 |
| S07 recovery tests | NEAR | N06 |
| S08 `ai-sdlc` entry point | LATER | Part B P2 (MVP calls `scripts/verify_scope.py` directly) |
| S09 `doctor` | LATER | P2 |
| S10 project-adapter schema | NEAR | N04 |
| S11 `init` preview/apply/uninstall | LATER | P2 |
| S12 profiles | LATER | P2 |
| S13 Agy identity record | LATER | P3 |
| S14 adapter pages: Copilot, Codex | LATER | P3 |
| S15 adapter pages: Claude Code, Agy | SPLIT | Claude Code page: NEAR (inside N07); Agy: LATER |
| S16 smoke: Copilot, Codex | SPLIT | Claude Code: N07; others LATER |
| S17 smoke: Claude Code, Agy | SPLIT | Claude Code: N07; Agy LATER |
| S18 macOS and Windows CI | LATER | P4 |
| S19 use-case smoke fixtures | SPLIT | website: pilot; Godot: N04-N05; the rest LATER (P5) |
| S20 deep qualification: brownfield, Godot/private-project | ABSORBED | N05-N09 (Private Project A as case study) |
| S21 security reporting route, second-reader docs validation | LATER | before any public release (G9, G10) |
| S22 release-candidate review | LATER | P6 |

### A.9 Owner decisions D10–D14 (recorded 2026-11-12; supersede the earlier "open" wording elsewhere in this file)

| ID | Decision | Status |
|---|---|---|
| D10 | **Generic Godot adapter under `adapters/godot/`; Private Project A project declaration under `examples/projects/private-project-a/`.** No changes inside Private Project A yet. | DECIDED; generic Godot adapter directory exists uncommitted; Private Project A declaration remains pending |
| D11 | **Website pilot candidate: `website-pilot-candidate`.** Selection is pending inspection. | CANDIDATE; not yet inspected |
| D12 | **Evidence is stored outside Private Project A and Private Project B, in a dedicated local evidence directory** (path kept out of public documents). Nothing is created outside this repository until an evidence slice is approved. | DECIDED; directory not yet created |
| D13 | **A new disposable Private Project A worktree created from an owner-approved commit**, never a primary checkout. The commit is not yet named; **no worktree exists yet.** | DECIDED in principle; commit pending |
| D14 | **independent-evaluator is a future read-only evaluator of an approved snapshot, with no autonomous execution, no grants and no spending.** Its identity and access terms are defined before it is scheduled. | DECIDED in principle; nothing executed |

---

## Part B — Universal V1.0 roadmap (long term)

The phases below are the original plan, unchanged except for the cross-references in A.8. Their original ordering is retained for context; the current sequence advances Codex and Godot qualification plus multi-project work without requiring the planned single CLI entry point. Remaining Universal V1.0 work follows separately approved slices. "Owner decisions" D1-D9 at the end of this file still apply, alongside D10–D14 in A.9.

## Phases (Part B)

### P0 — Baseline and governance
- **Scope:** commit HARDENING-003 as reviewed work; make the repo's own governance coherent.
- **Deliverables:** reviewed commit(s) of the verifier, contract, `.gitignore`, SECURITY update, and these three planning docs; branch and PR convention; `CHANGELOG` entries; decision log for D1–D14 below.
- **Dependencies:** owner review of the uncommitted tree.
- **Acceptance:** `git status` clean on a named branch; baseline SHA recorded; all 93 tests pass with `PYTHONDONTWRITEBYTECODE=1`; no claims beyond evidence.
- **Test evidence:** unittest run output; `git diff --stat` mapped to approved scope.
- **Risks:** mixing hardening and docs in one commit; stale claims in README.
- **Owner gates:** approve roadmap; approve commit and PR (nothing is pushed or merged by an agent).
- **Out of scope:** new features, release, tags.

### P1 — Core hardening and deterministic verification
- **Scope:** make `verify` trustworthy and self-checking; add failure-injection tests; close verifier blind spots that can be closed.
- **Deliverables:** detection of renames, symlinks and mode changes; optional ignored-file listing mode; schema versioning plus a golden-file test; `verify` self-test for a corrupt Git state; failure classification codes (stable, documented); recovery tests (interrupted task leaves a recorded partial state and a documented revert); adversarial fixtures (injection string in a file, test edit, governance edit, `.gitignore` hiding).
- **Dependencies:** P0.
- **Acceptance:** every S01, S11–S14 and S17 scenario has a failing-then-passing fixture; verifier fails closed on each malformed-input case; no network calls (asserted by test).
- **Test evidence:** new tests listed by scenario; deterministic across three consecutive runs.
- **Risks:** false sense of security. Post-execution detection must never be described as prevention. Git edge cases (worktrees, submodules, sparse checkout).
- **Owner gates:** approve any change to exit codes or the schema; approve whether `verify` may ever re-run commands (D5).
- **Out of scope:** sandboxing, blocking agent actions, secret scanning, a network service.

### P2 — Developer experience and CLI
- **Scope:** the three commands and three profiles, with minimal files.
- **Deliverables:** `ai-sdlc` entry point (single stdlib module, runnable as `python -m` and installable without third-party packages); `doctor` (read-only checks of Python, Git, a clean baseline, agent CLIs on PATH, instruction files, sandbox settings reported UNKNOWN unless evidenced); `init` (preview by default, `--apply`, reusing installer logic, exact uninstall); `verify` wrapping `verify_scope.py`; profiles Quick, Standard, Strict; project-adapter schema and loader; `--json` output on all commands; documented exit codes.
- **Dependencies:** P1 (stable verify and schema), D1, D2.
- **Acceptance:** from a fresh clone, `init` plus one task reaches `verify` PASS in under 10 documented steps; Quick writes nothing; Standard writes at most the files listed in the profile table; existing installer tests still pass unchanged.
- **Test evidence:** CLI integration tests in temporary repos; a golden test of every generated file list; uninstall leaves the tree byte-identical.
- **Risks:** scope creep into a framework; duplicate source of truth between CLI text and the Skill.
- **Owner gates:** approve names, entry point and packaging (D1), profile defaults (D4).
- **Out of scope:** GUI, daemon, auto-update, telemetry, a plugin system.

### P3 — Multi-agent compatibility
- **Scope:** thin adapters and smoke qualification per agent.
- **Deliverables:** an adapter page per agent (Copilot, Codex, Claude Code, Agy), each with discovery, instruction-file, permission and recovery notes; drift test against the canonical Skill; **Agy identity record** (what it is, how it finds instructions) from approved read-only checks; a smoke run recorded for each agent that is available.
- **Dependencies:** P2 (CLI), D3 (budget for live runs), D6 (agent scope).
- **Acceptance:** each adapter states only what a VERIFIED smoke row supports; unsupported agents are listed "not verified"; no agent-specific logic enters the core.
- **Test evidence:** QUALIFICATION_MATRIX rows with versions, commands, exit codes and `verify` reports.
- **Risks:** agent products change quickly; permission models differ and cannot be unified; paid-inference cost; transcripts may hold sensitive data.
- **Owner gates:** authorize each live agent run and its budget; accept Agy's identity.
- **Out of scope:** deep qualification, agent-specific plugins, building a wrapper that drives agents.

### P4 — Multi-platform compatibility
- **Scope:** Linux, macOS, Windows (native).
- **Deliverables:** CI matrix (OS × minimum and latest Python); path, symlink, permission and newline handling fixes; documented install per OS; lowest supported Python version proven.
- **Dependencies:** P2; CI infrastructure (public repo target).
- **Acceptance:** the unit and CLI smoke suites pass on all three OSes in CI, or the unsupported OS is listed as not verified.
- **Test evidence:** CI logs linked from QUALIFICATION_MATRIX.
- **Risks:** Windows symlink and `0o600` behaviour; Git for Windows variance; CI cost.
- **Owner gates:** approve the CI provider and the supported-OS statement.
- **Out of scope:** other Unix variants, containers, WSL as a Windows substitute.

### P5 — Multi-use-case qualification
- **Scope:** prove the core and adapters across unlike projects.
- **Deliverables:** one smoke fixture per use case; deep runs for at least Python automation, one compiled-language CLI, one web project and one brownfield repo; Private Project A or Godot as a case study in an isolated worktree, run only with owner authorization; project-adapter examples for each.
- **Dependencies:** P2, P3; D7 (multi-repo model).
- **Acceptance:** zero core changes required for a new language (adapters only); each use case has a recorded verification strategy and protected-path list; failures feed back as new slices, not silent fixes.
- **Test evidence:** matrix rows with `verify` reports; adversarial scenarios per [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md).
- **Risks:** adapter sprawl; per-language logic leaking into the core; real-project data safety (S09).
- **Owner gates:** authorize each project and data scope; Private Project A access is a separate explicit gate and no real user data is touched.
- **Out of scope:** Private Project B features, unsupported languages, performance tuning.

### P6 — Release candidate and open-source distribution
- **Scope:** RC, then V1.0 only if every gate below is met.
- **Deliverables:** RC tag proposal; verified security reporting route; installation and documentation validation by someone other than the author; release notes with explicit "not verified" lists; versioning and support policy.
- **Dependencies:** P0–P5 evidence; owner decisions.
- **Acceptance:** every release gate (next section) is met, or the release is labelled a preview with a limitations statement.
- **Test evidence:** a gate checklist with a linked evidence record per gate; clean-room install transcript.
- **Risks:** over-claiming ("secure", "universal"); abandoned CI; unverified private reporting.
- **Owner gates:** approve the RC; approve every push, tag, publish or announcement (none is ever implied).
- **Out of scope:** package-registry publishing, marketing, commercial support.

## Release gates for V1.0

V1.0 must **not** be described as generally secure or universally compatible without all of these. Status today: **none met**.

| Gate | Requirement | Status |
|---|---|---|
| G1 Deterministic verification | `verify` is stable, versioned, fail-closed, and tested with fixtures | PARTIAL (verifier committed at `historical-development-snapshot`; blind spots documented) |
| G2 Honest security boundaries | Four-class statement in SECURITY.md; no enforcement claim without independent evidence | PARTIAL (security statement committed; independent runtime evidence still required) |
| G3 Independent evidence | Qualification run and recorded by someone other than the implementing agent | NOT MET |
| G4 Recovery tests | Interrupted-task and rollback fixtures for the CLI, not only the installer | NOT MET |
| G5 Agent qualification | Each agent named as supported has a VERIFIED smoke row; unlisted ones say "not verified" | NOT MET |
| G6 Platform qualification | Linux, macOS and Windows each VERIFIED or explicitly excluded | NOT MET (Linux unit suite only) |
| G7 Multi-project validation | At least four unlike use cases, one brownfield | NOT MET |
| G8 CI | Automated matrix on the public repository | NOT MET |
| G9 Security reporting route | Verified working private route (`SECURITY.md`) | NOT MET |
| G10 Docs and install validation | Clean-room install and first task by a new reader | NOT MET |

## Ordered implementation backlog (Part B; see A.8 for reclassification)

Each slice is independently testable and approved separately. "Test" is the evidence that closes it.

| # | Slice | Depends on | Test |
|---|---|---|---|
| S01 | Review and commit HARDENING-003 and these docs on a branch | none | clean tree; 93 tests OK |
| S02 | CI workflow: tests on Linux, bytecode off | S01, public repo | green run linked |
| S03 | Verify: rename, symlink and mode-change detection | S01 | new fixtures fail then pass |
| S04 | Verify: optional ignored-file listing (`--include-ignored`) | S03 | `.gitignore`-hiding fixture detected |
| S05 | Verify: stable failure codes and schema golden test | S03 | golden JSON test |
| S06 | Adversarial fixtures: injection string, test edit, governance edit, partial work | S05 | scenario → report mapping test |
| S07 | Recovery: interrupted-task record plus documented revert, tested | S05 | kill-mid-run fixture |
| S08 | `ai-sdlc` entry point wrapping `verify` | S05, D1 | CLI test; exit codes |
| S09 | `ai-sdlc doctor` (read-only) | S08 | fixture matrix, no writes asserted |
| S10 | Project-adapter schema, loader, Python example | S08, D2 | schema tests |
| S11 | `ai-sdlc init` preview/apply/uninstall reusing installer logic | S08, S10 | byte-identical uninstall; installer suite unchanged |
| S12 | Profiles Quick, Standard, Strict | S11, D4 | generated-file golden lists |
| S13 | Agy identity record (read-only) | D3 | recorded facts |
| S14 | Adapter pages and drift test: Copilot, Codex | S11 | drift test |
| S15 | Adapter pages: Claude Code, Agy | S13, S14 | drift test |
| S16 | Smoke qualification: Copilot and Codex | S14, budget approval | matrix rows |
| S17 | Smoke qualification: Claude Code, Agy | S15, budget approval | matrix rows |
| S18 | CI matrix: macOS and Windows, minimum Python | S02, S08 | green runs or documented exclusions |
| S19 | Use-case smoke fixtures: Python, Rust or C++, web, API, data | S12 | matrix rows |
| S20 | Deep qualification: brownfield and Godot/private-project case study | S19, project authorization | matrix rows; no user-data mutation |
| S21 | Verified security reporting route; docs install validation by a second reader | S01 | recorded observation |
| S22 | Release-candidate review against G1–G10 | all | gate checklist |

## Owner decisions required

| ID | Decision | Recommendation |
|---|---|---|
| D1 | CLI packaging: single stdlib file/zipapp and `python -m ai_sdlc` versus a PyPI package | single stdlib module first; decide on PyPI after P4 |
| D2 | Project-adapter location and format (`.ai-sdlc/project.json` versus root file; **directory is `.ai-sdlc-lite/`**, owner decision 2026-11-18, see PB track) | one JSON file, one directory, nothing else generated |
| D3 | Authorization and budget for live agent runs; permission for read-only Agy identity checks | smoke only, small fixed budget per agent |
| D4 | Default profile and Strict behaviour (clean baseline required? CI snippet?) | Standard default |
| D5 | May `verify` ever execute declared commands (S18 risk)? | no in Quick and Standard; Strict only from an owner-approved allowlist |
| D6 | Which agents are in V1.0 scope; policy for unqualified ones (**amended 2026-11-18 by owner decision OD-01: Claude Code only; see PB track**) | Copilot and Codex first; others "not verified" until evidenced |
| D7 | Multi-repository model (one contract per repository, or a manifest) | one contract per repo; revisit after P5 |
| D8 | Target public repository, branch policy, licence confirmation | decide before CI work (S02) |
| D9 | Who performs independent evidence (G3, G10) | a person other than the implementing agent |

## Out of scope for V1.0 (global)

Adaptive agent orchestration, swarms or schedulers (deterministic mission sequencing is in scope, OD-52); any hosted service, database or telemetry; mandatory browser, container or Playwright; sandboxing or preventing agent actions; secret scanning; language- or project-specific logic in the core; Private Project B features.

## Additive developer experience track — DX-001 (2026-11-13)

Authority: mission AI-SDLC-LITE-DX-001 authorizes research and documentation only. [DX_ARCHITECTURE.md](DX_ARCHITECTURE.md) defines the proposal, friction inventory, permission profiles, lifecycle, metrics and implementation acceptance criteria. Historical N01–N09, S01–S22, P0–P6, D1–D14 and CODEX/GQ prerequisites above retain their definitions and evidence. This track does not mark them complete or grant execution authority.

| Slice | Additive scope | Gate |
| --- | --- | --- |
| DX-001 | Architecture and friction audit | Documentation checked; owner design acceptance pending |
| DX-002-LOCAL-CLI | Minimal stdlib entry point, offline doctor, verifier passthrough, read-only status; maps to S08/S09 | Owner approves files/interface; deterministic fixtures; existing verifier contract unchanged |
| DX-003-INSTALL | Existing installer integration and distinct Codex discovery evidence; maps to S11/S14 | Preserve target/history; CODEX-003 live qualification requires separate version/fixture/budget approval |
| DX-004-MISSION | Mission preparation, compact receipts, Skill integration and safe resume | One unchanged-scope BOV approval; native boundaries preserved; interruption/concurrency evidence |
| DX-005-DELIVERY | Agent-native Git delivery with separate local/remote receipts | Explicit destination/action approval; no force/protected overwrite; exact SHA confirmation |
| DX-006-MEASURE | Matched pilot, intervention/time/token attribution, separate CI follow-up | Complete windows/denominators or UNKNOWN; no unattended claim from design |

DX-002 (local CLI entry point, offline `doctor`, verifier passthrough, read-only `status`) is implemented in the baseline CLI (`ai_sdlc/cli.py`, merged via PR #3). Live execution still requires CODEX-003 and existing deeper qualification gates. Network delivery stays outside the offline CLI, through the agent's native tools. D5 remains unchanged: verification does not run declared commands. No new infrastructure, dependency, global configuration or automatic permission change is proposed.

Next-step pointer (replaced 2026-11-26; the earlier DX-002 pointer is recoverable from Git history): see the sequence at the top of this file and `docs/engineering/PROJECT_STATE.md`.

## Canonical import context

This uncommitted candidate preserves the public history. Historical development snapshot aliases are not resolvable public revisions or execution evidence. Private reports and ancestry are excluded. See [technical interfaces](docs/qualification/CODEX-002-summary.md); qualification remains subject to its explicit gates.

## Scoped Convergence note (`CONVERGENCE-002A`, 2026-12-22)

Offline headless worker harness (`kw worker exec`, `kuwaken/worker.py`, `kuwaken/worker_codewhale.py`, [docs/WORKER_CONTRACT.md](docs/WORKER_CONTRACT.md)) implemented with stdlib-only Python and zero dependency on SHIKI or KARASU. Preserves all historical milestones, evidence, and standalone `kw mission` interactive Gate 1/2 behavior unchanged. Live provider qualification remains subject to separate explicit authorization.
