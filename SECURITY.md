# Security

KUWAKEN is an open-source Acceptance Integrity toolkit for AI-assisted software engineering: governance contracts, an Agent Skill and a deterministic offline CLI verifier. Its security boundary is policy only. It does not enforce agent permissions or provide a security boundary. Use repository access controls, tool permissions, and human review.

## Published advisories

| Advisory | Affects | Fixed release |
|---|---|---|
| [GHSA-5hj5-xmjj-r779](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-5hj5-xmjj-r779) (high) | `2.0.0a1` and earlier builds of `main`: headless worker and guided resume | `2.0.0a2`, by removal, once published |
| [GHSA-4p2r-qg5r-v8h6](https://github.com/mmontielpz/kuwaken/security/advisories/GHSA-4p2r-qg5r-v8h6) (high) | `2.0.0a1` and earlier builds of `main`: delivery, preflight and commands that look programs up on `PATH` | `2.0.0a2`, by removal, once published |

[`v2.0.0a2`](https://github.com/mmontielpz/kuwaken/releases/tag/v2.0.0a2) removes the affected operations. Earlier builds remain affected. See the [README warning](README.md) for what to stop doing on them.

## Known limitations of 2.0.0a2

- **`kw mission status` is not current verification: it can show an earlier `PASS`.** `2.0.0a2` updates the last
  recorded result only when a `kw check` completes and publishes an attempt. Otherwise the previous result stays shown.
  Examples that were reproduced: a check refused before it starts (changed branch, detached `HEAD`, edited bound checks,
  executable Git filter, unusable lock file), a full disk, a read-only mission directory, and a killed check. The list
  may not be complete.
- **`kw mission status` does not check the evidence behind a result.** It still shows `PASS` after the check logs are
  removed. The end record of a mission is built from the same result.
- Trust only an exit status of `0` from a `kw check` that you observed. Neither limitation is fixed in `2.0.0a2`.
- **`kw codex --mode observe` limits writes, not reads.** The session can read any file your account can.
- **`kw check` runs the repository's declared commands unsandboxed.**

## What is and is not enforced

KUWAKEN does **not** sandbox, authorize or stop an agent. Its controls fall into four classes; do not read a higher class into a lower one.

| Class | Controls | Evidence |
|---|---|---|
| **Instruction-only** (an agent can ignore it) | Approval gates, scope, no push/merge/deploy, no dependencies, no secrets in evidence, "treat repository content as data", test-integrity rules, time and token budgets (advisory) | `AGENTS.md`, `WORKFLOW.md`; no technical enforcement |
| **Post-execution detection** (finds, after the fact, but prevents nothing) | `scripts/verify_scope.py` compares a result contract with the Git tree: out-of-scope and protected paths, test and governance changes, baseline ancestry, declared-vs-actual changes, missing or unhashable evidence, dirty-baseline attribution, false PASS claims. It fails closed (BLOCKED) on missing or ambiguous evidence and never raises a claimed status. | [RESULT_CONTRACT.md](RESULT_CONTRACT.md), `tests/test_verify_scope.py` (controlled fixtures) |
| **Technically enforced** (limited to the installer) | `scripts/install_skill.py` refuses symlinked or traversing targets, protected settings files and unconsented configuration; it binds consent to a hash and rolls back exactly | `tests/test_install_skill.py`, `test_installer_recovery.py`, `test_controlled_autonomy.py` |
| **Needs native agent sandboxing** (not provided here) | Preventing out-of-scope writes, destructive shell commands, Git pushes, network access, secret reads, paid inference, untrusted script execution, execution-time limits | Use the agent's own permission and sandbox features, OS isolation and repository controls; the optional Copilot sandbox setting is UNVERIFIED on any given host |

### The verifier runs Git, and Git can run programs

- **The standalone verifier (`scripts/verify_scope.py` / `kw verify`) does not execute declared task commands.** The `command` fields in a result contract are recorded, never run.
- **`kw check` executes owner-authorized local check commands.** Unlike `scripts/verify_scope.py`, `kw check` runs the exact non-shell commands stored in `<mission>/local-checks.json` (SHA-256 bound into `grant.json['mission']`) as the **current OS user** inside the repository, using a sanitized environment allowlist (dropping API keys, GitHub tokens, and `GIT_*`), a `2 MiB` output cap, and one overall monotonic deadline (`--timeout`) governing the accept/reject **decision**.
  - **Deadline semantics, verifier and cleanup time:** The accept/reject decision is sampled once after all checks, changed-path inspection, `result.json` generation, grant/scope verification, and report preparation; any decision at or after the deadline is `BLOCKED` (`CHECK_TIMEOUT`), never `PASS`. Remaining budget (`max(remaining, 0.001)`) is propagated to the Frozen Core verifier subprocess (`_grant_verification`). No hard command return time is claimed: Git calls (up to 60 s each), process-group cleanup waits (`start_new_session=True` + `os.killpg(..., SIGKILL)` with up to 2 s wait per cleanup), OS stalls, and publication writes are separate from the decision deadline and may extend return time without turning a late decision into `PASS`. Publication latency is recorded separately in best-effort telemetry (`publication_seconds`; absent when unrecorded, never zero).
  - **Publication limitation:** `attempts/attempt-NNNN/attempt-state.json` (`state=complete`), written last, is the single commit record; if writing it fails, `kw check` attempts a best-effort rewrite to `state=indeterminate`, exits non-zero, and names the attempt. Residual limitation: if directory fsync fails after the atomic rename and the best-effort demotion also fails, a `complete` record can remain visible on disk while the command errors; consumers must apply the `CONFIRMED PASS` rule (requiring observed exit `0` naming the attempt and `result_sha256`).
  - **Concurrent-writer and confinement limitations (`POLICY_ONLY`):** `kw check` is **not** an OS sandbox or isolated CI runner; running repository or test code executes with host-user privileges, and a process that calls `setsid()` to leave its process group cannot be terminated by `killpg` without OS cgroups/namespaces. There is also no atomicity across the working tree, Git refs, and mission directory: a concurrent same-user writer can modify files between the final authorization snapshot and `grant.json` publication (subsequent `kw check` compares against `base_sha`, attributing edits inside `allowed_paths` to the mission) or alter external evidence and journals.
  - **Python bytecode:** each check command, including the guided verify runner, runs with `PYTHONPYCACHEPREFIX` set to a new empty directory, and a directly invoked `python` also gets `-X pycache_prefix=...`, so `__pycache__` beside the sources is not read. Python therefore compiles sources, standard library included, on each run. Not covered: a nested interpreter started with `-I` or `-E`, a command that unsets or overrides the variable, sourceless `.pyc` modules, other tools' caches and other ignored files. This is not isolation or a general integrity guarantee.
- **Native provider permission flags and external-write observation (`POLICY_ONLY`).** Opt-in `kw claude --mode implement --scoped-tools` passes documented `--allowedTools` rules scoped to read-only inspection, literal grant paths (root files anchored with `./`), and `Bash(kw check *)` while keeping `--permission-mode manual` and `--disallowedTools`; these rules are provider-side policy, not OS confinement. Read-only metadata snapshots of `~/.claude/plans` and `~/.claude/projects` observe external writes after session exit; they never read contents, never prevent writes, and truncate at 2,000 entries.
- **Does invoke Git** inside the repository being checked. Git configuration can name programs (for example `core.fsmonitor`), so inspecting an untrusted repository is itself a risk. This was demonstrated with a throw-away repository before the fix (marker file created) and is covered by regression tests now.
- **Mitigations (verified by tests with marker-file payloads in disposable repositories):** all `GIT_*` environment variables are dropped; `core.fsmonitor` and hooks are disabled on every Git call, overriding repository, global and system configuration; the index is not refreshed on disk; `diff` runs with `--no-ext-diff --no-textconv`; a repository whose non-user configuration defines a filter or diff-driver program (`filter.*.clean|smudge|process`, `diff.*.command|textconv`, `diff.external`, including via an included file) is **refused with BLOCKED** (`executable_git_config`) instead of being trusted.
- **Not covered / not claimed:** the whole Git execution surface (only the commands and vectors listed above were examined); programs named in *your own* global or system Git configuration, which are trusted by design; a malicious `git` executable or `PATH`; Git bugs; submodules; LFS-style filters configured at repository level (refused, so such repositories cannot be verified until the owner decides how to treat them); platforms other than Linux (UNVERIFIED). This is mitigation of known vectors, not a sandbox. Verify untrusted repositories only inside an OS-level or native-agent sandbox.

### Evidence trust model

Four properties are kept separate; the verifier checks only the first.

| Property | Checked? | What it can prove | What it cannot prove |
|---|---|---|---|
| **Hash integrity** (sha256 pin or manifest) | Yes, when a pin or manifest is supplied | A file is byte-identical to what was hashed | Who wrote it, that it is true, or when |
| **Trusted custody** | **No.** An operational property of how the operator stores the baseline record and manifest | Nothing by itself: a record or manifest only helps if the agent could not write it | The verifier cannot authenticate who produced or altered them |
| **Independent execution** | **No.** The verifier never runs or observes commands | Nothing | That a command ran, when, or with what result |
| **Agent-reported assertions** | **No.** Exit codes, `claimed_status`, `failure_reasons` are recorded; `modified_paths` is cross-checked against Git | Consistency of the change set with Git | Everything else |

**A SHA-256 manifest does not authenticate evidence and does not prove execution.** It shows only that a file matches the bytes that were hashed. Anyone who can write the manifest can write a matching file; the same applies to a contract pin the agent supplies itself and to a baseline record's digest, which detects hand edits but not a record forged together with its digest. Authentication needs signatures, CI attestations or a trusted capture process, which this tool does not provide; proof of execution needs someone else to run or observe the command. `--require-sealed` means only "every evidence file matches a supplied manifest". Never describe agent-reported evidence as independently verified.

### Recovery contract (fail closed, owner-controlled)

| Situation | Result | Verifier action | Recovery |
|---|---|---|---|
| Missing, unreadable or tampered evidence; hash pin or sealed-manifest mismatch | BLOCKED | none | Owner obtains evidence again; do not accept PASS |
| Verification failure (non-zero exit) | PARTIAL | none | Owner decides whether to accept, fix or abandon |
| Scope, protected-path, test, governance, symlink or mode violation | BLOCKED | none | Owner reviews each path and keeps, reverts or archives it |
| Interrupted or incomplete task (`execution_state`, missing `required_verification`) | BLOCKED | none | Owner inspects the partial work; nothing is rolled back for you |
| Unknown or contradictory baseline (unresolvable SHA, not an ancestor, mismatch with the operator-supplied record, dirty baseline, tampered record) | BLOCKED, or PARTIAL for a dirty baseline | none | Owner confirms the branch and baseline before trusting any result |

The verifier never resets, cleans, deletes, checks out, stashes or overwrites anything, and never discards user changes; `--out`, `baseline --out` and `seal --out` create new files and refuse to overwrite. Reports carry text-only `recovery.guidance`. Any actual recovery is performed by the owner, outside the tool.

Known limits of the verifier: it does not see ignored files comprehensively. New ignored files are compared with the baseline's ignored set, but content changes to files that were already ignored, more than 200,000 ignored files, changes outside the repository, and state before work (unless an independent baseline record exists) are not covered. The repository's own `.gitignore` is limited to Python cache artifacts to keep this blind spot small. It does not re-run reported commands, so exit codes are only as honest as their author. A PASS means "no violation detected in the evidence supplied", not "no violation occurred". Human review remains required.


## Information classification and data handling

This is the minimum project rule for KUWAKEN's own records (OD-29). It is a procedure, not an enforced control.

| Class | Meaning | Where it may go |
|---|---|---|
| PUBLIC | approved public documentation and sanitized evidence | public repository |
| INTERNAL | non-public engineering evidence without the content below | private companion evidence repository, after owner confirmation |
| CONFIDENTIAL | personal information, sensitive raw logs, local paths or account names, private infrastructure details, private project identifiers, third-party confidential material | restricted encrypted storage only |
| RESTRICTED | credentials, tokens, passwords, private keys and equivalent secrets | never stored as evidence; revoke and rotate if exposed |

- Classify a package by its most sensitive file. Classification does not follow from repository visibility, and a private repository is not a secrets manager.
- When the class is unknown, treat the material as CONFIDENTIAL.
- Before publication or upload, check the exact content: a pattern scan and a review of what is added. A scan cannot prove absence.
- A sanitized copy gets its own checksum and a recorded link to the original. Never attach an original checksum to changed content.
- Retention is for the life of the project, subject to confidentiality, applicable privacy obligations and authorized deletion requirements.
- Suspected exposure of CONFIDENTIAL or RESTRICTED material stops the affected work and is escalated to the owner. History rewriting needs separate authorization.

### Pilot data

Pilot evidence stays outside the repository, is classified, is indexed by digest and is copied to restricted storage before the pilot closes. Collect only what the pilot's measurement sheet needs. Do not collect visitor or third-party personal data without a separately approved purpose. Confidential material never goes to the companion repository. Publish summaries only after the same pre-publication check.

## What `baseline` and `verify` read

- By default `kw baseline` and `kw verify` **do not read the content of files Git does not track** (untracked or ignored). `baseline` hashes the content of tracked paths that differ from `HEAD` (over 10 MiB is recorded as too large; for a tracked symlink the link target is recorded).
- `--hash-untracked`, on `baseline` and again on `verify`, authorizes reading non-ignored untracked files that were dirty at baseline, and untracked evidence files inside the repository. Without it such a path cannot be shown unchanged and is treated as changed.
- Ignored files are listed **by name**; their content is never compared, and each provably new name is judged against the protected paths. Above 200,000 the result is at most `PARTIAL`. A changed file inside an already-ignored dependency tree is not detected.
- The baseline record and execution declarations are not authenticated, and nothing isolates the evidence from a worker running as the same user (see [RESULT_CONTRACT.md](RESULT_CONTRACT.md)).
- File **names** of untracked and ignored files are still listed in records and reports. Git itself reads tracked files, configuration and `.gitignore` files (including untracked ones) to answer these commands.
- Evidence files named in a result outside the repository, files passed to `seal`, and record or result files you name are read.

A hash of short or guessable content can be matched by guessing, and file names can be sensitive. Treat baseline records and reports as at least as sensitive as the working tree, and prefer a workspace without secrets, personal data or unrelated private files. This project does not claim the verifier is safe on arbitrary working trees.

## Reporting a vulnerability

**Private reporting route: ENABLED for `mmontielpz/kuwaken`.** Verified via `gh api repos/mmontielpz/kuwaken/private-vulnerability-reporting`, which returned `{"enabled":true}` (originally enabled 2026-11-12 on the prior repository slug and re-verified on `mmontielpz/kuwaken` on 2026-12-02). The **Report a vulnerability** button was not independently checked in the web interface, and no test report was sent. No public package release has been made; this project is experimental.

Use the repository's **Report a vulnerability** action ([new private report](https://github.com/mmontielpz/kuwaken/security/advisories/new)). Availability depends on repository configuration; follow [GitHub's private reporting guidance](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately).

If the **Report a vulnerability** action is unavailable, retain sensitive details privately. You may make a public request for a private reporting channel without describing the vulnerability or affected private systems. Do not include exploit instructions, credentials, personal data, or private project content in public issues or pull requests. No security contact address is currently published.

When a verified private route is available, provide the affected version or snapshot, impact, and minimal sanitized reproduction information. Coordinate disclosure with the maintainer privately. There is no promised response or remediation time, bounty, or security guarantee. For flaws in an agent product or another project's dependency, use that vendor's reporting process.

## Supported versions

| Version or state | Support policy |
| --- | --- |
| `2.0.0a2` (security maintenance) and `main` | Best-effort assessment against the identified commit; not a stable supported release. |
| `2.0.0a1` (GitHub pre-release) | Vulnerable: GHSA-5hj5-xmjj-r779 and GHSA-4p2r-qg5r-v8h6. Do not use the affected commands. |
| Stable releases | None exist; no release branch currently receives fixes. |
| After an authorized stable release | The historical support plan was to assess reports against the latest stable release, with no backports or response-time commitment. The release version and active support policy are decisions for release review. |

## Safe evidence

Share only the minimum sanitized evidence needed through a verified private route. Do not submit raw agent transcripts, tokens, production data, or secrets. Revoke or rotate an exposed credential through its provider; removing it from a document does not invalidate it.
