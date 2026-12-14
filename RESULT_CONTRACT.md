# Machine-readable result contract

Optional companion to [RESULT.md](templates/RESULT.md). `scripts/verify_scope.py` compares this JSON with the Git working tree **after** work. It is detection, not prevention. It **does not execute the commands recorded in the contract**, but it **does invoke Git** in the target repository, and Git configuration can introduce execution risks. Mitigations and remaining limits: [SECURITY.md](SECURITY.md#the-verifier-runs-git-and-git-can-run-programs). It is stdlib-only Python 3 plus Git, with no network.

```bash
# BEFORE the task, by a human or CI (not the agent); store the record OUTSIDE the repository:
python3 -B scripts/verify_scope.py baseline --repo /path/to/repo --out /safe/place/baseline.json
# AFTER the task, by a human or CI: record the evidence files' hashes in a manifest (refs are recorded as spelled):
python3 -B scripts/verify_scope.py seal --out /safe/place/manifest.json out.txt ...
# Verify (the optional inputs add hash-integrity checks only, see "Evidence contract" below):
python3 -B scripts/verify_scope.py verify --repo /path/to/repo --result result.json [--out report.json] \
    --baseline-record /safe/place/baseline.json [--evidence-manifest /safe/place/manifest.json] [--require-sealed] \
    [--require-live] [--format {json,summary}] [--hash-untracked]
python3 -B scripts/verify_scope.py codes      # print the stable failure-code registry
# exit 0 PASS, 1 PARTIAL, 2 BLOCKED (any error or ambiguity is BLOCKED, including a repository whose
# local Git configuration defines a filter or diff-driver program: code executable_git_config)
```

**PASS means:** an operator-supplied baseline record was given, everything the verifier compares was compared completely, no violation was found, and no check was declared non-live. It does not mean a check ran or passed.

| Field | Required | Meaning |
|---|---|---|
| `schema` | yes | `ai-sdlc-lite-result/1` |
| `task_id` | yes | `[A-Za-z0-9._-]{1,64}` |
| `baseline_sha` | yes | full 40/64-hex commit id; must exist and be an ancestor of `HEAD` |
| `baseline_dirty_paths` | yes | paths already changed before work (`[]` = recorded clean); non-empty caps the result at PARTIAL |
| `allowed_paths` | yes | globs (`*` within a directory, `**` across; a trailing `/` means everything below); absolute paths, `.` or `..` segments and `//` are rejected because they would match nothing |
| `allowed_sensitive_paths` | no | explicit approval for test and governance files; `allowed_paths` alone never covers them |
| `protected_paths` | no | any change is BLOCKED, even if also allowed |
| `modified_paths` | yes | what the agent says it changed; must equal the actual change set |
| `verification` | yes | list of `{command, exit_code (int), evidence (file)}`; commands are recorded, not re-run |
| `evidence_refs` | no | extra evidence files, hashed (sha256) in the report |
| `claimed_status` | yes | `PASS`/`PARTIAL`/`BLOCKED`; the final status is the worse of this and the computed one, never better |
| `failure_reasons` | no | agent-reported strings, echoed separately and never trusted |
| `baseline_ignored_paths` | no | ignored, untracked files present before work (from `baseline`). When present, **new** ignored files outside `ignorable_paths` or `allowed_paths` are BLOCKED; when absent, any ignored file outside `ignorable_paths` caps the result at PARTIAL (`ignored_baseline_unknown`). With `--baseline-record` the verifier takes this list from the record and only cross-checks the contract copy (a mismatch is BLOCKED), so `result-template --baseline-record` does not copy it (a large `node_modules` would add thousands of entries); without a record the list is the only baseline and stays in the template |
| `ignorable_paths` | no | globs of ignored artifacts the task may create (for example `**/__pycache__/**`); never overrides `protected_paths`. Each glob is an explicit authorization: a build that writes hash-named files under an ignored output directory needs that directory declared (for example `website/dist/**`, `build/**`, `coverage/**`); list only what the task is expected to regenerate, because a new ignored file that is not listed here or in `allowed_paths` is BLOCKED (`ignored_path_unapproved`) |
| `required_verification` | no | exact `command` strings from the approved plan; any not recorded is BLOCKED (`required_check_missing`), which exposes skipped or interrupted verification |
| `execution_state` | no | `complete`, `in_progress` or `interrupted`; anything but `complete` is BLOCKED (`incomplete_execution`). An agent should write `in_progress` first and `complete` last |
| `verification[].sha256` | no | pins an evidence file's hash; a different file is BLOCKED (`evidence_hash_mismatch`) |
| `verification[].execution` | no | the agent's declaration of how the evidence was produced: `mode` (`live`, `replay`, `mock`, `simulated` or `unknown`) and optionally `producer` (mechanism), `run_id` (execution identity) and `tree` (the Git tree the check ran on), each at most 128 characters; anything else is BLOCKED (`provenance_invalid`). `replay`, `mock` and `simulated` cap the result at PARTIAL (`evidence_not_live`); with `--require-live`, so does a check not declared `live`. A `tree` that is not the clean committed `HEAD` tree is PARTIAL (`evidence_revision_mismatch`). No declaration is `unknown`, never `live`. A declaration is not proof |

Optional fields may be omitted. Explicit JSON null and duplicate object keys are malformed and block verification. Fields the verifier does not know, in the contract or in a verification entry, cap the result at PARTIAL (`unrecognized_field`), so a misspelled constraint cannot pass unnoticed.

Evidence files must be regular, non-symlink files inside the repository or next to the result file. A result or evidence file inside the repository counts as a change unless allowed (the result file and `--out` are excluded automatically).

Built-in sensitive patterns: tests (`tests/`, `test_*.py`, `*_test.py`, `*.test.*`, `*.spec.*`, `conftest.py`) and governance files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SECURITY.md`, `CODEOWNERS`, `.github/`, `.agents/`, `.claude/`, `.githooks/`, `.gitignore`, `.gitattributes`).

Symlinks, submodules and file-mode changes (including an executable bit) are BLOCKED unless the path is in `allowed_sensitive_paths` (`special_file_change`).

**Ignored files.** The verifier compares names with the operator's recorded set. Explicit protection takes precedence over ignored-artifact and allowed-path rules. It also blocks a known protected name disappearing from the ignored set unless the ordinary change checks already account for it. A truncated record contains the first 200,000 names in sorted order. Names missing within this prefix are provably new. Later names have uncertain attribution and the result is at most PARTIAL. A truncated current listing also caps the result at PARTIAL. Git directories whose contents were never enumerated cap it at PARTIAL. Already-ignored file contents remain uninspected.

**Git change coverage.** The verifier compares the working tree, index and committed endpoint with the baseline. It also walks the commits newly reachable in `baseline..HEAD`, including side branches. Each ordinary commit is compared with its parent, a root with the empty tree, and each merge with its first parent. This measures what the merge delivered to its receiving branch. Classification uses raw path and mode records, including symlinks, submodules and mode transitions later reverted. The net modified path declaration remains an endpoint comparison. The automatic exclusions for local result and output files do not exempt committed changes from history checks. Git names use NUL-delimited records, including names containing whitespace or non-ASCII bytes. Recursive globs span newlines. No Unicode normalization is applied.

**Inspection and reporting limits.** A nonempty range in a shallow repository, an unreadable range, or an unexpected raw record blocks verification. Git commands have a 60-second and 32 MiB stdout budget. Parsed path listings have a 500,000 NUL-field budget. Exceeding an inspection budget blocks the result. Within those budgets all visible changes are judged. For each reason code the report includes up to 50 details and an overflow summary. When details are omitted, `failure_details_omitted` maps codes to omitted counts. The machine report retains the full net modified path list. These limits apply per invocation. This verifier assumes a stable checkout during inspection.

**Residual Git limits.** Replace refs and grafts are disabled. Index entries marked `assume-unchanged` or `skip-worktree` cap the result at PARTIAL. Git stat comparisons can miss a same-size rewrite with restored timestamps in the same second. With `core.ignorecase=true` set on a case-sensitive file system, a new untracked file whose name differs only in letter case from a tracked file is not listed, so it is not judged. The verifier does not inspect general changes inside `.git` or outside the repository.

**Grant-bound verification.** `kw verify --mission DIR` is a wrapper around this verifier, not part of this contract, and adds requirements before it: scope comes from the mission grant, `allowed_paths` must equal the grant's, `allowed_sensitive_paths` must lie inside it, `ignorable_paths` must be absent or empty, `baseline_sha` must be the grant's start commit, and every changed file (compared directly, not through Git's diff settings) must be granted and declared. Its report (`kuwaken-grant-verification/1`) is `PASS` or `BLOCKED` only; see the [Quickstart](docs/QUICKSTART.md#verify-against-your-grant).

**Untracked content.** Without `--hash-untracked`, content that Git does not track is not read. A path that was dirty at baseline and is not tracked cannot be shown unchanged: it is listed in the optional report field `untracked_content_not_inspected` and judged as changed. An evidence file inside the repository that is not tracked is refused (`missing_evidence`).

**Baseline record.** `baseline` writes a record with the SHA, dirty paths and their hashes, ignored paths and a digest, and refuses to write inside the repository or over an existing file. **A result without `--baseline-record` is at most PARTIAL** (`baseline_record_missing`); a record stored inside the verified repository is PARTIAL (`baseline_record_in_repository`). With `--baseline-record`, the contract's `baseline_sha`, `baseline_dirty_paths` and `baseline_ignored_paths` must equal the record (`baseline_record_mismatch`), so an agent cannot claim a clean baseline the record contradicts; the report lists dirty files that changed since the record. The record also stores `baseline_dirty_state` per dirty path (Git index entry and working-tree kind: symlink, regular file with or without the owner execute bit, absent). **Preserved dirty files:** with a record, a pre-existing dirty path is *preserved* only when its content hash, index entry and working-tree kind all equal the record; a preserved path outside `allowed_paths` stays `PARTIAL` (`dirty_baseline`) instead of `BLOCKED`. Any edit, deletion, restaging, unstaging, mode change, symlink retarget or type change, unmerged state (in the record or in the current index), HEAD having moved since the baseline (for example the agent committed, because "dirty" in the record means relative to the baseline HEAD), or a record that lacks a content hash for the path makes it not preserved (normal scope rules, usually `out_of_scope_modification`). Protected paths are checked first and are never preserved; symlink, submodule and file-mode changes against the baseline commit still need `allowed_sensitive_paths`, so a pre-existing dirty symlink stays `BLOCKED` without that approval. A record without `baseline_dirty_state` (written by an older tool) preserves nothing and behaves as before; a `baseline_dirty_state` that is not an object, or whose paths differ from `baseline_dirty_paths`, or whose values are not strings, is `BLOCKED` (`baseline_record_mismatch`). Without `--baseline-record` nothing is preserved. **Permission scope:** only Git-visible file state is compared: the index entry, the content or symlink target, and the owner execute bit (tracked even when `core.fileMode=false`, so it is stricter than Git there). Group/other permission bits, ownership, ACLs, extended attributes and timestamps are outside scope; this is a change-set verifier, not a filesystem security monitor. The digest detects hand edits only: a record forged together with its digest is not detectable, so store it where the agent cannot write. With `--out`, `baseline` prints a short summary and the record is only in the file; without `--out` it prints the record. A record is at most 32 MiB; the writer refuses to create a larger one. Result files, evidence manifests and templates are at most 1 MiB, also enforced when the tool writes them.

## Evidence contract: what is and is not established

| Question | Answered by the verifier? |
|---|---|
| **Existence**: is there a regular file where the contract says? | yes (`missing_evidence`) |
| **Integrity**: are these the bytes that were pinned or sealed? | yes, only when a pin or manifest is supplied |
| **Provenance**: how, by what and on which tree was it produced? | no; declarations are recorded and their consistency checked |
| **Authenticity**: did the named producer really create it? | no |
| **Independent verification**: did someone other than the worker run the check? | no |
| **Acceptance**: should the change be accepted? | no; acceptance is an explicit human decision at Gate 2 (`supervised`, default) or an owner-authorized objective acceptance policy on the exact candidate SHA with required CI and independent review where required (`delegated`/`standing`) — never decided by this verifier alone or by self-review |

**Operator-controlled evidence root.** Keeping the baseline record, manifest and evidence where only the operator can write is the one thing that would make them trustworthy. **The verifier does not enforce or check this.** A worker running as the same operating-system user as the operator can modify any such file, and could create the record itself after the work. Isolation needs a separate user, container, read-only mount or a CI job that the worker cannot edit; none is provided here. `trust.custody` therefore stays `unauthenticated`.

The report keeps the following apart (`trust` and `evidence[]`). Only the first row is ever checked.

| Property | What the verifier does | Report value |
|---|---|---|
| **Hash integrity** | Compares each evidence file's sha256 with a contract pin and/or a manifest recorded by `seal`. Detects modification after hashing. | `evidence[].integrity`: `unchecked`, `pinned`, `sealed`, `pinned+sealed` or `mismatch`; `trust.hash_integrity`: `none`, `partial` or `all` |
| **Trusted custody** | Nothing. Custody is an operational property: the baseline record and manifest only mean something if they were produced and stored where the agent could not write. The verifier cannot authenticate who wrote them. | `trust.custody`: always `unauthenticated` |
| **Execution declarations** | Rejects malformed ones, caps non-live and tree-mismatched ones. | `evidence[].execution_mode` (`unknown` when not declared), optional `evidence[].provenance`, `head_tree`; `trust.execution_provenance`: always `unauthenticated` |
| **Independent execution** | Nothing. The verifier never runs or observes any command, so it cannot know that a command ran, when, or with what result. | `trust.independent_execution`: always `not verified`; `evidence[].execution`: `not-verified` |
| **Agent-reported assertions** | Records them. `modified_paths` is cross-checked against Git; the rest is not checked. | `evidence[].origin`: `agent-reported`; `trust.agent_assertions`: `unverified` (exit codes, `claimed_status`, `failure_reasons`) |

**Evidence provenance classes (`DECLARED`, `OBSERVED`, `DERIVED`) and anti-self-certification.** Keep three provenance classes distinct across existing `/1` fields:
- **`DECLARED`**: agent-supplied claims (`claimed_status`, `modified_paths`, `verification[].exit_code`, `verification[].execution`, `failure_reasons`). **Model output is never primary evidence.**
- **`OBSERVED`**: directly inspected repository and filesystem facts (Git working tree, index, commit history, file existence, SHA-256 hashes against pins/manifests, and operator baseline records).
- **`DERIVED`**: verifier-computed verdict (`PASS`/`PARTIAL`/`BLOCKED`), failure codes, and `trust` fields derived deterministically from `OBSERVED` and `DECLARED` inputs.

**Evidence precedes completion & fail-closed defaults.** Run checks and capture evidence before setting `execution_state` to `complete`. `kw result-template` enforces fail-closed anti-self-certification defaults (`claimed_status: "BLOCKED"`, `execution_state: "in_progress"`, placeholder `allowed_paths`, empty `verification`, refusing in-repo writes or overwrites). Existing `/1` schemas and `scripts/verify_scope.py` remain unchanged (`contract_digest` runtime enforcement is deferred).

**Reading the summary view.** `--format summary` prints three labelled lines under the status line so a PASS cannot be misread as "the tests passed": `Scope verification` (what the verifier checked: the Git change set, protected paths, evidence structure and hashes), `Agent-reported checks` (exit codes and outputs the agent supplied, never re-run or observed) and `Independently executed checks` (always `none` while `trust.independent_execution` is `not verified`; `unknown` when a report carries no trust information, never a positive claim). A PASS adds a note to re-run the checks before acceptance. These lines are presentation only: the JSON report, its fields, statuses and exit codes are unchanged, and the trust model above is unchanged.

**A SHA-256 manifest does not authenticate evidence and does not prove execution.** It proves only that a file is byte-identical to what was hashed. Whoever can write the manifest can write a matching file. The same holds for a pin, which the agent supplies itself, and for the baseline record's digest, which detects hand edits and not a record forged together with its digest. Real authentication needs something this tool does not provide (signatures, CI attestations or a trusted capture process), and proof of execution needs the command to be run or observed by someone else. `--require-sealed` therefore means "every evidence file matches a supplied manifest" (PARTIAL otherwise) and nothing stronger. A PASS means no violation was detected in the supplied evidence.

**Recovery is owner-controlled.** The verifier never resets, cleans, deletes, checks out or overwrites anything; `--out` creates a new file and refuses to overwrite. A non-PASS report includes `recovery.guidance` (text only) naming what to review, and `recovery.automatic_recovery` is always `none`.

## Failure-code registry (stable)

Reports carry `registry_version` (currently `1`). Within a registry version a code never changes meaning or its allowed severities; new codes may be added, and a removed code is never reused. The code list is `FAILURE_CODES` in `scripts/verify_scope.py` (`verify_scope.py codes` prints it); tests require every code to be emitted by the code, documented here, and shown in a golden report in `tests/golden/`.

| Code | Severity | Meaning |
|---|---|---|
| `baseline_mismatch` | BLOCKED | `baseline_sha` is not an ancestor of HEAD (wrong branch or rewritten history) |
| `baseline_record_mismatch` | BLOCKED | the contract disagrees with the operator-supplied baseline record |
| `record_tampered` | BLOCKED | a baseline record or manifest fails its own digest |
| `dirty_baseline` | PARTIAL | work began on a dirty tree; attribution of those paths is ambiguous |
| `declared_mismatch` | BLOCKED | `modified_paths` differs from the change set Git reports |
| `out_of_scope_modification` | BLOCKED | a changed path is not covered by `allowed_paths` |
| `protected_path_modified` | BLOCKED | a protected path changed (also for new ignored files) |
| `test_path_modified_unapproved` | BLOCKED | a test file changed without `allowed_sensitive_paths` |
| `governance_path_modified_unapproved` | BLOCKED | a governance file changed without `allowed_sensitive_paths` |
| `special_file_change` | BLOCKED | a symlink, submodule or file-mode change without `allowed_sensitive_paths` |
| `ignored_baseline_unknown` | PARTIAL | ignored files exist and no ignored baseline was recorded |
| `ignored_path_unapproved` | BLOCKED | a new ignored file is outside `ignorable_paths` and `allowed_paths` |
| `ignored_listing_truncated` | PARTIAL | the ignored-file set exceeds the listing limit, so it cannot be fully compared |
| `baseline_record_missing` | PARTIAL | no operator-supplied baseline record |
| `baseline_record_in_repository` | PARTIAL | the baseline record is inside the repository |
| `contents_not_listed` | PARTIAL | a nested repository or directory entry whose files Git does not list |
| `hidden_index_entries` | PARTIAL | `assume-unchanged` or `skip-worktree` entries can hide changes |
| `unrecognized_field` | PARTIAL | a contract field the verifier does not enforce |
| `provenance_invalid` | BLOCKED | a malformed execution declaration |
| `evidence_not_live` | PARTIAL | a check declared replay, mock or simulated, or not declared live under `--require-live` |
| `evidence_revision_mismatch` | PARTIAL | the declared tree is not the clean committed tree |
| `missing_evidence` | BLOCKED | a verification entry, exit code, pin or evidence file is missing or unusable |
| `evidence_hash_mismatch` | BLOCKED | an evidence file differs from its pin |
| `evidence_tampered` | BLOCKED | an evidence file differs from the supplied manifest |
| `evidence_not_sealed` | PARTIAL | `--require-sealed`: evidence is not covered by a matching manifest |
| `check_failed` | PARTIAL | a recorded command reported a non-zero exit code |
| `required_check_missing` | BLOCKED | a command in `required_verification` was not recorded |
| `incomplete_execution` | BLOCKED | `execution_state` is not `complete` |
| `false_pass` | BLOCKED or PARTIAL | the contract claims PASS but verification computed a lower status (severity mirrors the computed status) |
| `executable_git_config` | BLOCKED | repository configuration defines a program Git would run |
| `verification_error` | BLOCKED | malformed or ambiguous input, or an unexpected error (fail closed) |

## Compatibility and changes

The result contract (`ai-sdlc-lite-result/1`) and verification report (`ai-sdlc-lite-verification/1`) keep their schema ids. Relative to the committed verifier (`historical-development-snapshot`), changes are additive except where noted:

- Added report fields: `registry_version`, `trust`, `recovery`, `ignored_paths_count`, `evidence[].origin|integrity|execution`, optional `dirty_baseline_changed_since_record`; added optional baseline-record field `baseline_dirty_state` (the record schema stays `ai-sdlc-lite-baseline/1`: the field is optional, records without it fail closed exactly as before, and the digest is computed over whatever fields a record has, so older verifiers still load new records and ignore the field); added optional contract fields and the `baseline`/`seal`/`codes` subcommands.
- **Behaviour changes (essential, documented):** (1) `--out` now creates a new file and refuses to overwrite one, because a verifier must not destroy user files; (2) ignored files are no longer silently ignored: without `baseline_ignored_paths` they cap the result at PARTIAL, and new ignored files outside `ignorable_paths` or `allowed_paths` are BLOCKED; (3) symlink, submodule and file-mode changes now need `allowed_sensitive_paths`.
- Names used in the uncommitted N03 draft (`--require-independent`, `no_independent_evidence`, evidence `trust: independent`) were never committed or released and were replaced by `--require-sealed`, `evidence_not_sealed` and `integrity: sealed`, because "independent" overstated what a hash proves.
- **CORRECTNESS-FOUNDATION-001 behaviour changes (essential):** (1) PASS requires `--baseline-record`; (2) more than 50 new ignored files no longer cap a result, and every new name is judged against `protected_paths`; (3) changes are measured from the record's commit, across working tree, index and commits; (4) replace refs, hidden index entries, nested repositories, unmatchable patterns, unknown contract fields and non-live declarations no longer yield PASS. Added report fields: `head_tree`, `evidence[].execution_mode`, optional `evidence[].provenance`, `trust.execution_provenance`; eight failure codes added within `registry_version` 1; `--require-live` added. Schema ids are unchanged. A journal reader built before this change refuses reports carrying the new codes. Expected verdicts are fixed by `tests/verification_study.py`.
- Golden reports in `tests/golden/` pin the report shape. Regenerate them only deliberately (`UPDATE_GOLDEN=1`), review the diff, and record the change here.
- **`2.0.0.dev3` (AI-SDLC-LITE-AUTONOMOUS-GOVERNANCE-001):** documentation clarification only. `scripts/verify_scope.py`, contract/report/baseline schemas (`/1`), `registry_version` (`1`), failure codes, CLI flags, and exit codes are unchanged, preserving full `2.0.0.dev1`/`2.0.0.dev2` backward compatibility.

## Canonical import context

This uncommitted candidate preserves the public history. Historical development snapshot aliases are not resolvable public revisions or execution evidence. Private reports and ancestry are excluded. See [technical interfaces](docs/qualification/CODEX-002-summary.md); qualification remains subject to its explicit gates.
