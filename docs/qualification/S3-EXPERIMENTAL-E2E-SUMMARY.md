# Experimental E2E Qualification & Assisted Self-Dogfooding Summary (S1–S4)

This page records the sanitized, public-safe summary of KUWAKEN's reduced Experimental Mini MVP verification sequence on Linux `x86_64` under `SUPERVISED / POLICY_ONLY`. It supplements—and does not replace—the canonical [Qualification Matrix](../../QUALIFICATION_MATRIX.md).

## Accepted Experimental Core Baseline (2026-12-13)

| Slice | Scope | Disposition & Accepted Revision |
|---|---|---|
| **S1 (`M-LIFECYCLE-01A`)** | CI check-scope verification, candidate SHA binding, ruleset pagination, and pre/post-merge policy consistency | `ACCEPT WITH ACKNOWLEDGED LIMITATIONS` (`SUPERVISED / POLICY_ONLY`) · PR #140 · merged `95066609` |
| **S2 (`M-CORE-MIN-01`)** | Crash-consistent grant commit-point ordering, parent-directory `fsync`, `ClosureJournal` transition ordering, and `AUD-04` replacement-ref closure guard | `ACCEPT WITH ACKNOWLEDGED LIMITATIONS` (`SUPERVISED / POLICY_ONLY`) · PR #142 · merged `cad4b42f` |
| **Promoted Local Runtime** | Reproducible offline wheel build from `cad4b42f` (two independent builds byte-identical, `sha256: dfc46e088fb12caf45bb1ebd7983aef69e305b0e4328f295e109ffe8f0434efb`), side-by-side install with rollback targets preserved | Promoted on Linux `x86_64` (Python `3.14.10`, Git `2.56.1`) |

## S3 — Disposable-Project E2E Qualification (`PASS`, Scoped)

Executed using the promoted `cad4b42f` runtime and native **OpenAI Codex CLI `0.174.0`** against a fresh disposable Git repository and local bare origin:

1. **Native bootstrap & pre-work baseline:** `kuwaken init --apply`, `kuwaken doctor` (`RESULT: READY`), `kuwaken baseline`, and pre-work RED oracle (`exit 1`).
2. **Bounded native execution:** Native `codex-cli 0.174.0` applied a minimal in-scope fix (`src/clamp.py`, `+1/-1`) without modifying tests or governance files; independent post-work oracle passed (`4/4` tests `OK`).
3. **Deterministic verification & negative control:** `kuwaken verify` returned `PASS` (`exit 0`) on the valid candidate, `BLOCKED` (`exit 2`) on a deliberate out-of-scope edit, and `PASS` (`exit 0`) after restoring the candidate state.
4. **Safe-stop controls:** Non-interactive delivery execution failed closed (`NON_INTERACTIVE_APPROVAL_REQUIRED`, `exit 2`) with zero mutations; an orphaned `grant.json` without a matching journal entry failed closed (`GRANT_MISSING`) with zero automatic replay.
5. **Real human Gate 2 & local Git delivery:** After `kuwaken delivery plan` / `delivery verify` (`READY`), the owner personally entered `YES` at the interactive local commit prompt (`COMMITTED`, `LOCAL_COMMIT_ONLY`, candidate SHA `5384aedc`), authorized pushing the exact candidate to the disposable bare origin (remote SHA and tree verified), and verified read-only `kuwaken delivery recover` → `RECONCILED` (`mutations: NONE`).

## S4 — First Assisted Self-Dogfooding (`SELF-DOGFOOD-001`)

- **PR #144** (`kuwaken/cli.py`, `tests/test_cli.py`, Frozen Core unchanged), merged at `773b8bcfc6a607b46da045e333e94fc3184e552c` (`ACCEPT WITH ACKNOWLEDGED LIMITATIONS`, `SUPERVISED / POLICY_ONLY`).
- Added optional `kuwaken doctor --repo PATH` (fail-closed on missing, non-directory, or unresolvable paths) and read-only `kuwaken delivery --help` / `-h` (exit `0` before importing `kuwaken/delivery.py`).
- **Execution boundary:** Accurately classified as **assisted self-dogfooding with partial KUWAKEN orchestration**. The accepted `cad4b42f` runtime executed against an isolated candidate workspace (`doctor`, `baseline`, `result-template`, `verify` `PASS`); non-interactive `codex exec` (implementation and offline delta review) and GitHub PR delivery ran externally. Local deterministic CI (`1250/1250` tests) and hosted PR CI (Python `3.14`, Python `3.9`, reproducible wheel builders, CodeQL, `ci-gate`) passed.

## Explicit Boundaries & What Remains Untested

- **Automated GitHub PR & hosted CI mission delivery (`kuwaken delivery execute --native` / `kuwaken mission` live remote path):** `NOT TESTED` in S3/S4 live qualification. S3 exercised a local bare origin, and S4 hosted PR CI ran through a standard GitHub PR workflow rather than automated KUWAKEN remote mission delivery.
- **Deep multi-provider qualification (`Q2`):** `NOT RUN` for all providers. See [QUALIFICATION_MATRIX.md](../../QUALIFICATION_MATRIX.md) for canonical rows and active holds (including GitHub Copilot CLI `PENDING_M05`).
- **Platforms:** Linux `x86_64` only; macOS and Windows are `NOT TESTED`.
- **Security & assurance boundary:** `SUPERVISED / POLICY_ONLY` is post-execution detection and operator-governed handoff, not adversarial OS sandboxing. Human Gate 1 and Gate 2 remain required.
- **Benchmarks & production readiness:** No comparative benchmark has been run; production readiness and full autonomy are not claimed.
