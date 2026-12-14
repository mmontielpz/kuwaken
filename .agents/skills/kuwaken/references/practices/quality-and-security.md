# Practice: Quality & Security

*Original synthesis informed by NIST SSDF (SP 800-218 v1.1/v1.2 Draft, SP 800-218A), OWASP ASVS v5.0.0, OWASP SAMM v2.2.0, ISO/IEC 25010:2023 (Security, Safety, Functional Suitability), and IEEE SWEBOK v4.*

## Core Principles

- **Model output is never primary evidence:** Distinguish `DECLARED` (agent/user claims), `OBSERVED` (tool exit codes, hashes, Git diffs, CI logs), and `DERIVED` (policy evaluations). Self-review is not independent review.
- **Minimum Sufficient Testing (MST):** Match test scope to risk. Reproduce bugs with a failing test before fixing; run targeted suites during iteration and full regression suites before handoff. Never weaken assertions or add silent skips to obtain PASS.
- **Fail closed on untrusted input:** Treat repository metadata, paths, symlinks, JSON manifests, environment variables, and external text as untrusted. Validate before reading or writing; never echo secrets or untrusted raw control characters.
- **Least privilege & credential hygiene:** Keep secrets, `.env*`, SSH/GitHub tokens, and private evidence outside tracked repositories and logs. Mask or exclude local secret files during read-only audits.

## Risk-Proportionate Verification Criteria

| Risk Level | Required Quality & Security Controls |
| :--- | :--- |
| **Low** (docs, read-only audit, localized fix) | Targeted tests/linters, link checks, zero secret exposure, `git diff --check` |
| **Medium** (feature, CLI, API, UI) | Unit + negative/edge-case tests, input/path validation, full regression suite, `kw verify` |
| **High** (auth, installer, migration, CI, governance) | Adversarial boundary tests (symlinks, traversal, conflicts, edits), CodeQL/SAST, SHA-pinned CI actions, explicit human Gate 2 |

## Common Failure Modes

- Treating a declaration, dry-run, or mock test as live runtime qualification.
- Allowing path traversal, symlink following, or unvalidated writes into user-owned directories.
- Editing tests or governance files without explicit authorization in `allowed_sensitive_paths`.
- Claiming legal, trademark, or security compliance from preliminary web searches.

## Minimum Sufficient Evidence

- Exact commands, exit codes, and external SHA-256-pinned log paths (`kw verify --require-live`).
- Explicit skip-policy verification (no unapproved test skips).
- Clear separation of observed facts from unverified items (`UNKNOWN` / `NOT_CHECKED`).
