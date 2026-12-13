<p>
  <img src="website/public/brand/mascot/kuwa-64.svg" alt="KUWAKEN Kuwa robotic stag beetle mascot" width="64" height="64">
</p>

# KUWAKEN

**Lightweight Deterministic Agentic Engineering Orchestrator.**

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)

> **Your AI. Your workflow. Our engineering foundation.**
>
> **Simple outside. Rigorous inside.**

**[Website](https://mmontielpz.github.io/kuwaken/)** · **[Quickstart](docs/QUICKSTART.md)** · **[Architecture](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md)** · **[Methodology](WORKFLOW.md)** · **[Documentation](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md)** · **[Roadmap](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md)**

**Experimental alpha** (`2.0.0a1`) · MIT · zero third-party runtime dependencies · source distribution only (no PyPI package or release tag yet) · observed on Linux `x86_64` only (macOS and Windows `NOT RUN`).

AI coding agents can drift out of scope, silently edit tests or governance files, or claim completion without verifiable evidence.

KUWAKEN keeps your native AI coding CLI (`Claude Code`, `OpenAI Codex`, `Google Antigravity`, `GitHub Copilot CLI`) and adds deterministic engineering orchestration around it without replacing your agent loop or subscription authentication. You agree scope and checks before any edit (Gate 1). After bounded work, an offline verifier compares Git state, protected paths and evidence digests against that agreement. A human accepts one exact candidate SHA (Gate 2). KUWAKEN operates independently without optional downstream layers (such as deferred `KARASU`): standard-library Python CLI plus an Agent Skill, no service, no database, and no direct commercial model API calls.

### Capability status

| Capability | Status | Notes |
|---|---|---|
| Offline scope baseline, verifier & Skill bundle (`kuwaken init`, `baseline`, `verify`, `doctor`) | `AVAILABLE` (experimental) | Deterministic Linux Python 3.9 & 3.14 suite; zero runtime dependencies |
| Supervised delivery missions (`kuwaken mission`) | `EXPERIMENTAL` | Covered by deterministic tests; Core lifecycle/safety remediation & live E2E pilot in progress |
| Reproducible offline wheel build from Git checkout | `AVAILABLE` | Source checkout build below; no PyPI package published |
| Provider-independent bootstrap DX (`uv tool install kuwaken`, `kw init`, `kw agy`) | `PLANNED` (`Mini MVP Product`) | Target UX; not implemented or published in `2.0.0a1` |
| Deep multi-provider qualification (`Q2`) & empirical benchmarks | `NOT RUN` | See [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) and [BENCHMARK_PROTOCOL.md](https://github.com/mmontielpz/kuwaken/blob/main/BENCHMARK_PROTOCOL.md) |

## Quick Start

### Install

Build the wheel from a reviewed commit and install it offline. The digest is reproducible only with the same build-tool versions, file modes (`umask 022`), `SOURCE_DATE_EPOCH` and a fresh checkout ([Quickstart](docs/QUICKSTART.md) covers hash-pinned installs, upgrade and uninstall):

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

### Use

From inside the Git repository you want to work on, install the offline Skill and bound a task:

```bash
kuwaken init
kuwaken baseline --repo /path/to/repo --out /safe/place/baseline.json
# agree the scope and checks (Gate 1), let your native agent edit within that scope, and run the agreed checks
kuwaken result-template --repo /path/to/repo --out /safe/place/result.json --baseline-record /safe/place/baseline.json
# complete result.json: task id, allowed paths, each check you ran with its exit code and evidence file, claimed status,
# and last of all execution_state set to "complete" (the template writes "in_progress", which verify reports as BLOCKED)
kuwaken verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json --format summary
```

`result-template` writes a fail-closed starting point (placeholder task id and paths, no checks, status `BLOCKED`). Until you complete it, `verify` correctly refuses it. The fields are defined in the [result contract](RESULT_CONTRACT.md); the first-five-minutes example below ships completed result files.

| Verdict | Exit | Meaning |
|---|---|---|
| `PASS` | `0` | No violation found in the supplied contract and evidence |
| `PARTIAL` | `1` | Incomplete or unproven, for example a missing baseline record |
| `BLOCKED` | `2` | Out-of-scope or protected change, test or governance edit, hash mismatch, or invalid contract |

Keep baseline and result records outside the repository so they never pollute the diff.

## See it work

A real run of the disposable [first-five-minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md): one permitted edit verified as `PASS`, then a result that does not match the change, rejected as `BLOCKED`. No agent runs. It is not a live autonomous engineering qualification.

```text
$ kuwaken init --repo "$TMP/repo" --apply
[…]
RESULT: INITIALIZED
[exit 0]
$ kuwaken doctor
[…]
RESULT: READY (required checks only; UNKNOWN items remain UNKNOWN)
[exit 0]
$ kuwaken baseline --repo "$TMP/repo" --out "$TMP/evidence/baseline.json"
[…]
baseline_sha: f374b182240faa4b5c807d239b726609b35d11c8
dirty paths: 0 (untracked contents not read: 0)
[…]
[exit 0]
# edit src/greeter.py, then run the example's unit tests: both commands exit 0
$ kuwaken verify --repo "$TMP/repo" --result "$TMP/evidence/result.pass.json" --baseline-record "$TMP/evidence/baseline.json" --format summary
Status: PASS (computed: PASS, claimed: PASS)
Scope verification: PASS - no violation detected in the supplied contract and evidence
[…]
Independently executed checks: none - the verifier never runs or observes commands
[…]
Note: PASS does not show that the recorded checks ran or passed; re-run them yourself before acceptance.
[…]
Modified paths (1):
  - src/greeter.py
[…]
Failure reasons: none
[…]
[exit 0]
$ kuwaken verify --repo "$TMP/repo" --result "$TMP/evidence/result.blocked.json" --baseline-record "$TMP/evidence/baseline.json" --format summary
Status: BLOCKED (computed: BLOCKED, claimed: PASS)
Scope verification: BLOCKED - violation or missing/ambiguous evidence; see failure reasons
[…]
Independently executed checks: none - the verifier never runs or observes commands
[…]
Modified paths (1):
  - src/greeter.py
[…]
Failure reasons (3):
  - [BLOCKED] declared_mismatch: undeclared changes: ['src/greeter.py']; declared but unchanged: ['docs/missing.md']
  - [BLOCKED] out_of_scope_modification: src/greeter.py
  - [BLOCKED] false_pass: contract claims PASS but verification computed BLOCKED
[…]
[exit 2]
```

Captured 2026-12-06 on Linux `x86_64`, Python 3.14.10, Git 2.56.1, in a clean environment, from the installation path above. The wheel was built from commit `7ab79169ac7ce7bc804b67da0e7c38e0b0d0e8ce` (sha256 `27c657017870de2fe39c37539280fc85fc70ecbc8cc0259a977e701f157f93e6`). Setup commands (including the two that copy the baseline SHA into the example's result files) are omitted, `[…]` marks trimmed output, and the temporary directory is shown as `$TMP`. The example's `verify` commands add `--format summary`; everything else is as written in the example. Two builds on the same toolchain produced the same wheel digest. Run the example yourself to reproduce it.

## How KUWAKEN works

```mermaid
flowchart LR
  B["Bound<br/>Gate 1: scope, exclusions, checks"] --> O["Observe<br/>your agent edits within scope"]
  O --> V["Verify<br/>PASS, PARTIAL or BLOCKED"]
  V --> A["Accept<br/>Gate 2: one exact SHA"]
  V -.->|"bounded correction"| O
```

- **Bound, Observe, Verify (BOV).** Agree the scope before edits, work inside it, then verify against the exact candidate.
- **Minimum Sufficient Engineering.** Deterministic checks first, governance proportional to risk, and a bounded number of corrective iterations.
- **Adaptive lifecycle.** Discovery, Design, Planning, Implementation, Verification, Delivery, Operation and Evolution form an iterative model, not a waterfall. See [Architecture](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) and [Methodology](WORKFLOW.md).

## What you get

- **Scope verification:** `kuwaken baseline` and `kuwaken verify` detect out-of-scope, protected-path, test and governance changes after the fact. The verifier never runs your commands. [Result contract](RESULT_CONTRACT.md).
- **Offline Skill bundle:** `kuwaken init` writes the Agent Skill and its progressive `references/` for `agents` or `claude-code` targets, with an ownership manifest. [Quickstart](docs/QUICKSTART.md).
- **Environment check:** `kuwaken doctor` is read-only and reports `UNKNOWN` instead of guessing.
- **Supervised delivery missions:** `kuwaken mission` carries one exact candidate through pull request, CI, guarded merge and a closure receipt, with bounded correction. Implemented and covered by deterministic tests; live delivery qualification is not yet done. [Delivery executor](docs/DELIVERY_EXECUTOR.md).
- **Progressive engineering knowledge:** the Skill loads practice and use-case references only when relevant. [Skill](.agents/skills/kuwaken/SKILL.md).

## Compatibility and qualification

Linux `x86_64` only; macOS and Windows are not tested. A minimum live observation (ST-03, 2026-12-02, on an earlier baseline) exercised the manual path (baseline, native agent edit, verify) with four native CLIs on a shared fixture: Claude Code `2.1.333`, Codex `0.172.0`, Antigravity `1.5.22` and GitHub Copilot CLI `1.0.117`. A scoped human clean-room run (`e0ef88c1`) is recorded for Claude Code. Per [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) Reporting Rule 3, **"Qualified"** requires a verified deep row (`NOT RUN` for all providers today); these are scoped observations, not a support guarantee for the current commit.

The [qualification matrix](QUALIFICATION_MATRIX.md) is canonical and carries the open holds. Three matter most today: GitHub Copilot CLI is `PENDING_M05` (autonomous `HOLD`), the historical ST-03 upgrade and rollback wheel lifecycle is `BLOCKED`, and independent isolation is `NOT VERIFIED`. A matrix row records an observation, not a promise of support; do not rely on a combination it does not list.

## What KUWAKEN is not

- Not an LLM agent loop, IDE, or replacement terminal shell. KUWAKEN orchestrates deterministic engineering boundaries around your native agent CLI and makes no direct commercial model API calls.
- Not an adversarial OS sandbox. Local `POLICY_ONLY` verification detects cooperative and faulty-agent drift after execution; adversarial confinement belongs to native provider sandboxes, OS/container isolation, and remote GitHub branch rulesets. [SECURITY.md](SECURITY.md).
- Not a test runner or a production certification. Human Gate 2 review stays required, and no benchmark has been run.

Research hypotheses (cost, delegation, adaptive routing) are kept separate from demonstrated capabilities in the [research agenda](https://github.com/mmontielpz/kuwaken/blob/main/docs/research/RESEARCH_AGENDA.md). Direction: [VISION.md](https://github.com/mmontielpz/kuwaken/blob/main/VISION.md) and [ROADMAP.md](https://github.com/mmontielpz/kuwaken/blob/main/ROADMAP.md).

## Documentation

[Documentation index](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [Quickstart](docs/QUICKSTART.md) · [Architecture](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [Methodology](WORKFLOW.md) · [Delivery executor](docs/DELIVERY_EXECUTOR.md) · [Qualification matrix](QUALIFICATION_MATRIX.md) · [Changelog](https://github.com/mmontielpz/kuwaken/blob/main/CHANGELOG.md)

## Contributing, security and license

Contributions are welcome: read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and the [code of conduct](https://github.com/mmontielpz/kuwaken/blob/main/CODE_OF_CONDUCT.md). A person must stand behind every change, and material AI assistance is disclosed. Report vulnerabilities privately through [SECURITY.md](SECURITY.md). KUWAKEN is released under the [MIT License](LICENSE); cite it with [CITATION.cff](https://github.com/mmontielpz/kuwaken/blob/main/CITATION.cff).
