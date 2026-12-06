# Measurement contract (EXPERIMENTAL)

> **Status: experimental; not part of any release gate; no qualification, benchmark or optimization claim.** This is the data interface for later evaluation. It runs no experiment, calls no provider and changes nothing in the verifier, the Skill, the Experience schema or existing exit codes.

A **measurement record** (`ai-sdlc-measurement/1`) describes **one attempt at one task**: who ran it, under which conditions, what it consumed, how it ended and which evidence says so. Records are inert JSON. Validation checks structure and consistency only. **It does not authenticate a source, re-run a check or show that a value is true.**

Related contracts are reused, not replaced: the [result contract](../RESULT_CONTRACT.md) and verifier report remain the scope evidence, and the [Experience journal](EXPERIENCE_CONTRACT.md) remains the event capture. A record cites such files by digest. The benchmark protocol (`docs/research/BENCHMARK_PROTOCOL.md` in the source repository) still defines arms, controls, `M1` to `M5` and quality-adjusted cost.

## Commands

```bash
kuwaken measure new --task-id ID --attempt-id ID --classification internal --out record.json
kuwaken measure import --record record.json --fragment fragment.json --out merged.json
kuwaken measure validate RECORD...
kuwaken measure aggregate [--out summary.json] RECORD...
kuwaken measure export [--out table.csv] RECORD...
```

Exit 0 is success. Exit 2 is a refusal: `MEASUREMENT-INVALID: <code> (<input position and field>)` or `BLOCKED: usage`. Diagnostics name no file, identifier or value. Files are named explicitly; no directory or session is searched. Outputs are new files and are never overwritten. [Confidentiality](#confidentiality) limits where output may go.

## Record rules

- **Closed schema.** Every field is required unless marked optional below; an unrecognised field is refused. The code in `kuwaken/measurement.py` is the validator.
- **No content.** Strings are enums, digests, timestamps or identifiers matching `[A-Za-z0-9][A-Za-z0-9._+-]{0,95}`. There is no free-text field and an identifier cannot hold a path, a sentence or an email address. An identifier can still hold a sensitive name or a token-like string: choose non-sensitive values.
- **Integers only.** Money is an integer number of millionths of a US dollar. Durations are milliseconds.
- **Timestamps** are UTC, `YYYY-MM-DDTHH:MM:SS[.ffffff]Z`, or `unknown` where allowed. A truncated recording clock covers only its stated tick (one second without a fraction, one millisecond with three decimal places).

### Quantities: unknown is not zero

Every quantity is present in every record, in one of two forms:

```json
{"value": 0, "source": "s1", "coverage": "complete"}
{"unknown": "not_exposed"}
```

Reasons: `not_exposed`, `not_recorded`, `not_collected`, `ambiguous`, `withheld`. `coverage: partial` means a lower bound (a snapshot or an incomplete tally). A value, including zero, always names a source. Every value is a lower bound; only a `complete` value is also an upper bound, so a partial zero excludes nothing. The validator cannot tell that a sourced zero was really observed.

### Fields

| Section | Fields |
| --- | --- |
| `classification` | `synthetic`, `public-oss`, `internal`, `private`. A `synthetic` or `public-oss` record may cite only `PUBLIC` evidence; a `synthetic` record cannot be `live` |
| `task` | `task_id`, `spec_sha256` (identical specification), `category`, `expected_outcome`, `scope`, `risk`, `complexity` (`level` and `method`: operator or agent judgment, **never calibrated**), `familiarity`, `dependencies`, `uncertainty`, `acceptance_criteria` (identifiers) |
| `attempt` | `attempt_id`, `unit_id` (the [experimental unit](#experimental-units), or `unknown`), `parent_attempt_id` (or `null`), `included_in_parent_usage`, `start_revision`, `baseline_state`, `framework_revision` (`none` for a native arm), `provider`, `agent`, `agent_version`, `models`, `platform`, `configuration_sha256` (reasoning, permission and network settings), `session` (`fresh` or `persistent`), `session_ref`, `execution_mode` (`live`, `replay`, `mock`, `simulated`, `unknown`), `started_at`, `ended_at`, `termination` |
| `conditions` | `study_id`, `study_kind` (`observational`, `exploratory`, `confirmatory`; the last two need a study id), `framework` (for example `native` or `ai-sdlc-lite`), `governance` (`current`, `optimized`, `none`), `topology` (`single-agent`, `multi-agent`), `experience` (`enabled`, `disabled`) |
| `usage` | `uncached_input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reported_input_total_tokens`, `billed_units`, `model_responses`, `tool_calls`, `subagents`, `human_messages`, `corrective_interventions`, `governance_interventions`, `human_active_seconds`, `permission_prompts`, `manual_terminal_operations` |
| `response_refs` | identifiers (digests) of the model responses the record counts; `[]` when not recorded |
| `cost` | `{"unknown": reason}`, or `basis` (`billed` or `list_price_estimate`), `amount_micro_usd`, `source`, `coverage`, and for an estimate `price_reference` (an evidence id) |
| `timeline` | intervals of `phase`, `started_at`, `ended_at`, `source`. Phases: `context`, `planning`, `implementation`, `verification`, `governance`, `rework`, `integration`, `external_wait`, `human_wait` |
| `outcome` | `disposition` (`accepted`, `rejected`, `failed`, `interrupted`, `abandoned`, `pending`), `decision` (or `null`: `by`, `at`, `revision`, `evidence`), `evaluator`, `evidence_integrity`, `checks` (`check_id`, `stage`, `result`, `mode`, `independence`, `revision`, `evidence`), `scope_violations`, `retries`, `recoveries`, `rework_cycles` |
| `provenance` | `capture` (`concurrent`, `retrospective` or `unknown`; a new record starts `unknown`), `recorded_by`, `recorded_at`, `limitations` (identifiers) |
| `sources` | `id`, `kind`, `convention` (how the source counts), `collected_by`, `evidence` (at least one id) |
| `evidence` | `id`, `kind`, `sha256` or `unknown`, `classification` (`PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, `RESTRICTED`), `index_ref` (an evidence index id, or `none`) |

`models: []` means unknown. `M2` maps to `corrective_interventions` (governance interventions are separate), `M3` to `rework_cycles`, `M4` to the four token fields and `cost`, `M1` to `started_at` of a record opened at approval and `decision.at`.

### Consistency checks

| Code | Refuses |
| --- | --- |
| `missing_field`, `unknown_field`, `schema_invalid` | structure |
| `unreadable_file` | not a regular JSON object file of at most 1 MiB, or a repeated field |
| `duplicate_id`, `unresolved_reference`, `missing_evidence` | broken provenance: every source and every `pass`/`partial`/`fail`/`blocked` check cites evidence |
| `token_accounting` | the three input categories are **disjoint**. Checked in both directions: part lower bounds above a complete input total; a complete total that differs from three complete parts; a partial total above the sum of three complete parts. A source that reports an input total including cache must be split before it is recorded |
| `zero_placeholder` | a **complete** zero of model responses or output tokens beside a positive value of the other |
| `response_accounting` | a complete `model_responses` that differs from the number of `response_refs`, when any are listed |
| `unsupported_cost` | `billed` without a `billing` or `provider-report` source or outside a `live` attempt; an estimate without a `derived` source and a price reference. Cost is never computed from tokens by this tool |
| `mode_conflict` | a synthetic live record; a live check inside a replay, mock or simulated attempt; delegated records that differ from their parent in mode or synthetic status |
| `invalid_timestamp`, `interval_outside_attempt` | bad or reversed times, a recording time before the attempt or decision times, a decision before the start, an interval outside the attempt (or after the recording time while the end is unknown) |
| `outcome_conflict` | a disposition that disagrees with termination; accepted or rejected without a human or independent-evaluator decision |
| `integrity_conflict` | `verified` evidence without digests. `verified` means the recorder re-checked digests, not authenticity |
| `classification_conflict` | a public or synthetic record citing non-public evidence; one evidence digest under two classifications, in one record or across the records of a command |

Across the records of one command:

| Code | Refuses |
| --- | --- |
| `duplicate_record`, `conflicting_record` | the same `attempt_id` twice |
| `task_profile_conflict` | the same task described differently |
| `study_conflict` | one `study_id` with two study kinds |
| `task_baseline_conflict` | a study task started from different known revisions or baseline states |
| `unit_conflict` | one `unit_id` of a study used for two tasks or two comparison groups |
| `delegation_conflict`, `unresolved_parent` | a cycle; a missing parent; a delegated record whose conditions or task differ from its parent, with another unit, or another known framework revision |
| `delegation_window` | a delegated start, end or interval outside any ancestor's window (an open ancestor ends at its recording time) |
| `duplicate_response` | one response reference in two records, unless one is stated to be included in the other |
| `duplicate_usage_evidence` | one transcript window digest shared outside a single inclusive ancestor chain, including between siblings |
| `overlapping_attempts` | two records in overlapping windows without an accounting boundary or an inclusive ancestor relationship (see below) |
| `inclusion_conflict` | a complete parent quantity below comparable included quantities; a parent with a complete response list that omits an included record's responses |

### Accounting boundaries and delegation

A record is **counted** unless `included_in_parent_usage` is true. Separate contributions, including siblings used to compute a lower bound, must have disjoint accounting. For overlapping records with known usage or cost, except when one includes the other through an unbroken chain, this requires either:

- both list as many `response_refs` as they count `model_responses` (and share none); or
- neither takes usage or cost from a `provider-transcript` source, and both name different, known `session_ref` values. A copied or resumed transcript repeats responses under another session, so a session identifier alone does not separate transcript data.

Windows are half open: one may start when another ends. An unknown start counts as overlapping everything before the end, and an unknown end covers the full clock tick of the recording time.

`included_in_parent_usage: true` states that the parent's usage and cost already contain the child's. The child is then not added again. A complete parent value stands when the included conventions agree. It must cover all comparable included lower bounds and its complete response count must cover the distinct identities observed throughout the inclusion chain. If it lists its complete set of responses, that set must contain each included descendant response. A partial or unknown parent value becomes a lower bound of at least the included values, so a known delegated quantity or cost is never dropped. Included values counted differently give `incompatible_sources`.

Delegated work that runs outside its parent's window cannot be recorded as delegated.

## Experimental units

An **attempt** is one root record. An **experimental unit** is one independent repetition of one task under one arm of a study: its retries carry the same `unit_id`, each independent repetition a different one. A unit is **accepted** when any of its attempts is accepted, and counts once.

Each group reports `attempts`, `distinct_tasks`, `distinct_task_specifications`, `accepted_distinct_tasks` and `experimental_units` (`count`, `accepted`, `retry_attempts` = attempts beyond one per unit; `unknown` if any attempt has no unit). Two ratios are given, each with every attempt, retry and delegated record in the numerator:

| Output | Denominator | Answers |
| --- | --- | --- |
| `per_accepted_unit` | accepted experimental units | resources per accepted repetition (`unknown_units`, `no_unit_accepted`) |
| `per_accepted_distinct_task` | distinct accepted tasks | resources per task accomplished at least once; it grows with the number of repetitions (`no_task_accepted`) |

With one unit per task the two agree and correspond to the protocol's "per accepted task". With repeated runs they differ: state which is used before running a study. Neither is chosen here, and the protocol is unchanged.

## Aggregation

`aggregate` groups root attempts only when study, framework and revision, governance, topology, experience, mode, session, provider, agent, version, models, platform, configuration, baseline state, capture method and synthetic status all match. A group with any unknown condition is `comparability: unverified`.

`structurally_eligible` is true only for live, non-synthetic, non-observational groups with no unknown condition, in which every record, delegated ones included, declares `concurrent` capture, a known specification digest, start revision and baseline state, and has no failed evidence integrity; every root names its unit; a single-agent arm has no delegated record or observed subagent; every delegated record states its provider, agent, version, models, platform, configuration, framework revision and window; and the attempts that delegated used the same delegated profiles (listed in `delegated_profiles`). `ineligible_reasons` names each failure. **Structural eligibility is not scientific qualification** (`scientific_qualification: not_assessed`): pre-registration, independent acceptance, task coverage across arms and repetition rules still apply and are not checked.

- **All attempts count**, including rejected, failed, interrupted, abandoned and pending ones. A group with pending attempts is `provisional`.
- Each quantity reports `known`, `unknown`, `partial` and a `status`: `complete` (with `total`), `lower_bound` (with `known_sum`), `unknown`, `incompatible_sources` (different counting conventions are never added) or `unknown_convention` (a convention of `unknown`, `unspecified` or `none`). The last two give no number.
- Billed cost and list-price estimates are separate and never added.
- A ratio is given only when the numerator is complete; otherwise it is `unknown`.
- Delegated records' outcome counts are always added, so record each event once, on the attempt where it happened.
- Elapsed time sums root attempt windows. Timeline time is the union of intervals per attempt (and its delegated records), then summed over attempts, computed in microseconds and converted once. `closed_attempts` (both ends known) is comparable with elapsed time; `open_attempts` is reported apart. Phases may overlap, so **phase times are not additive**; time without an interval is unattributed, not idle.

`export` writes one CSV row per record with `UNKNOWN` for missing values, the coverage and counting convention of each quantity, the evidence classification, the number of response references and the record digest. Rows are raw: do not add the rows of records included in a parent.

## Confidentiality

Records and their evidence keep their classification. A `synthetic` or `public-oss` record can cite only `PUBLIC` evidence, so a confidential fragment cannot be imported into one. Aggregate output states the most restrictive record and evidence classification. When any input is `internal` or `private` or cites non-public evidence, `aggregate` and `export` need `--out` (`confidential_output_requires_file`), and no such output, including a new or imported record, is written inside a Git work tree, Git directory or bare repository (`confidential_output_in_repository`). The check looks at the resolved ancestors of the destination; a work tree configured elsewhere with no marker above the file is not detected.

## Importing provider data

`measure import` merges a fragment (`ai-sdlc-measurement-fragment/1`: `schema`, `recorded_at`, `attempt`, `usage`, `response_refs`, `limitations`, `sources`, `evidence`) into a record. Each known imported quantity must name a source in the fragment, and each such source must cite evidence in the fragment. Reuse of a source identifier from the destination alone is refused. It fills unknown facts only; a differing known fact is `import_conflict`. Adding evidence lowers `verified` integrity to `partial`.

Provider extraction is kept outside this contract. For Claude Code, the source repository holds `adapters/agents/claude-code/extract_usage.py` (not part of the wheel). It reads **one explicitly named transcript** and writes no message or tool content.

- The window is half open: `--since` is inside, `--until` is outside. A response with entries on both sides is refused.
- It refuses repeated fields, differing values for one response or tool call, contradictory session identifiers and cache breakdowns, and tool calls without an identifier or name.
- Usage is counted once per response id, and each response is listed in `response_refs`.
- **Every quantity is `partial`.** A transcript cannot show that it holds every model call, tool call or subagent, and subagent usage is not read. `--final` states that the attempt ended; it does not establish completeness.
- Tool and subagent counts are `unknown` when no response shows its content structure.

The transcript layout is not a stable interface.

## Benchmark comparisons

| Comparison | Distinguishing field |
| --- | --- |
| Native agent vs KUWAKEN | `conditions.framework` |
| Fresh vs persistent sessions | `attempt.session` |
| Current vs optimized governance | `conditions.governance` |
| Single-agent vs multi-agent | `conditions.topology`, with delegated records |
| Experience enabled vs disabled | `conditions.experience` |

These fields only label records. No optimized governance, routing, orchestration or Experience reuse is implemented, and no comparison has been run.

## Limits

Records are recorder declarations; digests show byte identity only. Evidence files are not opened. A forged or selectively omitted record is not detected, including an omitted failed attempt. A copy under a new attempt id without response references is detected only through a shared transcript digest or an overlapping window without distinct sessions. Response references show which responses were counted, not that billed cost or other quantities are disjoint; inclusion flags and sources remain declarations. Complexity labels are judgments. The tool has no calibrated estimates, statistics, significance tests or Pareto analysis.
