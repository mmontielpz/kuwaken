<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="website/public/brand/wordmark-geo-on-dark.svg" />
    <img src="website/public/brand/wordmark-geo-on-light.svg" alt="KUWAKEN" width="350" height="80" />
  </picture>
</h1>

**Evidence before acceptance.**

*An open-source Acceptance Integrity toolkit for AI-assisted software engineering.*

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)

[**Website**](https://miguelmontiel.com/kuwaken/) · [**Quickstart**](docs/QUICKSTART.md) · [**Architecture**](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [**Methodology**](WORKFLOW.md) · [**Docs**](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [**Qualification**](QUALIFICATION_MATRIX.md) · [**Roadmap**](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md)

</div>

Agree what an AI-assisted change may touch and which checks must pass. Do the work with your own agent. Then run one command that reports what happened.

It checks what a change was allowed to touch and whether the declared checks passed. It does not make the change, contain the agent or accept the result for you. [Product overview](https://github.com/mmontielpz/kuwaken/blob/main/docs/PRODUCT.md): positioning, use cases, releases, limits and results.

> [!WARNING]
> **`2.0.0a1`, and builds of `main` made before the `2.0.0a2` maintenance change, have known security vulnerabilities.** `2.0.0a2` removes the affected operations. Unless `v2.0.0a2` is listed on the [releases page](https://github.com/mmontielpz/kuwaken/releases), there is no fixed release.
>
> | Affected operation | Risk |
> |---|---|
> | `kw worker exec` (confirmed with Codex), `kw mission resume --guided` (possible, depending on the permission profile) | The agent can read your credential files ([GHSA-5hj5-xmjj-r779](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-5hj5-xmjj-r779)) |
> | `kw doctor preflight --delivery` (confirmed), mission delivery push and remote checks (same code) | The checkout's Git settings can expose your GitHub credential to another server ([GHSA-4p2r-qg5r-v8h6](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-4p2r-qg5r-v8h6)) |
> | `kw doctor`, `kw doctor preflight`, `kw mission status`, `kw baseline` | With a relative `PATH` entry or one inside the checkout, a program from the repository can run (same advisory) |
>
> **Do now:** stop using `kw worker exec`, `kw mission resume --guided` and delivery. Keep every `PATH` entry absolute and outside repositories while using `kw` (an activated virtual environment inside a project counts as inside). Commands and versions not listed here were not all tested. Read both advisories for limits and for when to rotate credentials.

## Release status

| Release | State |
|---|---|
| `2.0.0a1` | Published pre-release, also on `main`. **Vulnerable:** two high-severity advisories |
| `2.0.0a2` | Security maintenance release, published only after independent review: if it is not on the releases page, it is not released |
| `2.0.0a3` | Reduced core in private development. Not released and not qualified |

New capabilities are frozen. The project is in maintenance: security and integrity fixes, compatibility and corrections.

In one paired trial (three tasks, one person, one project) a reduced development build **did not meet its own decision
rule**, and no detection in real work was attributable to KUWAKEN. See [benchmarks](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md).

## Why KUWAKEN?

AI coding agents can drift out of scope, silently edit tests or governance files, or claim completion without verifiable evidence.

- **Keep your agent.** Your coding CLI, editor and subscription stay as they are.
- **Set the limits.** Agree what may change before any edit starts.
- **Check the result.** An offline verifier compares Git changes and test results with that agreement.
- **You decide.** Nothing is accepted until you accept it.

KUWAKEN is Experimental Alpha (`2.0.0a2`), tested on Linux only, and not on PyPI. It detects problems after the work is done. It is **not a sandbox**.

> **2.0.0a2 is a security maintenance release that removes function.** `kw worker exec`, `kw mission resume`,
> `kw mission accept`, `kw mission reconcile`, `kw doctor preflight --delivery`, native authenticated delivery and
> `kw codex` implement mode refuse. Text elsewhere that describes them applies to earlier builds. See the
> changelog in the source repository, including its known limitations.

## Quick Start

You need Git and Python 3.9+. On Ubuntu 24.04:

```bash
sudo apt-get install git python3-pip python3-venv python3-setuptools python3-wheel
```

### Install

This clones KUWAKEN itself into `kuwaken-source`. It builds the newest commit on `main`, which changes only through pull requests that pass [CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml?query=branch%3Amain). That check is not a release or a security review, so read what you build. To build another commit, set `REVISION` to its SHA.

```bash
git clone https://github.com/mmontielpz/kuwaken.git kuwaken-source
cd kuwaken-source
REVISION=$(git rev-parse origin/main)
git log -1 --stat "$REVISION"
git checkout --detach "$REVISION"
umask 022
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python3 -m pip wheel --no-build-isolation --no-deps -w dist .
uv tool install --offline dist/kuwaken-*.whl &&
  kw doctor
```

`uv tool` keeps KUWAKEN in an environment of its own and stops if another program owns `kw`. Without `uv`, use `pip` in a new virtual environment that holds nothing else, as in [Quickstart, Install](docs/QUICKSTART.md#1-install): `pip` replaces another program's `bin/kw` without asking.

### A task end to end

Now move to **your own project**, not the KUWAKEN source. It must be a Git repository with at least one commit.

```bash
cd /path/to/your-project
EVIDENCE=$(mktemp -d)   # keep records outside your project
kw init
kw baseline --repo . --out "$EVIDENCE/baseline.json"
```

Agree the scope and checks, let your agent work, and run the checks. Then:

```bash
kw result-template --repo . --out "$EVIDENCE/result.json" --baseline-record "$EVIDENCE/baseline.json"
```

Fill in `result.json` (task, allowed paths, checks you observed, your claimed status), then verify:

```bash
kw verify --repo . --result "$EVIDENCE/result.json" --baseline-record "$EVIDENCE/baseline.json" --format summary
```

`PASS` means no violation was found in what you supplied. `PARTIAL` means something is unproven. `BLOCKED` means a rule was broken. The [Quickstart](docs/QUICKSTART.md) covers hash pinned installs, `uv`, upgrades and rollback.

## How it works

```mermaid
flowchart LR
  B["Bound<br/>Gate 1: scope, exclusions, checks"] --> O["Observe<br/>your agent edits within scope"]
  O --> V["Verify<br/>PASS, PARTIAL or BLOCKED"]
  V --> A["Accept<br/>Gate 2: one exact SHA"]
  V -.->|"bounded correction"| O
```

## See it work

From the [first five minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md): a report claims success, but it does not match what changed.

```text
Status: BLOCKED (computed: BLOCKED, claimed: PASS)
  - [BLOCKED] out_of_scope_modification: src/greeter.py
  - [BLOCKED] false_pass: contract claims PASS but verification computed BLOCKED
```

## Limits

KUWAKEN is experimental, supervised and `POLICY_ONLY`: it records decisions and checks evidence, and does not sandbox your agent. `kw verify` alone judges the change against the paths listed in the result file, which the worker can write. For a mission, run `kw verify --mission DIR` before you accept: it takes the scope from the grant. [What `verify` does not check](docs/QUICKSTART.md#what-verify-does-not-check).

## Compatibility and qualification

| Provider | Status for `2.0.0a2` | Headless worker |
|---|---|---|
| OpenAI Codex | `kw codex --mode observe` only; its read-only policy does not limit what the session can read | Disabled |
| Claude Code, guided only (`kw claude`, `kw mission start`) | **Experimental**: verify with `kw check --mission` from your own shell | None |
| Google Antigravity | Experimental; not requalified for this release | None |
| GitHub Copilot CLI | Experimental; not requalified for this release | Disabled |
| CodeWhale | Worker only | Disabled |

Claude Code, OpenAI Codex, Google Antigravity and GitHub Copilot CLI have each had a minimum live observation on Linux, on earlier builds. That is not full support: deep qualification has not been run for any of them, and no benchmark has been run on agent quality or productivity ([what has been measured](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md)). The [qualification matrix](QUALIFICATION_MATRIX.md) records versions, scope and holds.

## Documentation

[Quickstart](docs/QUICKSTART.md) · [Workflow](WORKFLOW.md) · [Result contract](RESULT_CONTRACT.md) · [Delivery](docs/DELIVERY_EXECUTOR.md) · [Benchmarks](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md) · [All documentation](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md)

## Contributing and license

Read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). [Issues](https://github.com/mmontielpz/kuwaken/issues) about first use are especially welcome; financial sponsorship is **not yet enabled**. Released under the [MIT License](LICENSE).
