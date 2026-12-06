# Architecture

This page describes what exists in this repository today and marks everything else as planned. It is a map, not a specification: each diagram element names its source in the [evidence map](#evidence-map), and the contracts it points to stay canonical.

KUWAKEN is an experimental alpha (`2.0.0a1`). It is a Python 3.9+ standard-library CLI plus an Agent Skill. It never calls a model API. In guided missions it launches your own native Codex or Copilot CLI; in every other workflow your native agent does the editing.

## Legend

Every KUWAKEN-owned node in the diagrams carries one of four maturity classes. Colour is secondary: the class is stated in words wherever it matters.

| Class | Meaning | Style |
|---|---|---|
| **Implemented** | Code exists and deterministic tests run in CI. This is not live qualification. | solid, blue |
| **Observed live** | Scoped, dated live evidence is recorded in the [qualification matrix](QUALIFICATION_MATRIX.md). It is not general qualification. | solid, green |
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
    AGENT["Agent CLI<br/>Claude Code, Codex, Antigravity, Copilot"]
    SBX["Provider sandbox and permissions"]
  end
  subgraph K["KUWAKEN engineering control (stdlib, no model calls)"]
    SKILL["Skill and contracts<br/>guidance only"]
    CLI["kuwaken CLI<br/>init, doctor, baseline, verify, mission"]
    VER["Verifier scripts/verify_scope.py<br/>detects after the fact, never runs checks"]
  end
  REPO[("Target Git repository")]
  EVID[("Evidence outside the repository<br/>baseline, results, journals, receipts")]
  REMOTE["Git and GitHub CLI<br/>delivery, CI observation"]
  ORCH["Worker-reviewer orchestration<br/>continuous backlog"]

  DEV -->|"authorizes"| CLI
  DEV -->|"works through"| AGENT
  AGENT -.->|"reads"| SKILL
  AGENT -->|"edits within provider sandbox"| REPO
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
| Verifier | Detects out-of-scope, protected-path, test, governance and symlink changes, plus baseline and digest mismatches, from Git state. | It never runs commands. Exit codes and execution claims in a result file are unverified agent reports. |
| Baseline and records | Stored outside the repository so they do not pollute the diff. | They are unauthenticated. A process that can write where they are stored can forge them. |
| Gates | Gate 1 and Gate 2 are typed at a trusted terminal and bound to an exact SHA. | Both are `POLICY_ONLY`. A process running as the same user can forge either record. |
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

The current supported lifecycle is the supervised, guided mission. It is implemented and covered by deterministic tests. Live delivery qualification of this pipeline is `NOT_TESTED`; the only live evidence is the scoped observation recorded in the matrix.

```mermaid
flowchart TB
  classDef impl fill:#e6f0ff,stroke:#0e4fd1,color:#0d1d36
  classDef obs fill:#e3f6e8,stroke:#1a7f37,color:#0d1d36
  classDef plan fill:#ffffff,stroke:#6b7280,stroke-dasharray:5 4,color:#374151
  classDef gate fill:#fff4d6,stroke:#b7791f,color:#0d1d36

  PREP["mission prepare<br/>isolated checkout and private baseline.json"] --> GRANT{{"mission grant: Gate 1<br/>kuwaken-grant/1 and mission journal"}}
  GRANT --> RUN["One native provider invocation<br/>Codex or Copilot, private worker directory"]
  RUN --> VAL["Validate result against baseline<br/>verify scope and seal the plan"]
  VAL --> DELIVER["Commit, push, draft pull request<br/>native git and gh"]
  DELIVER --> CI["Observe required CI and security checks"]
  CI -->|"pass"| ACCEPT{{"mission accept: Gate 2<br/>exact SHA, typed YES"}}
  CI -->|"fail and attempts remain"| FIX["Owner edits within the same paths<br/>resume creates a child commit"]
  FIX --> VAL
  CI -->|"fail and no attempts"| STOP["Stop: owner-controlled recovery"]
  ACCEPT --> MERGE["Merge with head guard<br/>verify parents, tree, checks on merge SHA"]
  MERGE --> RECEIPT["closure-receipt.json<br/>closure journal"]
  MERGE -.->|"effect not observable"| UNRES["CLOSURE_OUTCOME_UNRESOLVED<br/>not retried; resume reconciles by observation"]

  MANUAL["Manual path: baseline, any agent edits,<br/>result-template, verify"] --> VERDICT["PASS 0, PARTIAL 1, BLOCKED 2"]

  FUT["Worker-reviewer orchestration<br/>continuous backlog<br/>autonomous multi-mission<br/>policy-based acceptance in the CLI"]

  class PREP,RUN,VAL,DELIVER,CI,FIX,STOP,MERGE,RECEIPT,UNRES impl
  class GRANT,ACCEPT gate
  class MANUAL,VERDICT obs
  class FUT plan
```

**Recovery rules** (all from [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md))

- Each run observes, advances to the next gate, pending check or stop, and exits. There is no daemon.
- A correction is bounded: `grant --attempts` allows at most one corrective candidate, never more than two attempts in total. It refuses when the grant is expired or exhausted, the base moved, a path is outside the envelope, or the pull request is no longer an open draft at that candidate.
- A new commit or a moved base voids acceptance before merge. Nothing can be corrected after acceptance.
- Closure steps are journalled before each mutation. An ambiguous mutation is never retried automatically.
- The verifier never resets, cleans, deletes or checks out anything. Recovery is the owner's decision.

**Observed live (manual path).** The manual path (`baseline`, native agent edit, `verify`) was observed live on a shared fixture with four native Linux CLIs, and independently in a clean room for Claude Code. Those records are scoped to earlier candidates and to Linux `x86_64`; see [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md) and [docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md](docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md). They do not qualify the current candidate.

## Evidence map

| Diagram claim | Source |
|---|---|
| The CLI makes no model calls and wraps the verifier | `kuwaken/cli.py` module docstring; [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| The verifier detects after the fact and never runs commands | `kuwaken verify` output (`limitations`); [RESULT_CONTRACT.md](RESULT_CONTRACT.md) |
| `init` writes only the offline Skill bundle | `kuwaken/initializer.py`; [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| `mission prepare`, `grant`, `resume`, `accept`, `status` | `kuwaken/cli.py` usage; `kuwaken/mission_run.py`; [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#mission-lifecycle) |
| One native Codex or Copilot invocation with a private worker directory | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#guided-supervised-mission) |
| Gates are `POLICY_ONLY` | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#limits) |
| Bounded correction and refusal conditions | [docs/DELIVERY_EXECUTOR.md](docs/DELIVERY_EXECUTOR.md#one-correction) |
| Journals, closure receipt, unresolved outcomes | `kuwaken/mission.py`, `kuwaken/mission_run.py`, `kuwaken/native_git.py` |
| Lifecycle and tiers | [WORKFLOW.md](WORKFLOW.md) |
| Live observations and their limits | [QUALIFICATION_MATRIX.md](QUALIFICATION_MATRIX.md), [ST-03 record](docs/qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md) |
| Planned items | [ROADMAP.md](ROADMAP.md), [VISION.md](VISION.md) |

## Non-goals

An agent swarm or scheduler, a database or service, a mandatory CI vendor, a permission broker, anything that claims to sandbox an agent, and language-specific logic in the core.

## Related

[DX_ARCHITECTURE.md](DX_ARCHITECTURE.md) (developer-experience design notes), [docs/README.md](docs/README.md) (documentation index), [VISION.md](VISION.md) and [ROADMAP.md](ROADMAP.md) (direction). The earlier V1 planning text this page replaced remains in Git history at [`7ab79169`](https://github.com/mmontielpz/kuwaken/blob/7ab79169ac7ce7bc804b67da0e7c38e0b0d0e8ce/ARCHITECTURE.md).
