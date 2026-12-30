# Documentation

Start at the top and stop when you have what you need. Each topic has one canonical page; this index only points to it.

## For users

### Start

| Page | Use it to |
|---|---|
| [Quickstart](QUICKSTART.md) | Install, initialize a repository, verify a task, upgrade, uninstall |
| [First five minutes](../examples/first-five-minutes/README.md) | See `PASS` and `BLOCKED` in a disposable repository, without running an agent |
| [Small fix example](../examples/small-fix/README.md) | A repaired file and the baseline replay that proves the defect |
| [Benchmarks](BENCHMARKS.md) | What has been measured, what has not, and the rule for the next decision |
| [Architecture](../ARCHITECTURE.md) | Three diagrams: system and trust boundaries, adaptive lifecycle, end-to-end execution and recovery |

### Concepts

| Page | Use it to |
|---|---|
| [Workflow](../WORKFLOW.md) | Bound, Observe, Verify, the two gates, authorization tiers, Minimum Sufficient Engineering |
| [Vision](../VISION.md) | Direction, principles and the research question |
| [Result contract](../RESULT_CONTRACT.md) | The machine-readable result a verification reads |
| [Task contract](../TASK.md), [Result record](../RESULT.md), [Checklist](../CHECKLIST.md) | Templates for authorizing, recording and handing off a task |
| [Agent Skill](../.agents/skills/kuwaken/SKILL.md) | The instructions your native agent loads; [references index](../.agents/skills/kuwaken/references/INDEX.md) |

### Operate

| Page | Use it to |
|---|---|
| [Delivery executor](DELIVERY_EXECUTOR.md) | Missions: grant, resume, accept, correction, closure, trusted-host boundary |
| [Delivery contract](DELIVERY_CONTRACT.md) and [native Git](NATIVE_GIT.md) | Sealed delivery plans and the native Git execution journal |
| [Provider adapters](../adapters/README.md) | Declarative provider descriptions (nothing is executed) |
| [Measurement](MEASUREMENT_CONTRACT.md) and [experience](EXPERIENCE_CONTRACT.md) contracts | Experimental offline records |
| [Security](../SECURITY.md) | What is and is not enforced, and how to report a vulnerability |

## For maintainers and reviewers

Records of how the project is qualified, planned and governed. Users do not need them to get started.

| Page | Use it to |
|---|---|
| [Qualification matrix](../QUALIFICATION_MATRIX.md) | The canonical status of providers, platforms and gates |
| [S3 experimental E2E & S4 summary](qualification/S3-EXPERIMENTAL-E2E-SUMMARY.md) | Scoped S1–S4 Core qualification, local delivery E2E, assisted self-dogfooding, and untested boundaries |
| [ST-03 multi-provider record](qualification/ST03-MULTI-PROVIDER-QUALIFICATION.md) | The dated live qualification observations |
| [Release readiness](release/ST05-RELEASE-READINESS.md) | Open-source governance and what a release still needs |
| [Roadmap](../ROADMAP.md) and [public roadmap](PUBLIC_ROADMAP.md) | Execution sequence and direction |
| [Research agenda](research/RESEARCH_AGENDA.md) | Hypotheses, kept separate from demonstrated capabilities |
| [Product planning](product/README.md) and [decisions](product/OWNER_DECISION_AMENDMENTS.md) | Product baseline, release gates, owner decisions |
| [Project state](engineering/PROJECT_STATE.md), [findings register](engineering/FINDINGS_REGISTER.csv), [evidence index](engineering/EVIDENCE_INDEX.csv), [metrics catalog](engineering/METRICS_CATALOG.csv) | Maintainer checkpoint and records |
| [Changelog](../CHANGELOG.md) and [task archive](../tasks/INDEX.md) | History |

## Contribute

[Contributing](../CONTRIBUTING.md), [code of conduct](../CODE_OF_CONDUCT.md) and [security policy](../SECURITY.md). The [pull request template](../.github/pull_request_template.md) lists what a review needs.
