<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="website/public/brand/wordmark-geo-on-dark.svg" />
    <img src="website/public/brand/wordmark-geo-on-light.svg" alt="KUWAKEN" width="350" height="80" />
  </picture>
</h1>

**Engineering the agentic era.**

*Your AI. Your workflow. Our engineering foundation.*\
*Simple outside. Rigorous inside.*

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)

[**Website**](https://mmontielpz.github.io/kuwaken/) · [**Quickstart**](docs/QUICKSTART.md) · [**Architecture**](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [**Methodology**](WORKFLOW.md) · [**Docs**](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [**Qualification**](QUALIFICATION_MATRIX.md) · [**Roadmap**](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md)

</div>

---

A lightweight, provider-agnostic Agentic Engineering Framework for governed and verifiable development with native AI coding agents.

Its primary capability is deterministic engineering orchestration: KUWAKEN is a Lightweight Deterministic Agentic Engineering Orchestrator that bounds, observes and verifies the work your own agent does.

| Property | Today |
|---|---|
| **Status** | Experimental Alpha (`2.0.0a1`), MIT License |
| **Execution** | Provider-native: your agent CLI, its login and its permissions |
| **Autonomy** | Supervised: a person approves the scope and accepts the result |
| **Security boundary** | Policy only: it detects problems after execution and is not a sandbox |
| **Distribution** | Source only: no PyPI package or release tag |
| **Platform** | Linux `x86_64`; macOS and Windows are `NOT TESTED` |

## Why KUWAKEN

AI coding agents can drift out of scope, silently edit tests or governance files, or claim completion without verifiable evidence.

KUWAKEN keeps your native AI coding CLI and adds engineering discipline around it, without replacing your agent loop, editor or subscription:

1. **Gate 1:** you agree the scope and the checks before any edit.
2. **Bounded work:** your agent edits inside that scope.
3. **Verification:** an offline verifier compares Git state, protected paths and evidence with the agreement.
4. **Gate 2:** a person accepts one exact candidate.

It is a standard-library Python CLI plus an offline Agent Skill: no background service, no database, no third-party runtime dependencies and no direct commercial model API calls.

## Quick Start

### Install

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

### A task end to end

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

## How it works

```mermaid
flowchart LR
  B["Bound<br/>Gate 1: scope, exclusions, checks"] --> O["Observe<br/>your agent edits within scope"]
  O --> V["Verify<br/>PASS, PARTIAL or BLOCKED"]
  V --> A["Accept<br/>Gate 2: one exact SHA"]
  V -.->|"bounded correction"| O
```

- **Bound, Observe, Verify (BOV):** agree the scope, work inside it, verify the exact candidate, then accept it.
- **Minimum Sufficient Engineering:** deterministic checks first, governance in proportion to risk, and bounded corrective iterations.
- **Go deeper:** [architecture and trust boundaries](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) and [workflow](WORKFLOW.md).

## See it work

A verifier run from the disposable [first-five-minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md). No agent runs: one permitted edit passes, then a mismatched claim is rejected.

```text
$ kuwaken init --repo "$TMP/repo" --apply
[…]
RESULT: INITIALIZED  [exit 0]

$ kuwaken verify --repo "$TMP/repo" --result "$TMP/evidence/result.pass.json" --baseline-record "$TMP/evidence/baseline.json" --format summary
Status: PASS (computed: PASS, claimed: PASS)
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

Excerpt captured on 2026-12-06 on Linux `x86_64` with Python 3.14.10. Run the example to reproduce it.

## Capabilities

| Capability | State |
|---|---|
| Scope baseline, verifier, diagnostics and Skill bundle (`init`, `baseline`, `verify`, `doctor`) | **Available** (experimental) |
| Offline wheel build and local install from a reviewed commit | **Available** (source only) |
| Local Git delivery with safe-stop and read-only recovery | **Experimental**: qualified in one scoped run with Codex |
| Assisted self-dogfooding | **Experimental**: observed once, with partial orchestration |
| Automated GitHub pull request and hosted CI delivery | **Not tested** live |
| A shorter `kw` command and provider launchers | **Planned** next; not implemented |
| Deep provider qualification, macOS, Windows, benchmarks | **Not tested** |

The evidence behind each state is in the [qualification matrix](QUALIFICATION_MATRIX.md) and the [S3/S4 summary](https://github.com/mmontielpz/kuwaken/blob/main/docs/qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md).

## Compatibility and qualification

The architecture is provider-agnostic. Evidence is not: it applies to the version and scenario observed, and is not general support.

| Agent CLI | Minimum live observation (ST-03, 2026-12-02) | Further scoped evidence |
|---|---|---|
| Claude Code | `2.1.333` | Human clean-room run (`e0ef88c1`) |
| OpenAI Codex | `0.172.0` | Disposable end-to-end run with `0.174.0` (S3) |
| Google Antigravity | `1.5.22` | None |
| GitHub Copilot CLI | `1.0.117` | Autonomous use on `HOLD` (`PENDING_M05`) |

Deep qualification (`Q2`) is `NOT RUN` for every provider. The ST-03 wheel upgrade/rollback lifecycle is `BLOCKED` and independent isolation is `NOT VERIFIED`; see the [qualification matrix](QUALIFICATION_MATRIX.md).

## Documentation, support and contributing

| I want to | Read |
|---|---|
| Install and verify a first task | [Quickstart](docs/QUICKSTART.md) |
| Understand the method | [Workflow](WORKFLOW.md), [result contract](RESULT_CONTRACT.md) |
| Operate delivery | [Delivery executor](docs/DELIVERY_EXECUTOR.md) |
| Know what is proven | [Qualification matrix](QUALIFICATION_MATRIX.md), [benchmark protocol](https://github.com/mmontielpz/kuwaken/blob/main/docs/research/BENCHMARK_PROTOCOL.md) (no benchmark has been run) |
| See what comes next | [Public roadmap](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md), [changelog](https://github.com/mmontielpz/kuwaken/blob/main/CHANGELOG.md) |
| Find everything else | [Documentation index](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) |

**Support.** KUWAKEN is an independent open-source project and financial sponsorship is **not yet enabled**. You can help by trying the [Quickstart](docs/QUICKSTART.md) on Linux and reporting friction in [GitHub Issues](https://github.com/mmontielpz/kuwaken/issues).

**Contributing.** Read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and the [code of conduct](https://github.com/mmontielpz/kuwaken/blob/main/CODE_OF_CONDUCT.md). A person must stand behind every change, and material AI assistance must be disclosed. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). Released under the [MIT License](LICENSE); cite with [CITATION.cff](https://github.com/mmontielpz/kuwaken/blob/main/CITATION.cff).
