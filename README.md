<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="website/public/brand/wordmark-geo-on-dark.svg" />
    <img src="website/public/brand/wordmark-geo-on-light.svg" alt="KUWAKEN" width="350" height="80" />
  </picture>
</h1>

**Evidence before acceptance.**

*Deterministic verification for AI-assisted software engineering.*

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)

[**Website**](https://miguelmontiel.com/kuwaken/) · [**Quickstart**](docs/QUICKSTART.md) · [**Architecture**](https://github.com/mmontielpz/kuwaken/blob/main/ARCHITECTURE.md) · [**Methodology**](WORKFLOW.md) · [**Docs**](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md) · [**Qualification**](QUALIFICATION_MATRIX.md) · [**Roadmap**](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md)

</div>

> [!WARNING]
> **`2.0.0a1`, and `main` without the `2.0.0a2` maintenance change, have known high-severity vulnerabilities**
> ([GHSA-5hj5-xmjj-r779](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-5hj5-xmjj-r779), [GHSA-4p2r-qg5r-v8h6](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-4p2r-qg5r-v8h6)). Until `v2.0.0a2` is on the
> [releases page](https://github.com/mmontielpz/kuwaken/releases), it is pending independent review and there is no
> fixed release. On an affected build, stop using `kw worker exec`, `kw mission resume --guided` and delivery, and keep
> every `PATH` entry absolute and outside repositories. [Affected operations and mitigations](SECURITY.md).

## What is KUWAKEN?

An open-source Acceptance Integrity toolkit. You state what an AI-assisted change may touch and which checks must pass, do
the work with your own agent, and run one command that reports `PASS` or `BLOCKED`.

## Why KUWAKEN?

AI coding agents can drift out of scope, edit tests or governance files, or claim completion without evidence. KUWAKEN
compares what changed, and what your checks returned, with what you agreed beforehand. It works with any provider because
it reads Git and exit codes, not the agent.

## See it in action

No agent is needed: you make the edits yourself, in a new disposable directory.

```bash
cd "$(mktemp -d)" && git init -q && mkdir src && echo 'answer = 41' > src/answer.py
git config user.name Example && git config user.email example@example.invalid
git add -A && git commit -qm base

kw mission start --mission-text "make it 42" --allow src/ --check "grep -q 42 src/answer.py"   # type YES
echo 'answer = 42' > src/answer.py
kw check          # PASS
echo notes > NOTES.md
kw check          # BLOCKED: CHANGE_OUTSIDE_GRANT, NOTES.md
kw mission end --outcome ABANDONED   # type YES; ending is not acceptance
```

Mission records are kept under `~/.local/state/kuwaken/`, outside the repository.

## Quickstart

You need Linux, Git and Python 3.9+. On Ubuntu 24.04:

```bash
sudo apt-get install git python3-pip python3-venv python3-setuptools python3-wheel
```

### From a release

Once `v2.0.0a2` is on the releases page, download the wheel and `SHA256SUMS` from it into an empty directory:

```bash
sha256sum --check --ignore-missing SHA256SUMS
uv tool install --offline ./kuwaken-2.0.0a2-py3-none-any.whl
kw --version && kw --help
```

`uv tool uninstall kuwaken` removes it. KUWAKEN is not on PyPI.

### From source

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

## What it verifies

| It reports | It does not establish |
|---|---|
| whether changed paths stay inside the scope you agreed | that the change is correct or secure |
| whether the checks you declared exited successfully | that those checks are sufficient |
| a record of each attempt, with a digest | a signed or tamper-proof record |

`PASS` means no violation was found in what was checked. It is not acceptance. To check a result file without a mission,
use `kw verify --repo . --result FILE`, as in the
[first five minutes example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md).

KUWAKEN does not orchestrate agents, sandbox them or replace an independent human review, and it promises neither correct
software nor better productivity. It is **not a sandbox**: `kw check` runs your commands with your permissions.

## Architecture

```mermaid
flowchart LR
  S["Gate 1: kw mission start<br/>you type YES"] --> W["Your agent works<br/>you start and supervise it"]
  W --> C["kw check<br/>PASS or BLOCKED"]
  C -.->|"you decide to correct"| W
  C --> D["Gate 2: you decide<br/>in Git, outside kw"]
  D --> E["kw mission end<br/>you type YES"]
```

The tool requires your typed confirmation to start a mission and to end it. Gate 2 is your own review and decision;
`2.0.0a2` neither records nor enforces it, and `kw mission accept` refuses. Your agent keeps its own permission prompts.

KUWAKEN is the verification component of a wider intended architecture, in which SHIKI, a separate project, is meant to
handle autonomous execution. This release implements and qualifies no integration with it.
[Responsibilities](https://github.com/mmontielpz/kuwaken/blob/main/docs/PRODUCT.md).

## Benchmarks and limitations

In one paired trial (three tasks, one person, one project) a development build **did not meet its own decision rule**, and
no detection in real work was attributable to KUWAKEN. [What was measured](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md).

| Release | State |
|---|---|
| `2.0.0a2` | Security maintenance pre-release that removes function; published only after independent review |
| `2.0.0a1` | Historical experimental pre-release. **Vulnerable:** two high-severity advisories |
| `2.0.0a3` | Frozen, unpublished candidate |

The project is experimental, in maintenance with no new features, and tested on Linux only. The operations `2.0.0a2`
removes and its known limitations are in the [changelog](https://github.com/mmontielpz/kuwaken/blob/main/CHANGELOG.md).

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

[Product overview](https://github.com/mmontielpz/kuwaken/blob/main/docs/PRODUCT.md) · [Quickstart](docs/QUICKSTART.md) · [Workflow](WORKFLOW.md) · [Result contract](RESULT_CONTRACT.md) · [All documentation](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md)

## Contributing and license

Read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). [Issues](https://github.com/mmontielpz/kuwaken/issues) about first use are especially welcome; financial sponsorship is **not yet enabled**. Released under the [MIT License](LICENSE).
