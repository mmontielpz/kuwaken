# Practice: Reliability & DevOps

*Original synthesis informed by Google SRE (2nd Ed.), DORA (2024–2025 5 Metrics), ISO/IEC/IEEE 12207:2026, and NIST SSDF supply-chain integrity practices.*

## Core Principles

- **Reproducible builds & locked dependencies:** Build release/candidate artifacts offline with `umask 022` and `SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)`. Verify byte-for-byte SHA-256 identity across two independent builds.
- **Atomic state transitions & safe rollback:** Stage upgrades in exclusive temporary directories, verify byte-for-byte before swap, preserve user-modified files by failing closed, and prove clean rollback.
- **Distinguish infrastructure failures from product failures:** When CI fails on an upstream mirror timeout or transient runner outage before tests execute, perform **one bounded retry of failed jobs only** before modifying CI configuration. Never inflate timeouts blindly or add `continue-on-error`.
- **Guarded delivery:** Respect branch protection and required CI gates. Merge only an exact accepted SHA using `--match-head-commit`, then verify remote trunk SHA and tree identity.

## DORA-Aligned Operational Discipline

Track and minimize **Change Fail Rate**, **Deployment Rework Rate**, **Lead Time**, and **Failed Deployment Recovery Time** without weakening verification:
- Prefer targeted local checks during iteration; reserve full multi-version/multi-browser matrices for candidate verification and CI.
- Record recurring operational waste (e.g., uncached CI downloads, repeated retries) in private `OBSERVATIONS.md` / `ai-sdlc-measurement/1` records rather than applying ad-hoc workarounds.

## Common Failure Modes

- Editing `.github/workflows/` to paper over a transient upstream APT/network outage instead of verifying with one bounded rerun.
- Assuming a local test pass guarantees clean install/uninstall/rollback in an isolated environment.
- Pushing unverified commits or merging after a new commit invalidated prior acceptance.

## Minimum Sufficient Evidence

- Two-build SHA-256 comparison log for distribution artifacts.
- Isolated environment install/upgrade/rollback logs.
- Green required CI checks (including `ci-gate`) on the exact candidate SHA, plus experience/measurement capture via `kw experience` and `kw measure`.
