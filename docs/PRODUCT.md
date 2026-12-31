# KUWAKEN: product overview

**Evidence before acceptance.** Deterministic verification for AI-assisted software engineering.

Experimental alpha, Linux, MIT. In maintenance.

## Ecosystem responsibilities
The intended division of work. Only the KUWAKEN row describes something this release implements; no integration between
these components is implemented or qualified.

| Component | Intended responsibility |
|---|---|
| SHIKI | autonomous engineering operations, delegation, lifecycle, execution coordination and delivery |
| KARASU | intelligence routing and provider selection |
| SHAKEY | a specialized autonomous agent identity |
| KUWAKEN | scope verification, engineering checks and evidence integrity |
| Native AI agents | software implementation and task execution |

The long-term aim is one instruction, bounded autonomous execution and verified results. KUWAKEN today is supervised: it
requires typed confirmations, and acceptance and publication are human decisions.

## What it is for
An agent says it finished. KUWAKEN lets you check two things against what you agreed beforehand: which paths changed,
and whether your declared checks passed. You then decide.

| Use it to | Do not use it to |
|---|---|
| fix which paths a task may change and see any other change | stop an agent from reading or changing anything |
| run the same declared checks after the work | prove the checks are sufficient or the code correct |
| keep a local record of each attempt | provide tamper-proof or audit-grade evidence |
| practise separating a claim, a check and an acceptance | gate production releases |

## Architecture
`mission` (what may change, which checks) then your own agent, then `kw check` (Git comparison and checks) then your
decision. A standalone verifier (`kw verify`) does the comparison from a written contract. It is not a sandbox: declared
checks run your repository's code with your permissions, and records are unsigned.

## Releases
| Release | State |
|---|---|
| `2.0.0a1` | historical pre-release, **vulnerable** ([advisories](https://github.com/mmontielpz/kuwaken/security/advisories)) |
| `2.0.0a2` | security maintenance: removes or disables the affected operations; published only after independent review, so if it is not on the releases page it is not released |
| `2.0.0a3` | smaller core (mission, check, verifier); private, unqualified, no release planned |
| beta, stable | frozen: they require protected verification and demonstrated value, neither of which exists |

## Try it
[`examples/first-five-minutes`](../examples/first-five-minutes/README.md): a disposable repository, one permitted change
that returns `PASS` (exit 0) and one undeclared change that returns `BLOCKED` (exit 2).

## Compatibility
Linux, Python 3.9 or later, Git. Agent observations are minimum live observations on earlier builds, not qualification:
see [`QUALIFICATION_MATRIX.md`](../QUALIFICATION_MATRIX.md).

## Results
[Benchmarks](BENCHMARKS.md): prepared-change detection, one paired trial that did not meet its rule, and what was not
measured. No productivity, quality or security benefit is claimed.

## History
KUWAKEN began as a broader agentic engineering framework with launchers, a headless worker and delivery. Two security
advisories and a paired trial narrowed it to acceptance integrity. Earlier vision and design documents are kept as
history.
