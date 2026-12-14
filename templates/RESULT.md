# Result record

Template: optional human-readable record for one task. For deterministic CLI verification (`kw verify`), use `result.json` (`ai-sdlc-lite-result/1`, see `RESULT_CONTRACT.md`). Replace placeholders; do not turn planned or illustrative checks into measured results. Use [README.md](../README.md) outcome definitions.

## Identity and changes — Observe

- **Task ID / approved task revision:** <ID, revision, link or brief reference>
- **Authorization tier and reference:** <supervised (default) / delegated / standing; explicit owner decision or standing policy reference; UNKNOWN if unavailable>
- **Baseline revision:** <commit SHA, or NO COMMIT>
- **Code revision checked:** <commit SHA plus precise uncommitted diff or file snapshot reference; for a new repository, identify the file snapshot>
- **Environment:** <working environment and relevant tool versions; UNKNOWN where unavailable>
- **Changes:** <files and resulting behavior>
- **Final repository status / diff review:** <actual status, scope review, and preserved existing changes>

Identify the implementation snapshot separately from this evolving result record. Further implementation changes invalidate affected evidence until rechecked.

## Acceptance evidence — Verify

| Criterion ID | Met / unmet / unverified | Evidence reference and explanation |
| --- | --- | --- |
| AC-1 | unverified | <verification row or review evidence> |

| Check / phase | Exact command or human review procedure | Working directory | Exit code | Actual outcome and evidence |
| --- | --- | --- | --- | --- |
| V-1 / <baseline or final> | <literal command or review steps> | <directory> | UNKNOWN | <relevant output or durable sanitized evidence reference> |

Add a row per attempt, retaining failures and retries. For a check not run, state why and leave its exit code UNKNOWN. For human review, use `N/A — human review` for exit code and identify the reviewer and observation. Label reused evidence and its source revision.

## Observations

Missing measurements are UNKNOWN, never zero. A measured zero needs a source. Record units, source, and covered window for each metric; preserve the provider's category definitions. Do not add overlapping or cumulative counters as if they were independent.

| Metric | Value | Units | Source / method | Covered window |
| --- | --- | --- | --- | --- |
| Elapsed wall time | UNKNOWN | seconds | UNKNOWN | UNKNOWN |
| Retries (additional attempts of a named operation) | UNKNOWN | attempts | UNKNOWN | UNKNOWN |
| Observed tokens (separate rows per reported category) | UNKNOWN | tokens | UNKNOWN | UNKNOWN |
| Provider-reported billed units | UNKNOWN | UNKNOWN | UNKNOWN | UNKNOWN |
| Monetary cost (actual charges) | UNKNOWN | UNKNOWN currency | UNKNOWN billing evidence | UNKNOWN |
| Corrective interventions after Gate 1 (count; list each with its reason) | UNKNOWN | count | UNKNOWN | UNKNOWN |
| Governance interventions (Gate 1, Gate 2, plan-required permission approvals; never counted as corrective) | UNKNOWN | count | UNKNOWN | UNKNOWN |
| Rework cycles (a return to a previously complete state because a stated requirement or acceptance criterion demonstrably failed, found by verify, Gate 2, a check, review or the agent's own check before formal verification; planned iterations and approved scope revisions are not rework) | UNKNOWN | cycles | UNKNOWN | UNKNOWN |
| Instruction conflicts encountered (an instruction found to conflict with another or to be outdated; cite the files) | UNKNOWN | count | UNKNOWN | UNKNOWN |
| Terminal status and elapsed observation time (accepted / rejected / blocked / abandoned / in progress) | UNKNOWN | status; seconds | UNKNOWN | UNKNOWN |

Record every task, including unsuccessful, blocked, abandoned and rejected ones. Ratios per accepted task use accepted tasks only and report the number of non-accepted tasks beside them. A lower time, token or intervention count is not an improvement when verification or acceptance outcomes are worse; a single run supports no causal claim.

Elapsed time includes waiting unless separately measured; record start/end timestamps with timezone in its source. Identify the operation counted for retries. Token counts do not establish charges. If a cost estimate is useful, add a separate row labeled ESTIMATE with currency, price source, assumptions, and window; do not replace actual charges with it.

Use these same fields for observed active execution and human waiting intervals, each with its own boundaries and source; leave unobserved intervals UNKNOWN. Count native CLI permission prompts separately from BOV plan-approval prompts, naming categories and the observation window. Report zero only with complete observation, otherwise UNKNOWN. Do not infer active time from wall time or assume the agent observes every operational prompt.

A zero native-permission count requires a complete operator-maintained count or CLI trace covering the permission UI. Tool results or no prompts visible to the agent are insufficient. Label partial operator observations as partial; keep the complete count UNKNOWN and separate from BOV approvals. Reference sanitized evidence rather than raw transcripts.

## Outcome and lifecycle

- **Technical outcome:** <PASS / PARTIAL / BLOCKED; select only after verification>
- **Limitations / unmet criteria / obstacles:** <details, or NONE with supporting review>
- **Plan / Design:** <task and approval reference>
- **Build / Test:** <implementation and verification references above>
- **Deploy:** NOT PERFORMED — no release action authorized by this template. <If performed, record separate authorization, target revision, verification, and rollback evidence.>
- **Maintain:** <remaining issues, owner, next action; or not applicable with reason>

### Evidence states (dimensions, not gates)

The approved `TASK.md` declares which dimensions apply. Outcomes: PASS, FAIL, PARTIAL, BLOCKED, NOT RUN, UNKNOWN, NOT APPLICABLE (with a reason). The technical outcome above stays PASS, PARTIAL or BLOCKED.

| Dimension | Outcome | Evidence reference and who ran it |
| --- | --- | --- |
| IMPLEMENTED | UNKNOWN | <diff and status> |
| VERIFIED | UNKNOWN | <verification rows; agent, human or CI> |
| INTEGRATED | NOT APPLICABLE | <reason, or evidence from the composed form such as the installed package or merged branch> |
| VALIDATED | NOT APPLICABLE | <reason, or real-world observation in the intended environment> |
| HUMAN ACCEPTED | UNKNOWN | <decision pending; see Acceptance below (human Gate 2 by default, or authorized policy where eligible)> |

## Acceptance — Gate 2 or authorized policy

- **Acceptance mode:** <human Gate 2 (default / supervised) | policy-based (delegated / standing, eligible missions only)>
- **Decision:** PENDING
- **Reviewed / accepted candidate SHA:** UNKNOWN
- **Required CI and independent review status:** <required CI run references on exact SHA; independent reviewer or N/A per policy; self-review is not independent review>
- **Human / policy / date / explicit decision reference:** UNKNOWN
- **Reason or follow-up:** <review notes, policy evaluation summary, or escalation reason>

Technical PASS alone cannot fill this decision. Under `supervised` (default) or whenever an exception occurs, record acceptance or rejection only from an explicit human decision for the reviewed revision. Under an explicit owner-approved `delegated` or `standing` policy for an eligible mission, policy-based acceptance requires all objective criteria met, exact candidate SHA pinned, required CI green, and all branch protection, security policy, and independent review requirements satisfied (self-review never counts as independent review; governance/policy changes cannot self-accept). Acceptance of an exact SHA authorizes its guarded merge and closure unless the owner withholds merge. Acceptance does not authorize push of further changes, deployment, publication, release, or paid operations. Stop for owner review unless the active authorization explicitly covers further action.

Default handoff: report evidence and stop with this decision PENDING, without an interactive acceptance prompt. Retain an explicit acceptance checkpoint when requested by the owner or required by project policy for high-risk delivery.
