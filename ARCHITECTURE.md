# Architecture

> Current positioning and release state: [product overview](docs/PRODUCT.md).

This page describes what exists in this repository today and marks everything else as planned. It is a map, not a specification: each diagram element names its source in the [evidence map](#evidence-map), and the contracts it points to stay canonical.

KUWAKEN is an experimental alpha (`2.0.0a2`). This maintenance release disables the headless worker, mission resume, authenticated delivery and Codex implement mode that parts of this document describe. It is a Python 3.9+ standard-library CLI plus an Agent Skill. It makes no direct model API calls. In guided missions it launches your own native Codex or Copilot CLI, which talks to its provider; in every other workflow your native agent does the editing.

## The engineering workflow

1. **Define the mission:** what may change and which checks must pass. You approve it.
2. **Work with your agent** in your own tools.
3. **Pass one quality gate:** `kw check` runs the checks and compares the Git changes with what you approved.

The gate is local and after the fact. It is not CI, a code review or a sandbox. The proposed
[reduced core](https://github.com/mmontielpz/kuwaken/blob/main/docs/PUBLIC_ROADMAP.md) keeps only this path; the diagrams below describe `2.0.0a1`.

## Legend

Every KUWAKEN-owned node in the diagrams carries one of four maturity classes. Colour is secondary: the class is stated in words wherever it matters.

| Class | Meaning | Style |
|---|---|---|
| **Implemented** | Code exists and deterministic tests run in CI. This is not live qualification. | solid, blue |
| **Observed live** | Scoped, dated live evidence is recorded in the [qualification matrix](QUALIFICATION_MATRIX.md): here, the manual path on a shared fixture at an earlier baseline. It is not general qualification. | solid, green |
| **Guidance** | Instructions in the Skill and contracts. Nothing enforces them. | solid, grey |
| **Planned** | Not implemented. Shown so the boundary is explicit. | dashed |

## A. System architecture and trust boundaries

```mermaid
flowchart LR
  classDef impl fill:#e6f0ff,stroke:#0e4fd1,color:#0d1d36
  classDef obs fill:#e3f6e8,stroke:#1a7f37,color:#0d1d36
  classDef guide fill:#f1f3f5,stroke:#6b7280,color:#0d1d36
  classDef plan fill:#ffffff,stroke:#6b7280,stroke-dasharray:5 4,color:#374151

  subgraph H["Human domain"]
    DEV["Developer or owner<br/>Gate 1: authorize scope<br/>Gate 2: accept exact SHA"]
  end
  subgraph P["Native provider harness (not KUWAKEN)"]
    AGENT["Agent CLI<br/>Claude Code, Codex, Antigravity, Copilot<br/>manual path observed live on a fixture"]
    SBX["Provider sandbox and permissions"]
  end
  subgraph K["KUWAKEN engineering control (stdlib, no direct model API calls)"]
    SKILL["Skill and contracts<br/>guidance only"]
    CLI["kuwaken CLI<br/>init, doctor, baseline, verify, mission"]
    VER["Verifier scripts/verify_scope.py<br/>detects after the fact, never executes declared checks"]
  end
  REPO[("Target Git repository")]
  EVID[("Evidence outside the repository<br/>baseline, results, journals, receipts")]
  REMOTE["Git and GitHub CLI<br/>delivery, CI observation"]
  ORCH["Orchestrator continuous backlog<br/>adaptive agent orchestration (KARASU)"]

  DEV -->|"authorizes"| CLI
  DEV -->|"works through"| AGENT
  AGENT -.->|"reads"| SKILL
  AGENT -->|"edits; the provider's own controls apply"| REPO
  SBX --- AGENT
  CLI -->|"init writes bundle"| SKILL
  CLI -->|"passes through"| VER
  VER -->|"reads Git state and digests"| REPO
  CLI -->|"writes outside repo"| EVID
  CLI -->|"native git and gh"| REMOTE
  ORCH -.-> CLI

  class AGENT obs
  class SKILL guide
  class CLI,VER,EVID,REMOTE impl
  class ORCH plan
```

**Trust boundaries**

| Boundary | What holds | What does not |
|---|---|---|
| Provider harness | The provider's own sandbox, permissions and approvals decide what the agent can do. KUWAKEN observes the result. | KUWAKEN does not sandbox, authorize or stop an agent. |
| Verifier | Detects out-of-scope, protected-path, test, governance and symlink changes, plus baseline and digest mismatches, from Git state. | It never executes the checks a result declares; it runs only Git to read state. Exit codes and execution claims in a result file are unverified agent reports. |
| Baseline and records | Stored outside the repository so they do not pollute the diff. | They are unauthenticated. A process that can write where they are stored can forge them. |
| Gates | Both gates are decided at a trusted terminal. Gate 1 binds the authorized envelope and starting identity; Gate 2 binds one exact delivered candidate SHA. | Both are `POLICY_ONLY`. A process running as the same user can forge either record. |
| Delivery | Native `git` and `gh` with your own credentials. KUWAKEN stores no tokens and calls no provider API. | Hostile concurrent writers on the same checkout are outside the supported model. |

Details: [SECURITY.md](SECURITY.md), [RESULT_CONTRACT.md](RESULT_CONTRACT.md), [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#trusted-host-boundary).

## B. Adaptive engineering lifecycle

The eight phases below are a reference model, not a waterfall. Small, reversible tasks collapse several phases into one pass; riskier work spends more time in each. No phase is mandatory and no extra gate exists beyond the two ordinary ones. [WORKFLOW.md](WORKFLOW.md) holds the operating contract; the six-capability form (`Define`, `Bound`, `Execute`, `Verify`, `Deliver`, `Evolve`) is documented there as a proposed reference model.

```mermaid
flowchart LR
  classDef impl fill:#e6f0ff,stroke:#0e4fd1,color:#0d1d36
  classDef guide fill:#f1f3f5,stroke:#6b7280,color:#0d1d36
  classDef plan fill:#ffffff,stroke:#6b7280,stroke-dasharray:5 4,color:#374151
  classDef gate fill:#fff4d6,stroke:#b7791f,color:#0d1d36

  DIS["Discovery"] --> DES["Design"] --> PLN["Planning"]
  PLN --> G1{{"Gate 1<br/>scope, checks, tier"}}
  G1 --> IMP["Implementation"] --> VFY["Verification"] --> DLV["Delivery"]
  DLV --> G2{{"Gate 2<br/>exact candidate SHA"}}
  G2 --> OPS["Operation"] --> EVO["Evolution"]

  VFY -->|"bounded correction<br/>at most two retries of one failure"| IMP
  DLV -->|"CI failure: one corrective candidate"| IMP
  IMP -.->|"scope change: stop and re-authorize"| PLN
  OPS -.->|"evidence feeds next mission"| DIS
  EVO -.-> DIS

  class DIS,DES,PLN,IMP guide
  class VFY,DLV impl
  class OPS,EVO plan
  class G1,G2 gate
```

| Phase | Today |
|---|---|
| Discovery, Design, Planning | **Guidance.** The Skill and its [`references/`](.agents/skills/kuwaken/references/INDEX.md) are loaded progressively; the owner's brief becomes Gate 1. |
| Implementation | **Guidance** inside your native agent. KUWAKEN observes the result rather than driving the edit. |
| Verification, Delivery | **Implemented.** `baseline`, `verify`, and the `mission` commands for sealing, delivery, CI observation and bounded correction. |
| Operation, Evolution | **Planned** as tooling. An experimental offline experience journal and measurement records exist and are not qualified. |

The tiers `delegated` and `standing`, with policy-based acceptance, are defined in [WORKFLOW.md](WORKFLOW.md#risk-based-authorization-tiers) as methodology. The CLI implements the `supervised` path only: acceptance needs a typed `YES` at a trusted terminal.

## C. End-to-end execution and recovery

Two entry paths feed one delivery and closure pipeline. Both are implemented and covered by deterministic tests. Live delivery qualification of these paths is `NOT_TESTED`; the matrix records only scoped smoke observations.

- **Guided** (`mission resume --guided`) captures its own Gate 1 with a single attempt, takes a private baseline, then launches one native Codex or Copilot invocation. `mission prepare` is optional here; it is the way to create an isolated checkout and check Copilot context first.
- **Separate grant** (`mission grant`, optionally after `mission prepare`) lets you choose `--attempts 1` or `2` and make the edits yourself or with any agent. Only this path can carry one corrective candidate.

```mermaid
flowchart TB
  classDef impl fill:#e6f0ff,stroke:#0e4fd1,color:#0d1d36
  classDef obs fill:#e3f6e8,stroke:#1a7f37,color:#0d1d36
  classDef plan fill:#ffffff,stroke:#6b7280,stroke-dasharray:5 4,color:#374151
  classDef gate fill:#fff4d6,stroke:#b7791f,color:#0d1d36

  G1A{{"Guided: mission resume --guided<br/>Gate 1 with one attempt, private baseline"}} --> RUN["One native provider invocation<br/>Codex or Copilot, private worker directory"]
  G1B{{"Separate grant: mission grant, attempts 1 or 2<br/>optional mission prepare first"}} --> EDIT["Edits in the mission checkout<br/>by you or any agent"]
  RUN --> VAL["Guided only: validate result against baseline<br/>required checks recorded"]
  VAL --> SEAL["mission resume: derive changes from Git<br/>check against the grant, seal the plan"]
  EDIT --> SEAL
  SEAL --> DELIVER["Commit, push, draft pull request<br/>native git and gh"]
  DELIVER --> CI["Observe required CI and security checks"]
  CI -->|"pass"| ACCEPT{{"mission accept: Gate 2<br/>exact candidate SHA, typed YES"}}
  CI -->|"fail"| STOP["Stop: owner-controlled recovery"]
  CI -.->|"fail, separate grant with attempts 2 only"| FIX["One corrective child commit<br/>edit within the same paths, resume"]
  FIX --> SEAL
  ACCEPT --> MERGE["Merge with head guard<br/>verify parents, tree, checks on merge SHA"]
  MERGE --> RECEIPT["closure-receipt.json<br/>closure journal"]
  MERGE -.->|"effect not observable"| UNRES["CLOSURE_OUTCOME_UNRESOLVED<br/>not retried; resume reconciles by observation"]

  MANUAL["Manual path: baseline, any agent edits, result-template<br/>complete result.json, verify"] --> VERDICT["PASS 0, PARTIAL 1, BLOCKED 2"]

  FUT["Orchestrator continuous backlog<br/>adaptive agent orchestration (KARASU)<br/>autonomous multi-mission<br/>policy-based acceptance in the CLI"]

  class RUN,EDIT,VAL,SEAL,DELIVER,CI,STOP,FIX,MERGE,RECEIPT,UNRES impl
  class G1A,G1B,ACCEPT gate
  class MANUAL,VERDICT obs
  class FUT plan
```

**Recovery rules** (all from [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md))

- Each run observes, advances to the next gate, pending check or stop, and exits. There is no daemon.
- A correction exists only on the separate-grant path: `grant --attempts 2` allows one corrective candidate, never more than two attempts in total. It refuses when the grant is expired or exhausted, the base moved, a path is outside the envelope, or the pull request is no longer an open draft at that candidate.
- A new commit or a moved base voids acceptance before merge. Nothing can be corrected after acceptance.
- Closure steps are journalled before each mutation. An ambiguous mutation is never retried automatically.
- The verifier never resets, cleans, deletes or checks out anything. Recovery is the owner's decision.

**Observed live (manual path).** The manual path (`baseline`, native agent edit, completed result record, `verify`) was observed live on a shared fixture with four native Linux CLIs, and independently in a clean room for Claude Code. Those records are scoped to earlier candidates and to Linux `x86_64`; see [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) and [docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md](docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md). They do not qualify the current candidate.

## Deterministic Lightweight Orchestrator

A core KUWAKEN capability (OD-52): it sequences authorized missions through fixed, evidence-gated transitions and stops at a human gate or an exception. Today it is partial: `mission resume` (with `--wait`) advances one mission with one writer, delivers under Gate 1 and closes after Gate 2. Outside guided missions it does not run or record local verification; correction is a manual sequence; a stop after the commit can be unrecoverable. A continuous backlog is planned. Choosing agents, models, teams and global resources is adaptive orchestration and belongs to KARASU, outside this repository.

## Evidence map

| Diagram claim | Source |
|---|---|
| The CLI makes no direct model API calls and wraps the verifier | `kuwaken/cli.py` module docstring; [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| The verifier detects after the fact and never executes declared checks | `kw verify` output (`limitations`); [RESULT_CONTRACT.md](RESULT_CONTRACT.md) |
| `init` writes the offline Skill bundle and, in automatic mode, local Git `info/exclude` rules | `kuwaken/initializer.py`; [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| `mission prepare`, `grant`, `resume`, `accept`, `status` | `kuwaken/cli.py` usage; `kuwaken/mission_run.py`; [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#mission-lifecycle) |
| One native Codex or Copilot invocation with a private worker directory | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#guided-supervised-mission) |
| Gates are `POLICY_ONLY` | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#limits) |
| Bounded correction and refusal conditions | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#one-correction) |
| Journals, closure receipt, unresolved outcomes | `kuwaken/mission.py`, `kuwaken/mission_run.py`, `kuwaken/native_git.py` |
| Lifecycle and tiers | [WORKFLOW.md](WORKFLOW.md) |
| Live observations and their limits | [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md), [ST-03 record](docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md) |
| Planned items | [ROADMAP.md](ROADMAP.md), [VISION.md](VISION.md) |

## Non-goals

An agent swarm or scheduler, a database or service, a mandatory CI vendor, a permission broker, anything that claims to sandbox an agent, and language-specific logic in the core. Deterministic mission sequencing in the foreground is not a scheduler.

## Headless worker harness (Convergence note)

`kw worker exec` (`kuwaken/worker.py`, `kuwaken/worker_codewhale.py`, [docs/WORKER_CONTRACT.md](docs/WORKER_CONTRACT.md)) adds a stdlib-only headless execution surface for orchestrators (such as KARASU/SHIKI) without introducing any dependency on external orchestrators. It validates a separate delegated authorization (`kuwaken-delegated-auth/1`) outside the workspace, enforces non-replay run identity (`O_CREAT | O_EXCL | O_NOFOLLOW`), runs a bounded coding-agent subprocess (`codex`, `copilot`, or `codewhale`), and writes an atomic `kuwaken-worker-receipt/1` with explicit `enforcement_class: "post_execution_verification"`. OS-level containment remains external, and standalone `kw mission` Gate 1/2 interactive `YES` is unchanged.

## Related

[DX_ARCHITECTURE.md](DX_ARCHITECTURE.md) (developer-experience design notes), [docs/README.md](docs/README.md) (documentation index), [VISION.md](VISION.md) and [ROADMAP.md](ROADMAP.md) (direction). The earlier V1 planning text this page replaced remains in Git history at [`7ab79169`](https://github.com/mmontielpz/kuwaken/blob/7ab79169ac7ce7bc804b67da0e7c38e0b0d0e8ce/ARCHITECTURE.md).
