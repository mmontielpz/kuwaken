<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="website/public/brand/wordmark-geo-on-dark.svg" />
    <img src="website/public/brand/wordmark-geo-on-light.svg" alt="KUWAKEN" width="350" height="80" />
  </picture>
</h1>

**Evidence before acceptance.** Your coding agent says it is done; KUWAKEN shows what actually changed and whether your
checks passed. Deterministic verification for AI-assisted software engineering.

[![CI](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mmontielpz/kuwaken/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://github.com/mmontielpz/kuwaken/blob/main/pyproject.toml)
![Status: experimental](https://img.shields.io/badge/status-experimental-orange)

[**Website**](https://miguelmontiel.com/kuwaken/) · [**Quickstart**](docs/QUICKSTART.md) · [**Workflow**](WORKFLOW.md) · [**Docs**](https://github.com/mmontielpz/kuwaken/blob/main/docs/README.md)

</div>

> [!WARNING]
> `2.0.0a1` and builds of `main` from before `2.0.0a2` are vulnerable: use [`v2.0.0a2`](https://github.com/mmontielpz/kuwaken/releases/tag/v2.0.0a2) or later. [Security details](#security).

```mermaid
flowchart LR
  S["Start<br/>you type YES"] --> W["Your agent works<br/>not sandboxed"] --> C["kw check<br/>PASS or BLOCKED"] --> D["Gate 2<br/>you decide"] --> E["Close<br/>you type YES"]
  C -.->|correct| W
```

## Quickstart

Linux, Git, Python 3.9+.

**1. Install** from the [`v2.0.0a2` release](https://github.com/mmontielpz/kuwaken/releases/tag/v2.0.0a2)

```bash
uv tool install https://github.com/mmontielpz/kuwaken/releases/download/v2.0.0a2/kuwaken-2.0.0a2-py3-none-any.whl
kw --version
```

<details><summary>With pip instead</summary>

```bash
python3 -m venv ~/.venvs/kuwaken
~/.venvs/kuwaken/bin/pip install https://github.com/mmontielpz/kuwaken/releases/download/v2.0.0a2/kuwaken-2.0.0a2-py3-none-any.whl
~/.venvs/kuwaken/bin/kw --version
```

</details>

**2. Watch a change pass, then fail** (no agent needed)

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

**3. Use it on your work:** start a mission with your own `--allow` paths and `--check` commands, let your agent work, run
`kw check`, then decide. [Full quickstart](docs/QUICKSTART.md), including checksums and building from source.

## What you get

- **Define scope:** which paths may change and which checks must pass.
- **Verify changes:** `kw check` compares Git changes and exit codes with that scope. Fixed rules, `PASS` or `BLOCKED`.
- **Inspect evidence:** a local record of each attempt, with a digest.
- **Any agent:** it reads Git and exit codes, not the model. To check a result file without a mission, use
  `kw verify --repo . --result FILE` ([example](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md)).

## Security

**`2.0.0a1`, and builds of `main` from before `2.0.0a2`, have known high-severity vulnerabilities**
([GHSA-5hj5-xmjj-r779](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-5hj5-xmjj-r779),
[GHSA-4p2r-qg5r-v8h6](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-4p2r-qg5r-v8h6)). [`v2.0.0a2`](https://github.com/mmontielpz/kuwaken/releases/tag/v2.0.0a2) removes the affected operations. On an older build,
stop using `kw worker exec`, `kw mission resume --guided` and delivery, and keep every `PATH` entry absolute and outside
repositories. [Affected operations and mitigations](SECURITY.md).

KUWAKEN is **not a sandbox**: `kw check` runs your commands with your permissions. `PASS` is not acceptance, correctness
or security, and records are unsigned. The tool requires `YES` to start and end a mission; `kw mission accept` refuses.

## Status

Experimental, in maintenance, tested on Linux only, not on PyPI. In one paired trial a development build **did not meet
its own decision rule** ([benchmarks](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md)).

## Compatibility and qualification

<details><summary>Agent compatibility for 2.0.0a2</summary>

| Provider | Status for `2.0.0a2` | Headless worker |
|---|---|---|
| OpenAI Codex | `kw codex --mode observe` only; its read-only policy does not limit what the session can read | Disabled |
| Claude Code, guided only (`kw claude`, `kw mission start`) | **Experimental**: verify with `kw check --mission` from your own shell | None |
| Google Antigravity | Experimental; not requalified for this release | None |
| GitHub Copilot CLI | Experimental; not requalified for this release | Disabled |
| CodeWhale | Worker only | Disabled |

Claude Code, OpenAI Codex, Google Antigravity and GitHub Copilot CLI have each had a minimum live observation on Linux, on earlier builds. That is not full support: deep qualification has not been run for any of them, and no benchmark has been run on agent quality or productivity ([what has been measured](https://github.com/mmontielpz/kuwaken/blob/main/docs/BENCHMARKS.md)). The [qualification matrix](QUALIFICATION_MATRIX.md) records versions, scope and holds.

</details>

## Contributing and license

Read [CONTRIBUTING.md](https://github.com/mmontielpz/kuwaken/blob/main/CONTRIBUTING.md) and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). [Issues](https://github.com/mmontielpz/kuwaken/issues) about first use are especially welcome; financial sponsorship is **not yet enabled**. Released under the [MIT License](LICENSE).
