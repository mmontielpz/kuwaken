# KUWAKEN roadmap

KUWAKEN is an experimental open-source Agentic Engineering Framework for reliable, efficient, and verifiable software engineering with AI coding agents. The [project roadmap](../ROADMAP.md) holds the canonical horizons, decisions, and sequence.

**Status:** `2.0.0a1`, experimental alpha (`ST-03` multi-provider Linux qualification PASS and independent human `G3`/`G10` qualification `CLOSED_ACCEPTED`; frozen `2.0.0.dev1` internal baseline preserved at `9318309`). Source distribution only; PyPI publication and formal GitHub releases are deferred (`ST-05B`).

## Available today

- The Bound, Observe, Verify workflow with risk-based authorization tiers (`supervised` default, `delegated`, `standing`), policy-based acceptance guardrails, and the 8-point Minimum Sufficient Engineering standard.
- The autonomous E2E lifecycle (`Intent -> Plan -> Implement -> Test -> Analyze -> Correct -> Verify -> Commit -> Push -> PR -> CI -> Guarded Merge -> Closure`) with bounded corrective iterations and resumable host-side closure.
- A deterministic offline CLI for Git baselines, post-execution scope verification (`ai-sdlc-lite-result/1`, preserving `dev1`/`dev2` compatibility) and controlled local Git delivery.
- An installable Skill, experimental experience and measurement records (`ai-sdlc-measurement/1`), and a deterministic test suite run on Linux in CI.
- The [quickstart](QUICKSTART.md) and a disposable example with PASS and BLOCKED outcomes.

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

- No benchmark has been run, so no efficiency or productivity claim is made.
- Verification detects problems after execution. It does not sandbox or confine an agent.
- Production readiness, autonomous operation and industry adoption are not claimed.
- Platform and agent evidence is limited to what the [qualification matrix](../QUALIFICATION_MATRIX.md) records.
