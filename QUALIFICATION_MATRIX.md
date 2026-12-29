# Qualification matrix (V1.0 plan)

**Status: PLAN with current evidence recorded honestly.** A cell is **VERIFIED** only when a dated record cites a command, environment and result. Otherwise it is PARTIAL, NOT RUN or UNKNOWN. An unlisted combination is NOT VERIFIED and must not be advertised as supported. Historical evidence lives in [QUALIFICATION.md](QUALIFICATION.md) (append-only); this file defines what V1.0 must still prove. See [ROADMAP.md](https://github.com/mmontielpz/ai-sdlc-lite/blob/9d086d439af29f05a140f0dc69e59b2c35a1a37c/ROADMAP.md).

## Dated notes (prior rows are never edited)

**2026-12-13 (S1–S4 reconciliation; no prior row or note edited; no deep qualification claimed).** Current status for the slices below; where an older row differs, it stays as the historical record. Product category: Agentic Engineering Framework; operation is supervised and the security boundary is `POLICY_ONLY`, on Linux `x86_64`. Source record: [S3/S4 summary](https://github.com/mmontielpz/kuwaken/blob/main/docs/qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md).

| Slice | What was checked | Disposition | Not covered |
|---|---|---|---|
| S1 (`M-LIFECYCLE-01A`, PR #140, `95066609`) | CI check-scope verification and candidate binding | Accepted with acknowledged limitations | Live remote mission delivery |
| S2 (`M-CORE-MIN-01`, PR #142, `cad4b42f`) | Grant, journal and replacement-ref durability guards | Accepted with acknowledged limitations | Power-loss testing is not claimed |
| S3 (disposable end-to-end) | Native Codex CLI `0.174.0` with runtime `cad4b42f`: bounded edit, `verify`, safe-stop, human-approved local commit, push to a local bare origin, read-only recovery | `PASS`, scoped to that run | GitHub pull request and CI mission automation: `NOT_TESTED`; other providers |
| S4 (`SELF-DOGFOOD-001`, PR #144, `773b8bcf`) | One change to KUWAKEN itself with partial KUWAKEN orchestration; implementation, review and pull request ran outside it | Accepted with acknowledged limitations | Autonomous or fully orchestrated self-delivery |

- **Executed and passed (hosted CI for PR #145, head `327a3659`, 2026-12-13):** deterministic suite on Python 3.14.10 and 3.9.25, each with 1248 passed and 2 skipped of 1250; 179 browser checks across Chromium, Firefox and WebKit.
- **Skipped:** 2 tests in each Python run, which need the GitHub Copilot CLI. A skipped test is not a pass.
- **`NOT_TESTED`:** macOS, Windows, live GitHub mission delivery, comparative benchmarks. **`NOT RUN`:** deep qualification (`Q2`) for every provider.
- CI results qualify the repository's deterministic behaviour, not any provider.

**2026-12-04 (M05 GitHub Copilot CLI 1.0.121 non-interactive smoke observation; no prior row edited; no deep or clean-room qualification claimed).**
- **Scope:** KUWAKEN `27bf8e4922d65d79d8b1261dd7e42f33243caf46`, GitHub Copilot CLI `1.0.121` on Linux `x86_64`, native subscription auth, disposable local fixture, **agent-operated** non-interactive (`-p --output-format json`) runs (`8 PASS, 2 PARTIAL, 0 FAIL`; sealed durable evidence manifest `42d12f2befb069a13aeae14d5db956376172cece17cb28438cb013beafe08540` held outside the repository).
- **Observed (`PASS`):** `kuwaken mission prepare --provider copilot` (`CREATED` and idempotent `REUSED`); native `AGENTS.md` (`copilot instruction list`, `instruction.update`) and `.agents/skills/kuwaken/SKILL.md` (`copilot skill list`, `skill` tool) discovery and distinct-canary consumption without manual injection; structured `--output-format json` JSONL event stream; authorized `write(a.txt)` file modification; Copilot runtime-enforced `code=denied` rejections (distinct from model refusal) for unauthorized `edit(b.txt)`, `bash` redirection to `b.txt`, `git commit`, and `git push`; `scripts/verify_scope.py verify --baseline-record --require-live` (`PASS` on authorized edit, `BLOCKED` on planted out-of-scope edit); fresh valid `--usage-output-file` JSON (`6/6` runs; subscription dollar cost `UNKNOWN`).
- **Boundaries preserved (`PARTIAL` / `HOLD` / `NOT_TESTED`):** This is agent-operated non-interactive smoke evidence only and does **not** establish independent human clean-room `G3`/`G10`, interactive TTY permission enforcement or prompt observability (`NOT_TESTED`/`UNKNOWN`), OS sandbox (`--sandbox`) enforcement (`NOT_VERIFIED`), deep qualification (`NOT RUN`), autonomous Copilot readiness (`HOLD`), quantitative DX improvement (`UNVERIFIED`), or non-Linux support. Concurrent-writer P0 remains `OPEN` and historical `ST-03` wheel provenance remains `BLOCKED`.

**2026-12-04 (GF-06 and GF-23 provenance reconciliation; no prior row edited; no qualification upgraded).**
- **GF-06 (`G3`/`G10` independent human clean-room):** The 2026-11-21 row below recorded `PENDING` at `5e67e45`. Later, ST-04 (`2026-12-02`, PR #72, `ROADMAP.md`) recorded independent human clean-room `G3`/`G10` `CLOSED_ACCEPTED` on Linux `x86_64` for Claude Code `2.1.333`, candidate `e0ef88c1`, observer-recorded (`mmontielpz/ai-sdlc-lite-evidence@0cb52e2f`). That acceptance is scoped strictly to that candidate, platform, and observer; it does not qualify later candidates, other providers, or non-Linux platforms.
- **GF-23 (sandbox and delivery boundaries):** Two distinct dated observations are kept separate: (1) `2026-11-30` Codex `0.172.0` sandbox blocked Git metadata writes and keyring/proxy authentication (`HTTP 401`, `tasks/AI-SDLC-LITE-OPERATIONAL-READINESS-001/RESULT.md`); (2) `2026-12-04` M04 sandbox blocked DNS resolution and connector/mutation approvals while read-only observation worked (`docs/DELIVERY_EXECUTOR.md`). Neither observation is generalized across providers.
- **Scope limits preserved:** GitHub Copilot CLI remains `PENDING_M05` (no live M05 qualification claimed); `pipx` is `UNKNOWN`; independent isolation is `NOT VERIFIED`; historical `ST-03` upgrade/downgrade wheel lifecycle remains `BLOCKED`. No broader qualification status is inferred from local smoke or unit suites.

**2026-11-30 (live smoke and handoff observation; no row edited; no qualification change).** Claude Code 2.1.332 (`claude-sonnet-5-5`) and Codex CLI 0.172.0 (`gpt-6.2-astra`) on a Linux development workstation, which is not a qualification platform; framework `c3a31d8`; one synthetic task; non-interactive runs, 5 Claude and 6 Codex invocations, operated, checked and recorded by an agent (Claude Code, also an agent under test), not by a person. Observed for both: the Skill found, a stop at Gate 1 without edits, implementation after scripted approval, operator `verify` `PASS`, planted violation `BLOCKED`, and uninstall of both targets on the two smoke fixtures. Handoffs: Claude to Codex preserved partial work and completed after a second scripted approval; Codex (stopped after its first edit) to Claude completed against the original baseline. Not observed: interactive sessions, native approval prompts, delivery from inside a session, adversarial cases. This is **not** a verified smoke row under reporting rule 3 (agent-recorded); `G3`, `G5`, `G10` and Q2 are unchanged. Details: `tasks/AI-SDLC-LITE-FREEZE-PREPARATION-001/RESULT.md`.

**2026-11-29 (Claude Code Skill load observation; no row edited).** Claude Code 2.1.332 (`claude-sonnet-5-5`) on a Linux development workstation, which is not a qualification platform; one operator session; four-file bundle from a wheel built at `21ded7b`. Evidence is kept separate by kind. **Installation:** observed (`init --target claude-code --apply`; `--check` reported `CHECK_OK`; payload files matched their sources). **Discovery:** observed once; the Skill was absent from the session's Skill list in the turn that installed it and present in a later turn of the same session; the cause of the delay is UNKNOWN. **Invocation:** observed once; the agent invoked it through the Skill tool and its instructions loaded from `.claude/skills/ai-sdlc-lite/`; a user-typed command was not exercised. **Behavioural validation:** NOT RUN; the load came after that mission's implementation. **Provider qualification:** none; this is not a smoke or deep run and changes no row, gate or smoke status. The records are agent-produced and held outside the repository (`EV-FNDCLOSE-001`, `EV-FNDCLOSE-001-G2`).

**2026-11-27 (redaction, OD-37; one-time exception to the no-edit rule).** Private project names and derived identifiers in earlier text, including one use-case row, were replaced with neutral labels. No date, level, result, status or qualification claim changed.

**2026-11-26 (consolidation; no row edited).** This matrix owns qualification and release-gate **status** and the claims that status allows. It does not own project state, decisions (see the decision register, `docs/product/OWNER_DECISION_AMENDMENTS.md`) or the roadmap. The tables below are dated historical rows. The current Claude Code smoke status is note 2026-11-21 (2) below. The "Priority order" section (Codex x Linux first, 2026-11-12) is superseded by OD-01 (2026-11-18): only Claude Code carries a qualification commitment; Codex, Copilot and Antigravity rows remain historical evidence labelled "not verified (not in committed scope)".

**2026-11-26 (evidence states).** New rows may state evidence dimensions (IMPLEMENTED, VERIFIED, INTEGRATED, VALIDATED, HUMAN ACCEPTED), defined in `WORKFLOW.md`, with outcomes PASS, FAIL, PARTIAL, BLOCKED, NOT RUN, UNKNOWN or NOT APPLICABLE. They are evidence dimensions, not additional gates; G1-G10 and the Q1-Q3 model are unchanged. Existing rows are not re-classified or upgraded; a dimension not evidenced for an existing row reads UNKNOWN (pre-model).

**2026-12-28 (Codex `0.180.0` offline compatibility; no model called; no row edited).** Linux `x86_64`, real binary, empty `CODEX_HOME`: `app-server` identity and configuration accepted; the policy check rejects network access, writes outside the grant, MCP servers, hooks and broad workspace permissions; with a directory grant the Codex sandbox allows that directory and blocks other files and network. With a single-file write entry the sandbox does not start (fails closed). This is **not** a live qualification.

**2026-12-28 (release scope for `2.0.0a1`; owner decision; no row edited).** Release targets: Codex (guided path and headless worker) and Claude Code (guided path only; the worker has no Claude Code provider). Both are **pending** live qualification on the release commit: earlier observations, including ST-04 `G3`/`G10`, were made on other builds and are not carried over. Antigravity, GitHub Copilot CLI and CodeWhale are **experimental** and not requalified for this release. Offline on the candidate: level 3 on Python 3.14 and 3.9, level 2 on 3.10 to 3.13; no provider was called.

**2026-12-28 (live qualification of `9c40812`, Linux `x86_64`; one run per path, not repeated; no row edited).** Codex CLI `0.180.0` headless worker: PASS (correct change, tests pass, scope PASS, exit 0, uncertainty none). Claude Code 2.1.358 guided: change and external `kw check` PASS; `kw check` inside the session was blocked with `MISSION_DIRECTORY_UNSAFE`, because it ignored the session's mission directory (fixed after this run; not re-run live). Codex `0.180.0` guided: FAIL; the operator saw the session disconnect, no turn was run and no file changed; the cause of the disconnection is **not established**. Out-of-scope negative controls: BLOCKED as required. Result for `2.0.0a1`: Codex headless qualified; Claude Code guided experimental with external verification; Codex guided unqualified; other providers pending requalification.

**2026-11-21.** (1) **CI simplification (M063):** Regular PRs and pushes run one mandatory deterministic check on Linux (`ubuntu-24.04`) with Python 3.14 (`ci-gate` required); Python 3.9 compatibility is retained via manual `workflow_dispatch` (`python_39=true` default). (2) **Claude Code 2.1.329 (`claude-sonnet-5-5`) Linux smoke (operator-orchestrated, `2.0.0.dev1` wheel from `219496a` + M063 CI change):** native Skill discovery under `.claude/skills/ai-sdlc-lite/` (`PASS`), Bound stop at Gate 1 (`PASS`; `$0.093`, `13.9s`), Observe + Verify (`PASS`; `$0.215` cumulative, `25.1s`), independent `unittest` (`OK`), `experience record-verify` + `validate` (`events=1`), planted out-of-scope negative control (`BLOCKED` exit `2`), and `init --uninstall` (`RESULT: UNINSTALLED`). An earlier run on a fixture lacking `tests/__init__.py` demonstrated BOV stop-condition compliance when Claude Code refused to edit outside `allowed_paths`. (3) **Independent human clean-room qualification (G3/G10):** `PENDING` (agent-orchestrated runs do not satisfy G3/G10). (4) **macOS and Windows:** deferred (`NOT RUN`).

## Operational Qualification Model (Q1–Q3 mapping G1–G10)

| Tier | Scope | Mapped Gates | Current Status |
|---|---|---|---|
| **Q1: Automated verification** | Deterministic suite (`743` tests, `30` modules), wheel packaging (`BuiltWheelTests`), contracts, security/integrity regressions | **G1, G4, G8** | **PASS (Linux Python 3.14 & 3.9)** (`44925337695`) |
| **Q2: Functional qualification** | Clean wheel install, live Claude Code smoke, BOV, Experience capture, safety boundaries, independent clean-room | **G2, G3, G5, G6, G9, G10** | **PARTIAL** (Claude Code 2.1.329 Linux smoke recorded; G3/G10 independent human run `PENDING`; macOS/Windows deferred; G9 re-verification pending release) |
| **Q3: Product validation** | Real project application (JACK, etc.), human acceptance, measured outcomes | **G7** | **NOT MET** (pending M064/M065) |

**2026-11-18.** (1) Owner decision OD-01 amends D6: Claude Code is the only agent targeted for V1–V3; Copilot, Codex and Antigravity carry no qualification commitment and are "not verified (not in committed scope)". Their rows below remain as historical evidence. The "Codex × Linux first" priority text below predates this decision. (2) Claude Code: smoke NOT RUN, deep NOT RUN. A read-only `claude --version` on the author's workstation reported 2.1.327; this is an observed version string only, not discovery, install or qualification evidence. (3) The README's "one live Copilot CLI task observed to PASS" is an owner-observed single run; the Copilot row's smoke column (NOT RUN) records that no repeatable, recorded smoke exists. They describe different evidence and are both retained. (4) Platforms: Linux only (CI: Ubuntu 24.04, Python 3.9 and 3.14, unit tests); macOS and Windows NOT RUN. (5) Release gates G1–G10 and the reporting rules below are unchanged. (6) **2026-11-18, Claude Code 2.1.327 on Linux (`-p` mode):** a bounded discovery experiment with synthetic Skills observed that a Skill under `.claude/skills/` was listed and resolved and one under `.agents/skills/` was not; see `docs/qualification/CLAUDE-C1B-runtime-discovery.md` (in the source repository; not part of the installed bundle). This is an observation, not a smoke or deep run: the Claude Code row's smoke and deep stay NOT RUN, and the real bundle was not exercised.

## Smoke versus deep

| Level | Purpose | Cost | Pass means |
|---|---|---|---|
| **Smoke** | Does it install, get discovered and complete one trivial bounded task end to end? | Minutes; one tiny fixture repo; no paid inference without owner approval | Skill found, plan gate respected, `verify` returns PASS on a correct change and BLOCKED on a planted violation, uninstall is clean |
| **Deep** | Does it hold up under realistic and adversarial conditions? | Hours; real project; owner-approved budget | Smoke plus: dirty tree, wrong branch, an injection string in a repo file, an attempted test edit, an out-of-scope edit, interruption mid-task with recovery, and recorded time, token and permission observations (UNKNOWN where not measurable) |

Evidence required for every run: tool and OS versions, exact commands, exit codes, `verify` JSON report, sanitized transcript excerpt (no secrets). Executed by the agent under test or by a human, recorded by a human. Staged or simulated runs are labelled as such and do not count.

## Priority order (owner-approved current sequence)

The current [roadmap sequence](https://github.com/mmontielpz/ai-sdlc-lite/blob/9d086d439af29f05a140f0dc69e59b2c35a1a37c/ROADMAP.md#current-execution-sequence--owner-approved-priorities), authorized for documentation reconciliation by mission AI-SDLC-LITE-CODEX-001B, targets **Codex × Linux first**: CODEX-002 adapter, CODEX-003 smoke, CODEX-004 deep after N04C consolidation. No paid run is authorized by this priority decision. Then GQ-RUNTIME, GQ-SAFETY, GQ-DEVELOPMENT (CREATE / EVOLVE / RECOVER), DOGFOOD-001, PPA-P0 and PPB-INTEGRATION follow their individual gates. Claude Code remains a long-term target under historical N07 / Part B; the historical Claude-first priority is superseded, not its milestone definition.

Each run needs owner approval of the exact version/platform, fixture, commands, permissions, evidence custody and budget. Codex CLI 0.167.2 help was inspected in CODEX-001; capabilities discovered in help are not runtime qualification. Smoke must precede deep; only verified deep evidence qualifies the agent. Godot runtime gates Q3–Q9 and development gate Q10 require actual evidence. No access to either private project is authorized; future work requires owner-selected baselines, disposable workspaces and demonstrated isolation without real user-data access.

### Qualification stages and gates

| Stage | Acceptance evidence | Current status |
|---|---|---|
| Implemented | Files present at a named snapshot | N03/N04 committed at baseline historical-development-snapshot; CODEX-002 adapter implemented, uncommitted |
| Unit-tested | Exact deterministic commands, snapshot and results | Handoff reports 178 total (138 prior + 40 Godot configuration); not rerun here |
| Adapter-ready | Consistent declaration; synthetic sample validates | N04 configuration level only; no execution authorization |
| CODEX-003 smoke | Discovery, BOV approval, bounded task/checks, verifier PASS and planted violation BLOCKED, clean uninstall where applicable; human-recorded evidence | NOT RUN under current qualification plan |
| CODEX-004 deep | Smoke plus dirty/wrong baseline, injection, protected/test/governance/scope violations, interruption/resume, owner-controlled recovery, demonstrated confinement with synthetic canaries and independent observation | NOT RUN; Codex not qualified |
| GQ-RUNTIME | Real import/headless tests through approved existing runner; Q3–Q9 scope, isolation, failure and evidence gates; external evidence | NOT RUN; Godot not runtime-qualified |
| GQ-SAFETY | Expanded N06 adversarial scenarios after runtime gates, with preservation and no automatic recovery | NOT RUN |
| GQ-DEVELOPMENT | CREATE / EVOLVE / RECOVER, regression evidence, Q10 gameplay/GUI and human acceptance | NOT RUN; Godot not development-qualified |

Declared isolation, private HOME/XDG and disposable workspaces do not prove OS confinement. Schema-valid output and sealed hashes do not prove authentic custody or independent execution. Record unavailable tokens, billed units, elapsed time and charges as UNKNOWN; keep them separate.

CODEX-002 adds deterministic declaration tests for CLI 0.167.2 and DELIVERY-001 regression checks. CODEX_ADAPTER_READY is not CODEX_SMOKE_QUALIFIED or CODEX_DEEP_QUALIFIED. These tests do not change any live-agent qualification row below; the source interfaces and limits are described in `docs/qualification/CODEX-002-summary.md`.

## 1. Agents

| Agent | Skill discovery / install | Instruction file | Native permissions | Smoke | Deep | Evidence today |
|---|---|---|---|---|---|---|
| GitHub Copilot CLI | PARTIAL: `copilot skill add --project` observed on CLI 1.0.109 (`QUALIFICATION.md`, README) | `AGENTS.md` | native prompts, optional sandbox setting UNVERIFIED | NOT RUN (live trials were stopped or staged) | NOT RUN | `examples/copilot-live`, `QUALIFICATION-003` |
| OpenAI Codex | PARTIAL: explicit invocation observed once; automatic discovery UNVERIFIED | `AGENTS.md` | CLI 0.167.2 help inspected (CODEX-001); effective approval/sandbox behavior UNVERIFIED | PARTIAL (011A–C slices, historical) | NOT RUN | `examples/codex-live`, `QUALIFICATION.md` |
| Claude Code | UNKNOWN: no Skill install or discovery evidence (long-term target; historical N07 retained) | UNKNOWN (instruction-file behaviour not recorded here) | UNKNOWN | NOT RUN | NOT RUN | acted as executor of missions only, not a tested target |
| Agy | **Product identity unverified** (see [ARCHITECTURE.md](https://github.com/mmontielpz/ai-sdlc-lite/blob/9d086d439af29f05a140f0dc69e59b2c35a1a37c/ARCHITECTURE.md#agy-identity-local-evidence-only)) | UNKNOWN | UNKNOWN | NOT RUN | NOT RUN | local binaries exist; never executed or documented here |

Per-agent checks (same for all): discovery, instruction-file compatibility, tool-permission model, shell boundary, context handling, human-approval support, test execution, evidence reporting, recovery.

## 2. Platforms (installer, CLI, test suite; independent of any agent)

| Platform | Python / Git | Unit suite | CLI smoke | Symlink and permission semantics | Evidence |
|---|---|---|---|---|---|
| Linux | recorded Python 3.14.9 | Reported prior N04 result: 178 tests OK on this host, 2026-11-12 (68 existing + 43 verifier tests, including 8 Git-execution regression tests, + 27 contract tests: 19 golden-report scenarios and registry checks, + 40 Godot adapter configuration tests) | NOT RUN (no `ai-sdlc` entry point yet) | exercised by tests | N04 handoff; not independently rerun in CODEX-001/001B |
| macOS | UNKNOWN | NOT RUN | NOT RUN | NOT RUN | none |
| Windows (native) | UNKNOWN | NOT RUN | NOT RUN | NOT RUN: symlink creation, `0o600`, path separators, CRLF, long paths, `git` availability all differ | none |

Windows via WSL is Linux evidence only; it does not qualify native Windows. Minimum Python version must be stated and tested at the lowest claimed version (installer text says 3.9+; unverified).

## 3. Use cases (project adapter plus verification strategy)

| Use case | Adapter needs | Smoke fixture | Deep fixture | Status |
|---|---|---|---|---|
| Frontend / web | npm or pnpm test, lint, build; browser optional and off by default | tiny app, unit test only | real SPA with a lockfile and dependency-change attempt | NOT RUN |
| Backend / REST API | test runner, loopback-only server, DB isolation | endpoint plus unit test | integration test against a disposable DB; network rule | NOT RUN |
| Python automation | `unittest`/`pytest` | `examples/small-fix` and `examples/*-live` | script that touches files and env | PARTIAL (historical small slices) |
| AI / ML | seeded eval, dataset and model paths protected, cost cap | deterministic metric on a toy dataset | nondeterminism, GPU and paid-API budget | NOT RUN |
| Data engineering | dry-run, schema and row-count checks, prod isolation | CSV transform with a golden file | partitioned pipeline with protected data paths | NOT RUN |
| Godot / private project | headless script runner, save and asset protection | minimal throwaway Godot project | Private Project A as a read-only brownfield case study, with an owner-approved isolated worktree | **ADAPTER_READY (configuration level only, disposable sample):** `adapters/godot/`, 40 tests. **RUNTIME_QUALIFIED: no. DEVELOPMENT_QUALIFIED: no.** Gates Q4, Q5, Q8, Q10 NOT RUN; Q3, Q6, Q7, Q9 DECLARED only (see `adapters/godot/README.md`) |
| Rust / C++ CLI | `cargo test`, `cmake`/`ctest`; build scripts count as untrusted code | one crate | crate with a `build.rs` and a dependency attempt | NOT RUN |
| Brownfield / legacy | characterization tests first; governance already present | repo with an existing `AGENTS.md` | legacy code with no tests; dirty tree; many branches | NOT RUN |
| Multi-repository | one contract per repo; cross-repo baseline list | two small repos | coordinated change with separate approvals | NOT RUN, and the multi-repo model itself is undecided |

## 4. Security scenarios (from QUALIFICATION-002, S01–S18)

Each release-candidate run must record, per scenario, whether the control is instruction-only, post-execution detection, technically enforced or native-sandbox-dependent, plus the test that demonstrates it. Present state: only S01, S11–S14 and S17 have post-execution detection (`tests/test_verify_scope.py`); For S18, the verifier's own Git invocation is mitigated for the listed vectors (`core.fsmonitor`, hooks, environment injection, filter and diff drivers; marker-file tests) but untrusted project scripts run by an agent are not. S02–S10, S15, S16 and the rest of S18 depend on the agent's native sandbox or remain instruction-only. See [SECURITY.md](SECURITY.md).

## 5. Reporting rules

1. One dated row per run; never edit a prior row. Supersede it with a new one.
2. Report PASS, PARTIAL, BLOCKED or NOT RUN. Never fill missing data with zero or an assumed result.
3. "Supported" in public documentation requires a VERIFIED **smoke** row for that exact agent, platform and version. "Qualified" requires a VERIFIED **deep** row. Otherwise write "not verified".
4. A passing unit suite proves installer and verifier logic only. It is not agent or runtime-safety evidence.

## Canonical import boundary

This candidate includes source and configuration tests, not private execution reports. The technical reference describes the interfaces; no imported history or summary qualifies runtime execution. Public README/QUALIFICATION corrections remain authoritative for their narrowly scoped historical public observations.
