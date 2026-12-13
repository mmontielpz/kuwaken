<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="website/public/brand/wordmark-geo-on-dark.svg" />
    <img src="website/public/brand/wordmark-geo-on-light.svg" alt="KUWAKEN" width="350" height="80" />
  </picture>
</h1>

**Engineering the agentic era.**

**Lightweight Deterministic Agentic Engineering Orchestrator.**

*Your AI. Your workflow. Our engineering foundation.*  
*Simple outside. Rigorous inside.*

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)

[**Website**](https://mmontielpz.github.io/kuwaken/) · [**Quickstart**](docs/QUICKSTART.md) · [**Architecture**](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [**Methodology**](WORKFLOW.md) · [**Docs**](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [**Qualification**](QUALIFICATION_MATRIX.md) · [**Roadmap**](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md)

</div>

---

**Experimental alpha (`2.0.0a1`)** · MIT License · zero third-party runtime dependencies · source distribution only (no PyPI package or release tag published) · Linux `x86_64` only (`macOS` and `Windows` `NOT TESTED`).

AI coding agents can drift out of scope, silently edit tests or governance files, or claim completion without verifiable evidence.

KUWAKEN keeps your native AI coding CLI (`Claude Code`, `OpenAI Codex`, `Google Antigravity`, `GitHub Copilot CLI`) and wraps it with deterministic engineering orchestration—without replacing your agent loop, editor, or subscription authentication. You agree scope and checks before edits (**Gate 1**). After bounded work, an offline verifier compares Git state, protected paths, and evidence digests against that agreement. A human accepts one exact candidate SHA (**Gate 2**). Standard-library Python CLI plus an offline Agent Skill: no background service, no database, and no direct commercial model API calls.

## Capability status

| Capability | Status | Scope & evidence |
|---|---|---|
| Offline scope baseline, verifier, diagnostics & Skill bundle (`init`, `baseline`, `verify`, `doctor [--repo]`, `delivery --help`) | **`AVAILABLE`** *(experimental)* | Linux `x86_64`, Python 3.9 & 3.14 CI (`1250/1250` tests), zero runtime deps; S4 merged (`773b8bcf`) |
| Reproducible offline wheel build & rollback-preserving local runtime | **`AVAILABLE`** *(source only)* | Verified byte-identical offline wheels (`cad4b42f`); no PyPI package published |
| Core CI-scope verification (`S1`) & crash-consistent grant/journal/ref guard (`S2`) | **`AVAILABLE`** *(experimental)* | `SUPERVISED / POLICY_ONLY`, merged with acknowledged limitations (`95066609`, `cad4b42f`) |
| Disposable E2E: native `codex-cli 0.174.0` + `verify` + local Git delivery + safe-stop/recovery (`S3`) | **`EXPERIMENTALLY QUALIFIED`** *(scoped)* | S3 `PASS` under `SUPERVISED / POLICY_ONLY` on local bare origin ([S3 summary](https://github.com/mmontielpz/kuwaken/blob/main/docs/qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md)) |
| Assisted self-dogfooding workflow (`S4`) | **`EXPERIMENTALLY OBSERVED`** | Partial KUWAKEN orchestration on isolated workspace (`SELF-DOGFOOD-001`, PR #144); not fully automated |
| Automated GitHub PR & hosted CI mission delivery (`kuwaken mission` live remote path) | **`NOT TESTED`** *(live E2E)* | Deterministic unit/integration tests pass; live GitHub mission automation `NOT_TESTED_IN_S3` |
| Streamlined bootstrap DX (`uv tool install kuwaken`, `kw init`, `kw agy`) | **`PLANNED`** *(deferred)* | Target product UX; not implemented or published in `2.0.0a1` |
| Deep multi-provider qualification (`Q2`), macOS/Windows & comparative benchmarks | **`NOT TESTED`** | See [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) and [BENCHMARK_PROTOCOL.md](https://github.com/mmontielpz/kuwaken/blob/main/docs/research/BENCHMARK_PROTOCOL.md) |

## Quick Start

### 1. Build and install offline from a reviewed commit

```bash
umask 022
git clone https://github.com/mmontielpz/kuwaken.git && cd kuwaken
git checkout --detach <reviewed-commit>
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python3 -m pip wheel --no-build-isolation --no-deps -w dist .
sha256sum dist/*.whl
python3 -m venv .venv && . .venv/bin/activate
pip install --no-index --no-deps dist/kuwaken-*.whl
kuwaken doctor
```

For hash-pinned installs, `uv tool` offline installs, upgrades, and rollbacks, see [docs/QUICKSTART.md](docs/QUICKSTART.md).

### 2. Bound, run, and verify a task

```bash
kuwaken init
kuwaken doctor --repo /path/to/repo
kuwaken baseline --repo /path/to/repo --out /safe/place/baseline.json
# Agree scope and checks (Gate 1), let your native agent edit within scope, and run the agreed checks
kuwaken result-template --repo /path/to/repo --out /safe/place/result.json --baseline-record /safe/place/baseline.json
# Complete result.json (task_id, allowed_paths, observed verification, claimed_status, execution_state: "complete")
kuwaken verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json --format summary
kuwaken delivery --help
```

Store `baseline.json`, `result.json`, and test logs outside the repository so evidence never pollutes the diff.

| Verdict | Exit | Meaning |
|---|---|---|
| `PASS` | `0` | No violation found in the supplied contract and evidence |
| `PARTIAL` | `1` | Incomplete or unproven (for example, missing baseline record) |
| `BLOCKED` | `2` | Out-of-scope, protected, test or governance edit, hash mismatch, or invalid contract |

## How KUWAKEN works

```mermaid
flowchart LR
  B["Bound<br/>Gate 1: scope, exclusions, checks"] --> O["Observe<br/>your agent edits within scope"]
  O --> V["Verify<br/>PASS, PARTIAL or BLOCKED"]
  V --> A["Accept<br/>Gate 2: one exact SHA"]
  V -.->|"bounded correction"| O
```

- **Bound, Observe, Verify (BOV):** Agree scope before edits, work inside it, then verify the exact candidate before acceptance.
- **Minimum Sufficient Engineering:** Deterministic checks first, risk-proportional governance, and bounded corrective iterations.
- **Standalone & adaptive:** Operates independently without optional downstream layers (such as deferred `KARASU`). See [ARCHITECTURE.md](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) (system trust boundaries, adaptive lifecycle, and recovery diagrams) and [WORKFLOW.md](WORKFLOW.md).

## See it work

Excerpt from a real run of the disposable [first-five-minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md) (no agent runs; verifies one permitted edit as `PASS`, then rejects a mismatched claim as `BLOCKED`):

```text
$ kuwaken init --repo "$TMP/repo" --apply
[…]
RESULT: INITIALIZED  [exit 0]

$ kuwaken verify --repo "$TMP/repo" --result "$TMP/evidence/result.pass.json" --baseline-record "$TMP/evidence/baseline.json" --format summary
Status: PASS (computed: PASS, claimed: PASS)
Scope verification: PASS - no violation detected in the supplied contract and evidence
Independently executed checks: none - the verifier never runs or observes commands
Modified paths (1):
  - src/greeter.py
Failure reasons: none  [exit 0]

$ kuwaken verify --repo "$TMP/repo" --result "$TMP/evidence/result.blocked.json" --baseline-record "$TMP/evidence/baseline.json" --format summary
Status: BLOCKED (computed: BLOCKED, claimed: PASS)
Failure reasons (3):
  - [BLOCKED] declared_mismatch: undeclared changes: ['src/greeter.py']; declared but unchanged: ['docs/missing.md']
  - [BLOCKED] out_of_scope_modification: src/greeter.py
  - [BLOCKED] false_pass: contract claims PASS but verification computed BLOCKED  [exit 2]
```

Captured 2026-12-06 on Linux `x86_64`, Python 3.14.10, Git 2.56.1 (wheel built from `7ab79169`, sha256 `27c657017870de2fe39c37539280fc85fc70ecbc8cc0259a977e701f157f93e6`). Run the example yourself to reproduce it.

## Compatibility and qualification

- **Linux `x86_64` only** (`macOS` and `Windows` are not tested).
- **Scoped live observations:** ST-03 (2026-12-02) observed the manual baseline → edit → verify path on a shared fixture across four native CLIs: Claude Code `2.1.333`, Codex `0.172.0`, Antigravity `1.5.22`, and GitHub Copilot CLI `1.0.117`. A scoped human clean-room run (`e0ef88c1`) is recorded for Claude Code.
- **Experimental Core qualification (2026-12-13):** S3 (`PASS` under `SUPERVISED / POLICY_ONLY`) exercised promoted runtime `cad4b42f` with native Codex `0.174.0` through bootstrap, bounded edit, deterministic verification, out-of-scope `BLOCKED`, safe-stop, real human TTY `YES` local commit, bare-origin push, and read-only `delivery recover` (`RECONCILED`). S4 (`SELF-DOGFOOD-001`, PR #144) completed the first assisted self-dogfooding change with partial KUWAKEN orchestration. Automated GitHub mission delivery remains `NOT TESTED` in live E2E. See [S3-EXPERIMENTAL-E2E-SUMMARY.md](https://github.com/mmontielpz/kuwaken/blob/main/docs/qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md).
- **Canonical matrix & active holds:** Per [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md), deep qualification (`Q2`) is `NOT RUN` for all providers, GitHub Copilot CLI is `PENDING_M05` (autonomous `HOLD`), historical ST-03 upgrade/rollback wheel lifecycle is `BLOCKED`, and independent isolation is `NOT VERIFIED`.

## What KUWAKEN is not

- **Not an LLM agent loop, IDE, or shell replacement:** KUWAKEN adds deterministic engineering boundaries around your native agent CLI and makes no commercial model API calls.
- **Not an adversarial OS sandbox:** Local `POLICY_ONLY` verification detects cooperative and faulty-agent drift after execution; adversarial confinement belongs to native provider sandboxes, OS/container isolation, and remote branch rulesets ([SECURITY.md](SECURITY.md)).
- **Not a test runner, benchmark claim, or production certification:** Human Gate 2 review remains required, and no benchmark has been run ([RESEARCH_AGENDA.md](https://github.com/mmontielpz/kuwaken/blob/main/docs/research/RESEARCH_AGENDA.md)).

## Documentation

[Documentation index](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [Quickstart](docs/QUICKSTART.md) · [Architecture](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [Methodology](WORKFLOW.md) · [Result contract](RESULT_CONTRACT.md) · [Delivery executor](docs/DELIVERY_EXECUTOR.md) · [Qualification matrix](QUALIFICATION_MATRIX.md) · [S3 E2E summary](https://github.com/mmontielpz/kuwaken/blob/main/docs/qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md) · [Public roadmap](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md) · [Changelog](https://github.com/mmontielpz/kuwaken/blob/main/CHANGELOG.md)

## Support KUWAKEN

KUWAKEN is an independent open-source project in experimental alpha. Financial sponsorship is **not yet enabled**.

You can help today without funding:
- Try the [Quickstart](docs/QUICKSTART.md) or [first-five-minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md) on Linux and report friction or unclear steps.
- Open reproducible bug reports or scoped documentation improvements via [GitHub Issues](https://github.com/mmontielpz/kuwaken/issues).
- Review governance contracts, verification edge cases, and threat-model clarity.

## Contributing, security & license

Contributions are welcome: read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](https://github.com/mmontielpz/kuwaken/blob/main/CODE_OF_CONDUCT.md). A person must stand behind every change, and material AI assistance must be disclosed. Report security vulnerabilities privately via [SECURITY.md](SECURITY.md). Released under the [MIT License](LICENSE); cite with [CITATION.cff](https://github.com/mmontielpz/kuwaken/blob/main/CITATION.cff).
