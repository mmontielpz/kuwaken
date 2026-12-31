# KUWAKEN roadmap

KUWAKEN is an experimental open-source, provider-agnostic Agentic Engineering Framework for governed and verifiable development with native AI coding agents. Its primary capability is deterministic engineering orchestration, and it runs independently of optional downstream layers such as the deferred KARASU. The [project roadmap](../ROADMAP.md) holds the canonical horizons, decisions, and sequence.

**Status:** `2.0.0a2` (security maintenance of `2.0.0a1`), experimental alpha (`S1`–`S4` reduced Experimental Mini MVP completed under `SUPERVISED / POLICY_ONLY` on Linux `x86_64`; ST-03 minimum live observation across 4 Linux CLIs and scoped human clean-room `G3`/`G10` on `e0ef88c1`; deep qualification `Q2` and automated GitHub mission delivery `NOT TESTED`; frozen `2.0.0.dev1` internal baseline preserved at `9318309`). `2.0.0a1` was published as a GitHub pre-release, not on PyPI, and has [known vulnerabilities](../SECURITY.md#published-advisories). Unless `v2.0.0a2` is listed on the [releases page](https://github.com/mmontielpz/kuwaken/releases), there is no fixed release.

## Now: validate before building more (2026-12-29)

The proposed next pre-release, `2.0.0a3`, is a **reduced core**: mission, checks and verifier. It starts no agent and opens no network connection. It is not released, and its release is conditional.

| Step | State |
|---|---|
| 1. Simplify to the core | built, not published |
| 2. Product validation | offline detection run; [paired real tasks not yet run](BENCHMARKS.md) |
| 3. Consolidation (code, documents, website) | waits for a go decision |
| 4. Release qualification: hosted CI, independent acceptance, install checks | not started |
| 5. Pre-release `2.0.0a3` | conditional |

If validation does not show value beyond ordinary Git and test tools, development stops at a small personal tool.
The sections below are the earlier record and describe `2.0.0a1`.

## Product-first experimental Mini MVP sequence (2026-12-13)

KUWAKEN follows **Build → Use → Observe → Improve** before resuming general scientific research:

1. **Experimental Core (Completed under `SUPERVISED / POLICY_ONLY`):** `S1` (`M-LIFECYCLE-01A`, `95066609`), `S2` (`M-CORE-MIN-01`, `cad4b42f`), reproducible offline runtime promotion with rollback (`cad4b42f`), and `S3` disposable-project E2E qualification (`PASS` with native `codex-cli 0.174.0`, local Git delivery, safe-stop, and read-only recovery; GitHub PR/CI mission automation `NOT_TESTED_IN_S3`). See [S3-EXPERIMENTAL-E2E-SUMMARY.md](qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md).
2. **Assisted Self-Dogfooding (Started):** `S4` (`SELF-DOGFOOD-001`, PR #144, merged `773b8bcf`) completed the first bounded self-dogfooding change using accepted runtime `cad4b42f` against an isolated workspace with partial KUWAKEN orchestration (never self-authorizing, self-accepting, or self-promoting).
3. **OSS Presentation & Adoption Readiness (Integrated):** `OSS-READINESS-002` and the Brand V2 presentation merged in PR #145. Repository alignment follows; publishing the website is a separate decision.
4. **Minimum Developer Experience (`Next`, planned, not started):** a shorter `kw` command, verified offline `uv` install and rollback, native Claude Code, Antigravity and Codex launchers, and reliable baseline preparation. None of this is available yet.
5. **Post-Experimental Hardening (`DEFERRED`, preserved):** full `M-SAFETY-01/02`, automated `M-LIFECYCLE-02` continuation, live GitHub mission delivery qualification, second-provider operational parity, and public packaging (`M06`).
6. **Research & Scientific Qualification (`DEFERRED`, preserved):** `HARNESS-MATURITY-001`, `KUWAKEN-BENCHMARK-001`, `KB-PILOT-001`, `HY-11`–`HY-15`, and `Inspect AI`/`Harbor` proposals.

## Available today

- The Bound, Observe, Verify workflow with risk-based authorization tiers (`supervised` default, `delegated`, `standing`), policy-based acceptance guardrails, and the 8-point Minimum Sufficient Engineering standard.
- Core CI-scope verification (`S1`), crash-consistent grant/journal/replacement-ref guards (`S2`), and the deterministic offline CLI (`init`, `doctor [--repo]`, `baseline`, `result-template`, `verify`, `delivery --help`, local `delivery execute` and read-only `delivery recover`).
- Disposable-project E2E qualification (`S3 PASS` under `SUPERVISED / POLICY_ONLY` with native `codex-cli 0.174.0` on a local bare origin) and first assisted self-dogfooding delivery (`S4`, partial orchestration).
- An installable Skill, experimental experience and measurement records (`ai-sdlc-measurement/1`), and a deterministic Linux test suite run in CI; tests that need an unavailable provider CLI are skipped and reported as skipped.
- The [quickstart](QUICKSTART.md), disposable `PASS`/`BLOCKED` example, and [S3/S4 summary](qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md).

## Internal experimental adoption

Commit `9318309` (`2.0.0.dev1`) and its exact distribution were accepted for bounded internal experimental use; `2.0.0.dev3` (`b04e3d0`) evolved the governance methodology while preserving `dev1`/`dev2` verifier compatibility. Higher autonomy tiers (`delegated`, `standing`) remain unqualified until evidence is gathered through separately authorized real projects (including the proposed, unauthorized KARUSU validation program). Claude Code, Codex and Antigravity are the primary evaluation targets.

W01 remains on hold and PARTIAL. The [freeze checklist](../tasks/AI-SDLC-LITE-OPERATIONAL-READINESS-001/FREEZE_CHECKLIST.md) records the OD-51 identity and limits.

## Before an experimental public release

The [release gates](product/RELEASE_GATES_RECONCILED.md) apply unchanged, including independent evaluation, qualification of any supported agent and platform, validation on unlike use cases, a verified security reporting route and release engineering.

## Current milestone sequence

Closed within their recorded scope: `M00` DX Excellence, `M01` Foundation Audit, `M02` Distribution Provenance, `M03-01` Capability Preflight, `M03-03` Autonomous Delivery & Recovery and Adaptive CI, `M04` Installation & Developer Experience, `M04-C` Resumable Engineering Lifecycle and `M04-D` Token & Resource Efficiency (its CI-time target, repeatability and token cost remain unestablished). `M03-04` Governance, Harness & Branching is closed partially. `M03-02` Automatic Evidence & Measurement is merged; this page records no closure for it.

Open: `M04-B` Technical Debt & Repository Consolidation.

Not started or not authorized: `M05` Multi-Provider Hardening and Qualification, `M06` Security, Release Readiness and Qualified Alpha (not authorized), `M07` KARASU Integration (on hold), `M08` Multi-Domain Validation and Benchmarking (proposed), `M09` Community Launch (proposed) and `M10` Scientific Publication (proposed).

The [project roadmap](../ROADMAP.md#canonical-milestone-sequence-m00m09-owner-ratified-2026-12-03-aligned-by-kuwaken-strategic-alignment-001) keeps horizons and capabilities; its milestone table may lag this list.

## Research directions

Collect bounded experience from real use and separately authorized downstream orchestration. Use controlled calibration and comparative benchmarks to test the [research hypotheses](research/RESEARCH_AGENDA.md#7-falsifiable-research-candidates-hy-01hy-10). Use that evidence to choose next-version changes.

## Long-term horizons

- H1 — Professional Foundation.
- H2 — Efficient Agentic Engineering.
- H3 — Multi-Agent Interoperability.
- H4 — Adaptive Engineering Intelligence.
- H5 — Autonomous Engineering.
- H6 — Open Industry Standard.

## What is not established

- No benchmark of agent quality or productivity has been run, so no such claim is made ([what has been measured](BENCHMARKS.md)).
- Verification detects problems after execution. It does not sandbox or confine an agent.
- Production readiness, autonomous operation and industry adoption are not claimed.
- Platform and agent evidence is limited to what the [qualification matrix](../QUALIFICATION_MATRIX.md) records.
