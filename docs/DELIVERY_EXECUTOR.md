# Git Delivery Executor (V2-04F)

Reconstructed from V2-04E and mission AI-SDLC-LITE-V2-04F-CODEX-CLI-001;
this is not a recovery of isolated commit 29d98d0.

`kuwaken.delivery_executor.Executor(repo, plan, approve, journal, remote=None)`
consumes the unchanged `ai-sdlc-delivery/1` sealed plan. The offline commands
`delivery plan|verify|report` remain read-only. A separate `delivery execute`
command performs a local stage and commit only: the plan's operations must be
exactly `commit`, commit signing must be `forbidden`, remote operations are
refused, and a `YES` approval typed at a trusted terminal is required.
`delivery recover` remains observe-only. The separate `delivery execute --native`
mode described below connects the existing executor to Git and GitHub CLI. It
does not invoke an AI model, merge, or retry ambiguous mutations.

The host invokes `commit()`, `push()` or `pull_request()`. Each mutable operation
(stage, commit, push, PR creation) requires a separate trusted approval callback
returning exactly True for an intent binding operation, plan digest, repository,
HEAD SHA and authorized files. A JSON authorization reference or digest is never
an approval. The digest binds all remote and PR metadata as well as local inputs.

## Trusted host boundary

The host must provide exclusive repository access, a trusted Git executable on
PATH, a human approval callback, and a durable journal. Its `read(key)` returns
None for absent entries; `write(key, value)` must persist atomically before
returning. Store the journal outside the sealed repository inventory, bind its
ownership to the operator, and retain it across process restarts. Do not use an
in-memory journal for actual delivery. Failure to persist must raise and prevent
the mutation. This library does not implement a journal storage service or locks.
Concurrent hostile writers are outside the supported model.

The optional trusted remote backend implements:

- `ref(destination, ref)`: exact SHA or None for verified absence; errors raise.
- `push(destination, ref, sha, expected)`: atomically check expected remote state,
  enforce a normal non-force fast-forward/create, perform at most one attempt.
- `find_pr(identity)`: None for verified absence or the exact identity dictionary;
  reject duplicates, authenticate repository identity, and raise on unknown state.
- `create_pr(identity)`: create the specified draft/title/body/base/head/HEAD SHA
  once, without retries; authenticate the repository and validate the result.

Identity includes repository, head branch, head SHA and all planned PR metadata.
The backend must prevent duplicates on concurrent creation, never merge, never
force push, never log credentials, and expose no raw credential-bearing errors.
This is a trusted capability boundary, not a sandbox for arbitrary backend code.
The default library entry points still refuse plans requiring signing or CI
(`SIGNING_UNSUPPORTED`, `CI_UNSUPPORTED`). The opt-in CLI observes CI separately.
The deterministic tests qualify local and simulated behavior. Live hosted
permissions and enforcement depend on the operator's exact context.

## Verification and recovery

Execution reuses planner configuration, environment, path and full inventory
checks. It rejects active Git operations, shallow repositories, replacement refs,
attributes and hooks. Child Git receives a minimal environment, disabled system
and global config, disabled hooks and prompts, and no inherited credentials.
Only literal authorized paths are staged; the index must initially be empty.
Before requesting stage approval and again before staging and committing (in
both direct and native-adapter commit paths), the executor validates
Git-status-observable working-tree cleanliness via
`git --no-optional-locks status --porcelain=v1 -z --untracked-files=all`.
Valid non-unmerged porcelain v1 status records (tracked modifications,
additions, deletions, typechanges `T`, dual-path index renames/copies `R`/`C`,
intent-to-add, and untracked `??`) must be a subset of `authorized_files`.
Any Git-status-observable path outside `authorized_files`, any intentionally
refused record (unmerged conflict pairs `DD`/`AU`/`UD`/`UA`/`DU`/`AA`/`UU`,
unexpected `!!` ignored markers, or unsupported worktree ` R`/` C` codes), or
any malformed, impossible (such as `MU`), or unterminated porcelain output
fails closed with `WORKTREE_CHANGED` (Git execution or UTF-8 decode errors fail
closed with `GIT_FAILED`, `GIT_OUTCOME_UNKNOWN`, or `GIT_OUTPUT_INVALID`).
`INDEX_NOT_EMPTY` retains precedence when unrelated entries are already staged,
ignored files outside `authorized_files` remain unflagged by `git status`, and
authorized untracked files remain permitted.

This check establishes execution-time, Git-status-observable cleanliness
admission before staging and committing; it does **not** establish complete
filesystem integrity or complete `plan`/`verify`/`execute` parity. Because
observation depends on `git status`, tracked modifications masked by Git index
flags (such as `assume-unchanged` or `skip-worktree`), paths hidden by active
ignore rules (`.gitignore`, `.git/info/exclude`), and uninitialized gitlinks
or submodules for which `git status` reports no change are not detected by this
admission check. Likewise, because `delivery plan`, `delivery verify`, and
`delivery report` remain strictly subprocess-free snapshot checks
([DELIVERY_CONTRACT.md](DELIVERY_CONTRACT.md)), a `READY` verification result
does not guarantee all execution-time preconditions (such as the absence of
pre-existing untracked or dirty tracked files outside `authorized_files`).
Admission refusals before stage approval occur prior to any stage intent,
staging mutation, or commit mutation. Admission refusals detected by the
executor after staging (such as drift between staging and committing or a dirty
worktree on a resumed stage) stop before commit dispatch without automatic
rollback, reset, or cleanup, and do not assert the absence of prior staging
mutations. Pre-stage, pre-commit, and post-commit checks narrow the detection
window within the single-writer model but do not eliminate
time-of-check-to-time-of-use (TOCTOU) races; in native-adapter mode, the
injected `GitAdapter`'s separate authorizer and staged-state observation run
after the executor's last cleanliness observation and before `git commit`
dispatch, extending that residual window until post-commit verification.

The staged path inventory must equal the authorized list, including deletions,
and staged blob SHA-256 and modes must match. Base must equal planned HEAD.
No unrelated staged changes can enter the commit. Every listed path must actually
change. Unsupported plans stop without relaxing these checks.

A fresh executor recovers a completed commit only after proving its single parent,
message, exact changed paths, authorized bytes/modes and clean working tree.
A pending staging journal permits inspection of an interrupted stage; approval
for the commit is still required. Local operation failures stop for inspection.

Before remote mutation the executor observes exact state, checks approval and
local inputs, and persists pending intent. The backend must check remote state
atomically when pushing. Any ambiguous mutation or failed readback stops without
automatic retries, regardless of the plan retry allowance. On restart, verified
remote HEAD or exact PR identity can reconcile success; otherwise a pending entry
blocks further mutation. Never delete pending evidence merely to retry.

One exception: when the native adapter refuses before it creates the mutating
process (a failed check, preparation step or authorization), the executor
withdraws the intent it had just written and reports that reason. An
interruption, or any failure from the launch onward, stays pending.

## Native Git adapter integration (V2-04G-02)

`Executor(..., git_adapter=adapter, attempt=1)` routes local staging and committing
through an injected `native_git.GitAdapter` (see [NATIVE_GIT.md](NATIVE_GIT.md)).
Without an adapter the behavior above is unchanged. With one, the executor runs no
mutating Git command itself and adds no second Git implementation.

| Delivery step | Native operation | Operation ID |
| --- | --- | --- |
| stage | `GitAdapter.stage` | `<plan digest>-stage-a<attempt>` |
| commit | `GitAdapter.commit` | `<plan digest>-commit-a<attempt>` |

- **Two independent authorizations.** Each mutation needs the executor's plan-bound
  `approve` and then the adapter's own `authorizer` (and `allow` entry). Neither implies
  the other; the adapter's journal records `denied` events.
- **Durable evidence.** The adapter journal records expected state and authorization
  before the Git call and observed state after it. The executor verifies the journal
  chain before every commit attempt.
- **Interruptions.** Pending operations are reconciled by observation (applied, not
  applied, ambiguous) before any further step; ambiguity stops with `RECOVERY_AMBIGUOUS`.
  A repository that cannot be observed records nothing and reports why.
  A staged-and-applied stage resumes at commit without a second stage approval.
- **No automatic retry.** A failed, not-applied or ambiguous operation ID is retired and
  refused before any approval is requested. Only an explicit owner decision to raise
  `attempt` (1-9) creates new IDs and requires fresh approvals.
- **Binding checks.** The adapter must be a `GitAdapter` for the same path, repository
  identity and branch as the plan. Planned file deletions are refused
  (`ADAPTER_UNSUPPORTED_DELETION`). Commit messages must also satisfy the adapter
  (printable ASCII, no leading or trailing space).
- Branch creation is a host step before planning. The Git adapter remains local.
  An injected backend supplies remote operations.

## Native execution and recovery

From a trusted native terminal, use an ordinary, dedicated mission checkout.
Prepare and review a sealed delivery plan there using
[delivery plan](DELIVERY_CONTRACT.md). Provide a private, owner-only journal
directory outside all Git worktrees and retain the source plan and journal.
Git and authenticated GitHub CLI must be available. Repository write capability
and the remote HEAD are checked before staging. The mutation itself is still
subject to native permissions and server policies.

```sh
kw delivery execute --native --repo /path/to/mission-checkout --input /path/to/plan.json --journal /path/to/private/journal.jsonl --author-name "Your Name" --author-email "you@example.com"
```

The plan must bind a canonical HTTPS GitHub repository and a single non-default
destination branch. Bind the observed old remote SHA for a correction, or
planned absence for a new branch. Use an authorized draft in the same repository
and name the required CI checks when applicable. The PR base must be reachable
from the candidate before a new push or draft creation. The planned local base
must be the candidate's single parent. Before each mutation the CLI shows the
plan digest, exact operation, destination and expected state. Confirm on the
trusted terminal only when authorized. A previously screened conventional
commit can be supplied with `--candidate SHA` as the final option. Its exact
parent, planned message, file set, bytes and modes must pass the same proof.
The runtime plan must have been sealed against the pre-commit inputs.

To resume, run the same invocation in the same checkout with the same plan and
journal. Reuse the same `--attempt` if specified. The tool proves an already
applied commit, push or draft without replaying it. Unknown outcomes with no
positive readback block. Preserve the journal and inspect the operation before
considering another attempt. A new candidate for an existing PR needs its own
reviewed plan and journal with the previous remote head pinned.

Git sends a normal single-ref push guarded by the old SHA from the server's
actual push advertisement. This uses an executable hook in private temporary
space. Git's ref update also checks the advertised SHA. An existing local hook
or configured hook path blocks this mode. The guard's disposable files are
removed after completion or a handled interruption. A hard termination can
leave a temporary directory. No candidate or recovery record depends on it.
Git uses the existing GitHub CLI authentication through its credential helper,
with redirects disabled. The tool neither reads nor prints credential values.

Draft creation uses an explicit head to prevent implicit pushes. The tool
checks exact branch, repository, draft metadata and head SHA before reuse and
after creation. Use one trusted writer for the checkout, journal and remote
branch. GitHub cannot make draft creation atomic with a concurrent ref move.
The tool checks the postconditions and stops on drift.

The adjacent `.remote.json` sidecar atomically preserves pending intents and the
last completed observation. A receipt binds the observed remote SHA and exact
draft. Receipts are worker observations and Gate 2 stays pending.

| Outcome | Exit | Meaning |
| --- | ---: | --- |
| DELIVERED | 0 | Exact delivery was observed. Required CI passed if requested. |
| CI_PENDING | 1 | Exact delivery was observed. Required checks are incomplete or have yet to appear. |
| BLOCKED | 2 | A validation, authorization or reconciliation check failed. Earlier mutations may have applied. |
| CI_UNKNOWN or UNKNOWN | 3 | CI observation or execution could not be confirmed. A CI_UNKNOWN receipt still records exact delivery. |
| CI_FAILED | 4 | Exact delivery was observed and a required check failed or was cancelled. |

Resume uses identical command arguments from any shell. The caller supplies the
dedicated checkout and the plan. This mode manages only its temporary guard and
durable journals.

## Delivery capability preflight

Before preparing a delivery, a session can ask whether it is able to deliver:

```sh
kw doctor preflight --delivery owner/name --evidence /path/to/private/directory
```

Run it from the mission checkout, in the session that would deliver. It is opt-in:
without both flags, preflight stays offline. With them it applies the native
configured-hook and repository checks through the authenticated GitHub CLI, reads
one ref through Git with the same credential helper, tests
whether standard input is a TTY, and applies the private journal rules to the
directory. It writes nothing there, mutates nothing remotely and prints no command
output.

| Profile | Meaning |
| --- | --- |
| `NATIVE_DELIVER` | Every delivery fact was `OBSERVED` in this invocation. |
| `NATIVE_HANDOFF` | A requirement was observed to be missing (`NOT_SUPPORTED`). Deliver from a native session that has it. |
| `UNKNOWN` | Nothing was observed missing, but a fact could not be established, such as a failed repository readback. |

A profile grants no authority and replaces no approval. `transport_readback` shows
read access only. `push_capability` is always `UNKNOWN`: preflight performs no test
push, so `NATIVE_DELIVER` does not promise that a push will be accepted. Nor does a
profile establish token scopes, branch rules, trust in the person at the terminal or
the validity of a plan. Delivery repeats its own checks before any mutation.
`classification.mission.capture` reports whether this session could capture a gate
(a terminal), and `classification.mission.execution` applies the same facts without
that requirement, as under an already captured grant.

## Gate 1 mission grants

A mission grant is an opt-in replacement for the per-mutation `YES` prompts of
native delivery, inside one bounded envelope. Without `--mission`, nothing changes.
A grant is Gate 1 for delivery only. It cannot grant ready, merge, release or
retirement, and no receipt or journal entry is acceptance.

```sh
kw mission grant --repo /path/to/checkout --envelope envelope.json \
  --mission /private/mission-directory --approver 'Owner Name'
kw delivery execute --native ... --mission /private/mission-directory
kw mission status --repo /path/to/checkout --mission /private/mission-directory
```

For candidate and trunk CI observation, `NativeRemote.ci` requires an explicit valid candidate `sha` for every `CI_PASS` result (returning `CI_UNKNOWN` without one), checks PR-required checks via `gh pr checks --required --json name,bucket,link` and `gh pr view --json headRefOid,statusCheckRollup` (rejecting legacy `StatusContext` entries, incomplete PR coverage of branch-policy checks, or `details_url`-only matches), reads complete paginated branch rulesets (`rules/branches/<quoted_base>?per_page=100&page=N`, percent-encoding `<base>` and failing closed on missing/malformed `type`, missing `required_status_checks`, or truncated pagination) plus classic branch protection (`branches/<quoted_base>/protection/required_status_checks`, requiring explicit `checks` and `app_id` fields and failing closed on HTTP 403/500 or unverifiable protection policy), and unconditionally verifies all required checks on the exact candidate or merge SHA via `commits/<sha>/check-runs` with exact canonical `CheckRun` `html_url` + numeric `id` binding, duplicate-name rejection (`unique=True`), and mandatory GitHub `app` producer enforcement (`github-actions` `15368`, `github-advanced-security` `57789`, plus exact configured `integration_id`/`app_id`). Gate 2 acceptance snapshots the observed pre-merge `branch_check_policy` inside `kuwaken-acceptance/1` (preserving backward compatibility with legacy acceptance records without migrating or fabricating snapshots), and `Closure` enforces the union of accepted and live branch policies pre-merge and post-merge so policy removal cannot weaken acceptance. Known-unsafe native closure paths (such as `AUD-04` replacement-ref omission on closure and `AUD-05` `present()` permission swallowing) remain separate tracked findings and are not waived by this change.

### Assurance

The only capture backend is a trusted terminal: the full grant is printed and the
owner types `YES`. Its assurance is `POLICY_ONLY`. A process running as the same
user can write the grant and journal, may be able to allocate a terminal and may
hold the same GitHub credential, so a grant is neither independent authorization
nor tamper-proof custody. Digests and the hash chain detect accidental or partial
alteration. A stronger label is refused, and an envelope that requires
`TECHNICALLY_ENFORCED` cannot be captured. Grants never override provider prompts,
sandbox, operating system, GitHub CLI or branch rules; a native denial stops the
invocation and its reason is recorded.

### Contract `kuwaken-grant/1`

The envelope is a JSON object with exactly these keys:

| Key | Meaning |
| --- | --- |
| `contract`, `gate`, `tier` | `kuwaken-grant/1`, `gate1`, `supervised` |
| `mission` | One printable ASCII line shown at capture and bound by the grant digest |
| `repository`, `base_sha`, `branch`, `pr_base` | Exact identities the plan must equal (`local:<path>` when no `origin` remote is configured; `branch == pr_base` permitted only when `operations` excludes `push` and `pull_request`) |
| `allowed_paths` | Sorted exact paths, or directory prefixes ending in `/` |
| `operations` | A subset of `stage`, `commit`, `push`, `pull_request` (draft only) |
| `required_checks` | Must equal the plan's `required_ci` (check names only; `kw mission start` sets `["local-checks"]` and binds executable local check commands separately in `local-checks.json` via `grant.mission` SHA-256) |
| `expires_at` | Epoch seconds, in the future and at most seven days ahead |
| `attempt_limit` | Highest `--attempt` generation allowed, 1 to 3 |
| `minimum_assurance` | `POLICY_ONLY` or `TECHNICALLY_ENFORCED` |

Capture adds `backend`, `assurance`, `approver` (a declaration), `captured_at`,
`mission_directory` and `digest`. The mission directory must be private (`0700`),
owned by the current user and outside every repository. A moved or copied grant is
refused. Keep it in durable storage.

The envelope precedes the candidate, so it cannot bind a plan digest. Seal the plan
after implementation. On first use, the mission binds that one plan and delivery
journal path, only while HEAD is the base and no delivery step has been recorded.
A plan outside the envelope, sealed after a mutation or changed later is refused.

### Mission journal `kuwaken-mission-journal/1`

`mission.jsonl` reuses the native journal's hash chain, lock and fsync rules with
its own events: `grant`, `sealed`, `consume`, `settled`, `observed` and `stop`. The
native journal and remote sidecar are unchanged.

- Each operation is consumed at most once per mission, with the grant digest.
- A new consumption requires every earlier one to be settled by an observation:
  `local-journal` for staging, `local-git` for the commit, `remote-readback` for
  push and draft.
- If an invocation stops after consuming but before the native journal or sidecar
  records an attempt, the next one reuses that consumption.
- If an attempt is recorded and its effect cannot be observed, delivery stays
  blocked with the existing recovery reasons. Nothing is replayed. A retired
  operation needs a new owner decision and a new grant.
- After expiry no operation can be consumed; completed work can still be reconciled.

Another session or provider resumes by running the same delivery command with the
same plan, journal and mission directory. `mission status` prints journal
declarations only and reports remote state as `NOT_OBSERVED`.

### External delivery reconciliation

When hosted delivery was completed by a separate native session, `mission
reconcile` imports its evidence without repeating hosted mutations:

```sh
kw mission reconcile --repo /path/to/checkout --mission /private/mission \
  --delivery /private/hosted-delivery --authorization /private/authorization \
  --candidate FULL_SHA
```

The command validates the exact candidate, base, branch, repository, sealed plan
digest, remote sidecar and PR identity, delivery journal, candidate proof,
separate hosted authorization, and the local Gate 1 envelope. The native sidecar
stores operation steps and the receipt at the top level. Older reconciliation
evidence stores them inside the binding. Both exact layouts are read through the
same validator. Imported copies preserve their original bytes and digests.
Reconciliation can resume an interrupted import when the copies and journal
still match. Changed, incomplete, mixed, or unauthorized evidence fails closed.

After import, `mission resume` reports the imported candidate for review
without running delivery. For Gate 2, supply the applicable security checks
with one `--security-check NAME` option per context on `mission accept`.
The owner reviews the exact candidate, reconciliation digest, and check names
at the existing Gate 2 prompt. The executor requires fresh checks on that
candidate, the recorded base, and the applicable checks on the actual trunk
merge. Historical import can preserve evidence after the hosted head or base
has moved. Such a record cannot authorize closure. An older acceptance without the
bound security list also blocks imported closure. If the merge commit reports
different security check names, add one `--trunk-security-check NAME` for each on
the same `mission accept`; see [trunk security names](#trunk-security-names).

**Verifying against the grant.** `kw verify --mission DIR` reads it: scope comes from the grant, every changed file must lie inside it, and the grant must be unexpired ([Quickstart](QUICKSTART.md#verify-against-your-grant)). Without `--mission`, a `PASS` does not show that the result's `allowed_paths` or `allowed_sensitive_paths` stay within the grant. Delivery and `mission accept` do not require that run. Guided verification applies the same scope and file comparison before delivery. `operations` cannot be empty, so no grant is implementation-only.

## Mission lifecycle

```sh
kw mission grant --mission-text 'One line' --allow src/ --check ci-gate   # Gate 1, trusted terminal
kw mission resume --message 'One line commit and title'                   # seal, deliver, read CI
kw mission resume                                                        # reconcile until Gate 2
kw mission accept                                                        # Gate 2, trusted terminal; closes
```

`grant` derives the `kuwaken-grant/1` envelope from the checkout: `origin`, the
current branch and HEAD, the base from `origin/HEAD` (or `--base`) and the global
Git author identity. The owner supplies the mission text, allowed paths and
required checks. Without `--mission`, the directory is under
`$XDG_STATE_HOME/kuwaken/missions` (default `~/.local/state`), keyed by checkout
and branch. The envelope form of `grant` is unchanged.

`resume` is the single entry point. Each run observes, advances to the next gate,
pending check or stop, and exits; there is no daemon. `--wait SECONDS` (1 to 3600)
stays in the foreground while the grant capture or checks are pending, then exits;
it polls only waiting states and retries no refusal or failure. Without a grant,
`resume` given `--mission-text`, `--allow` and `--check` prints the complete grant
command for the owner's terminal. It derives and seals the plan
from the changed files, drops only inherited `GIT_EDITOR` and `GIT_PAGER`, delivers
under Gate 1 and reconciles CI. The result is one JSON line with `phase`, `reasons`
and, where something remains, the exact `next` command. `HANDOFF` means this
session lacks a capability: run `next` in a session that has it. `next` names this
installation's own `kw`, not the name or path you typed. A summary on stderr states outcome, verification,
limitations, decision and next command; after an interruption it names the
exception class, whether acceptance persisted and which closure steps completed.
The summary repeats journal declarations and is not a fresh remote observation.

### Guided supervised mission

An owner can start a routine mission from one trusted terminal. Use a clean
source checkout at the exact start SHA and a new, separate checkout path. The
guided command clones from the local source into a standalone checkout because
the native delivery executor requires an ordinary Git directory. The source,
existing branches and existing destinations are preserved.

```sh
kw mission resume --guided --repo /path/to/source --checkout /path/to/new-checkout \
  --start-sha FULL_SHA --branch feat/example --base main --mission-text 'One line' \
  --allow src/example.py --check ci-gate --security-check CodeQL \
  --verify-command 'python3 -B -m unittest tests.test_example' --wait 900
```

The owner reviews and confirms the Gate 1 envelope before one native Codex
invocation. Codex runs in workspace-write mode with a private worker evidence
directory and no access to the owner's approval input. Native permission
settings still apply. The worker runs the declared local checks. The invoking
KUWAKEN installation validates the result and pre-work baseline before sealing
and delivering. The verifier checks scope and supplied evidence without
independently attesting to worker execution.

Name every applicable security check separately with `--security-check`, using
the exact check-run names reported for the candidate. The same names are required
on the merge commit unless trunk names are given. Use
`--no-security-checks` only when none apply. Review applicable alerts before
confirming Gate 2 and separately verify applicable trunk alerts. Missing or
unsuccessful security checks prevent Gate 2 or a verified closure receipt.
The two confirmations remain POLICY_ONLY.

#### Trunk security names

A push to the base branch can report different check names than a pull request.
With GitHub CodeQL default setup, for example, a pull request can report a
`CodeQL` aggregate that the merge commit never reports, so requiring that name on
trunk leaves closure pending. Name the merge-commit checks explicitly:

```sh
  --security-check CodeQL \
  --trunk-security-check 'Analyze (actions)' \
  --trunk-security-check 'Analyze (javascript-typescript)' \
  --trunk-security-check 'Analyze (python)'
```

Use the names this repository actually reports; KUWAKEN infers and maps none.

- Candidate requirements do not change: every `--security-check` must still pass
  before Gate 2, ready and merge.
- On the merge commit, the trunk names replace the candidate security names.
  Required CI checks stay required there.
- Guided missions bind trunk names at Gate 1 and record them in the Gate 2
  acceptance; no further option or prompt is needed. Imported deliveries take them
  on `mission accept`. Changing or removing bound names is refused.
- When trunk names are given, every check required on the merge commit, CI
  included, is decided from one check-run response. Missing or unfinished keeps
  closure pending; skipped, neutral or failed blocks it. Two runs with one
  required name are refused as `TRUNK_CHECK_AMBIGUOUS`.
- Trunk names require at least one candidate security check.
- Without trunk names, records and behaviour are unchanged. A KUWAKEN version
  that predates the option refuses records that carry it.

Waiting uses the existing poll cadence and stops at a failure or timeout.
The commands and journal printed on a stop resume an already prepared candidate
without relaunching Codex. Resume an unsealed candidate only after completing
the authorized checks and result record. After a timeout following merge,
`mission resume --wait SECONDS` waits for the trunk checks without repeating
the merge. For a previously delivered candidate, `mission accept --wait SECONDS`
uses the same bounded closure wait.

The existing mission evidence includes the worker command count, elapsed time,
and usage when the native JSON stream exposes it. Unobserved native permission
prompts remain UNKNOWN. Disposable fixtures demonstrate lifecycle behavior.
Live self-dogfooding requires separate recorded evidence.

### Prepared checkout and Copilot provider

`kw mission prepare` creates, or idempotently verifies, an ordinary
isolated checkout and a private pre-work `baseline.json` without granting
authority. The source must be clean at `--start-sha` (default: its HEAD). It
reports `checkout_state` and `baseline_state` as `CREATED` or `REUSED`, and
prints the `grant` command as `next`. Add `--provider copilot` to also check
the native Copilot context (`AGENTS.md` and the KUWAKEN skill).

```sh
kw mission prepare --repo /path/to/source --checkout /path/to/new-checkout \
  --branch feat/example --start-sha FULL_SHA --base main --provider copilot
```

`mission resume --guided --provider copilot` uses the same guided flow with
one native Copilot invocation (`codex` remains the default). The invocation
uses `--no-auto-update`, `--output-format json`, a private worker directory and
a derived profile. Besides the grant-authorized paths, its only write rules
are the literal files `worker/result.json` and `worker/verification.log`;
`copilot-usage.json` is written through `--usage-output-file`. Push, commit,
`gh pr` and nested `copilot` shell commands are denied. The run refuses a
baseline that differs from the grant, a symlinked result or log path, or stale
artifacts from an earlier worker.

Caveats: these rules are `POLICY_ONLY`. They are not technical read-only or
sandbox enforcement, and `--add-dir` grants path access. Folder-trust
confirmation on a new directory is not bypassed. Native approval prompts and
subscription cost remain `UNKNOWN`. A passing result does not attest that the
worker ran the declared checks.

### One correction

`grant --attempts 2` allows one corrective candidate (default 1; never more than
two). After the first candidate is delivered, edit within the same paths and run
`resume --message 'One line'`. The correction is a child commit on the same branch
and draft pull request, with its own `mission-2.jsonl`, `plan-2.json`,
`delivery-2.jsonl` and evidence. It refuses, spending nothing, when the grant is
expired or exhausted, the first attempt is unsettled, the pull request is no longer
an open draft at that candidate, the base moved or a path is outside the envelope.
Earlier verification does not carry over, only the latest candidate can be
accepted, and nothing can be corrected after acceptance.

`accept` observes the candidate, remote head, draft pull request, unmoved base and
passing required checks, shows the `kuwaken-acceptance/1` record, and after a typed
`YES` closes in the same terminal: mark ready, merge with a head-match guard, verify
the merge parents, tree, presence on the base and required checks on the merge SHA,
and write `closure-receipt.json`. If checks are pending it exits; `resume`
continues. A new commit or moved base voids the acceptance before merge. Expiry
(default 24 hours) blocks further mutations.

Closure steps are recorded in `closure.jsonl` (`kuwaken-closure-journal/1`) before
each mutation. A step whose effect cannot be observed stays
`CLOSURE_OUTCOME_UNRESOLVED` and is not retried. If a native rule refused it and the
owner performs it natively, `resume` reconciles from observation.

### Conditional retirement

`accept --retire-branch` additionally grants deletion of the remote mission branch
at the accepted SHA, and records the owner's declaration that no incident or hold
names it. After verified closure the branch is retained, with a reason, unless the
remote tip and local ref are unmoved, the base contains the tip, no worktree holds
the branch or has unknown state, no open pull request uses it, the mission directory
is outside volatile locations and holds no `hold` file. The checkout that delivered
usually still holds the branch: it must leave that branch before a later `resume`
can retire it. Deletion is a non-force push guarded by the expected tip; the local
branch is never deleted. A retained branch leaves the closure complete.

### Required checks

Acceptance and closure verify all grant-named checks, branch-policy-required checks, candidate security checks, and trunk checks on the exact candidate or merge commit through `commits/<sha>/check-runs` with duplicate-name rejection (`unique=True`) and mandatory GitHub `app` producer verification (`github-actions` `15368`, `github-advanced-security` `57789`, plus any exact `integration_id`/`app_id` configured by branch rulesets or classic branch protection): `pass` requires a single run completed with `success`; `skipped`, `cancelled`, and `neutral` fail; a missing name or an unfinished run is pending; malformed or unauthorized producer metadata fails closed. The default `filter=latest` makes a rerun replace its earlier run (observed on a commit with reruns: 16 latest of 40 total). Only `CheckRun` entries are accepted; legacy `StatusContext` entries cannot satisfy or shadow required checks.

At Gate 2, `_acceptable` observes the authoritative branch policy once per acceptance check (combining paginated, percent-encoded `rules/branches/<quoted_base>` and fail-closed `gh api -i` `branches/<quoted_base>/protection/required_status_checks`, parsed from the exact final HTTP response status line rather than `stderr` text) and passes that exact snapshot to `NativeRemote.ci`, `commit_checks`, and the sealed `branch_check_policy` field of `kuwaken-acceptance/1` (preserving backward compatibility with legacy acceptance records without migrating or fabricating snapshots). `NativeRemote.ci` requires an explicit valid candidate `sha` and performs two-tier `CheckRun` verification: branch-policy checks must pass in `gh pr checks --required --json name,bucket,link`, `gh pr view --json headRefOid,statusCheckRollup`, and `commits/<sha>/check-runs`, while owner-named non-ruleset checks must also appear uniquely as `CheckRun` entries on `statusCheckRollup` and cross-verify against `commits/<sha>/check-runs` by exact canonical `html_url` and numeric `id` (never `details_url` similarity or REST-only bypass). During `Closure`, pre-merge and post-merge verification evaluate the union of the accepted policy snapshot and live policy; `closure-receipt.json` must pass private-file custody (`0600`, single link, owner-owned, non-symlink) and type-exact canonical validation both before sealing `done('receipt')` and on post-seal `resume` without reconstructing from newly changed policy, while keeping all retirement authorization and target preconditions unchanged. Observing branch policy once per acceptance verification avoids local client-side policy TOCTOU but does not eliminate external GitHub server-side concurrency.

### Limits

Both gates are `POLICY_ONLY`. A process running as the same user can forge either
record and may hold a credential able to merge without it. Branch rules, native
provider restrictions and independent review requirements are unchanged, and the
receipt records independent review as `NOT_RUN`. The mission directory keeps the
sealed plan, journals, observations and `MANIFEST.sha256`; none of these
authenticates execution. Gate 1 capture uses an ordered commit-marker protocol
(not an atomic multi-file transaction): `grant.json` is written, `fsync`ed, and
its parent directory `fsync`ed before the durable `grant` commit event is appended
to `mission.jsonl` and its parent directory `fsync`ed. An interruption before
the journal commit event leaves an uncommitted orphaned `grant.json` that fails
closed (`GRANT_MISSING`/`GRANT_ALTERED`) and never establishes authorization;
capture again in a fresh mission directory. Single-file private replacements
(`_write`) `fsync` both the temp file and parent directory. `ClosureJournal`
enforces `begin` before `done` and ordered progression (`ready -> merge ->
trunk_verify -> receipt -> retire`), and `Closure` refuses loose or packed Git
replacement refs (`refs/replace`) before any closure mutation. Under experimental
`SUPERVISED / POLICY_ONLY` operation, documented manual recovery applies for a
single cooperating operator running one active mission per workspace and state
directory with known runtime identity: reconcile read-only (`git ls-remote`,
`gh pr list`/`view`) before any further remote mutation, never automatically
replay ambiguous operations or open a new mission to bypass unresolved remote
state, and stop on unexpected permissions, refs, identity, or persistence
anomalies. Merge queues, auto-merge, signed commits and multi-line commit
messages are unsupported.

## Claude Code native adapter (fixtures only)

`kuwaken/native_mcp.py` is a standard-library stdio MCP server whose two recording tools (`kuwaken_gate1_grant`, `kuwaken_gate2_accept`) carry the `anthropic/requiresUserInteraction` metadata that Claude Code documents as requiring a user interaction; the adapter cannot verify that a prompt was shown or what it displayed. It is not installed and not started by any command. The lifecycle functions behind it refuse unless `KUWAKEN_NATIVE_TEST_FIXTURE` names an absolute directory that contains both the repository and the mission directory: real missions still use the trusted terminal. Records it writes carry the distinct backend `claude-native`; the assurance stays `POLICY_ONLY`.

What the code enforces: each recording tool takes the proposal a read-only tool derived, derives it again itself, and records it only when it is byte-identical and was made within 900 seconds (far inside any grant's lifetime), checked again just before it is recorded; one backend must be used at both gates, so a native record never satisfies a trusted-terminal requirement or the reverse; the handlers never merge, push or deliver, which stay in the existing lifecycle commands.

Every successful reply also carries a `note` beside the proposal, and a caller echoes the reply as it received it. The MCP boundary therefore sets aside a `note` equal to the server's own text before comparing. A proposal that reaches the canonical comparison and differs from the re-derived one is refused as `NATIVE_PROPOSAL_STALE`. A missing or non-object `proposal` is refused as `USAGE`. The reply shape, the canonical proposal and the digest are unchanged.

When Gate 1 is derived from the repository (the native tools, and `mission grant` without `--envelope`), the derivation refuses an inherited `GIT_*` variable other than the two that `mission` commands drop (`UNSAFE_GIT_ENVIRONMENT`), and an untracked file outside the allowed paths as delivery sees it, without the global ignore file (`UNTRACKED_OUTSIDE_SCOPE`). `mission grant --envelope` does not run these checks. A provider file such as `.claude/settings.local.json` needs a repository ignore rule, for example the exact line `/.claude/settings.local.json` in `.git/info/exclude`; a file excluded that way is still part of the sealed snapshot, so changing it after sealing can stop delivery with `SNAPSHOT_CHANGED`.

What it does not enforce: that a person decided, or that nothing is edited without a grant. Mission delivery requires a grant, but a missing one does not block file edits or shell commands, Git included, and declining Gate 2 leaves the Gate 1 grant in force. A client that speaks JSON-RPC to the server directly is not stopped, client identity is forgeable, and permission-mode behavior and how much of a large proposal the prompt displays are not verified. Native approval is a Claude Code-mediated policy decision, never proof of human approval.

## Delivery-to-closure evidence

Use these boundaries when resuming a mission. Hosted observations apply to the
recorded repository and SHA. Fixture results apply to the behavior exercised by
the double or local receiver. Engineering authorization, native permissions and
technical guards each require their own evidence.

| Transition | Current evidence and guard | Stop or continue |
| --- | --- | --- |
| Screen and bind the candidate | The sealed plan binds the repository, base, authorized paths and expected ref. The [external-candidate fixture][delivery-candidate] checks the commit identity without creating a second commit. | Stop on an identity or scope mismatch. |
| Push and create a draft | Native approval and permission checks precede each mutation. The [wrong-identity fixture][delivery-identity] records zero mutations, and the [local receiver fixture][delivery-push] checks the expected-old SHA guard. [M04's draft PR][delivery-m04] records the owner-run hosted path. | Stop on transport denial or ref drift. Use the same journal to reconcile a lost response. |
| Reconcile interrupted delivery | The [lost-reply fixture][delivery-replies] observes both completed operations without replay. The [ambiguous-outcome fixture][delivery-ambiguous] blocks a second push when the first outcome cannot be proved. | Resume only from observed state. Preserve pending intent on an unresolved result. |
| Observe required candidate checks | The [CI-state fixture][delivery-ci] distinguishes pending, failed, unknown and moved-head outcomes. [M04's candidate CI][delivery-candidate-ci] is associated with the exact PR head. | Present the current SHA and checks for owner Gate 2. A delivery receipt carries no acceptance. |
| Record Gate 2 and merge | [M04][delivery-m04] used separate owner approval and an owner-run exact-head merge. The native executor ends at delivery and candidate CI observation. | Keep Gate 2 pending until the owner accepts the exact SHA. Merge requires the approved head and the repository's required checks. |
| Prove trunk and decide retirement | [M04 trunk CI][delivery-trunk-ci] passed on the merge SHA. Closure separately checked ancestry, tree, evidence and worktree state, then retained the branch. | Close after exact trunk and required-check readback. Retire only with explicit authority, proven ancestry, durable custody, and cleared dependency and worktree checks. |

The table records evidence as of M04. The mission lifecycle above covers the
transition from delivery through Gate 2, guarded merge, trunk checks and closure
with fixture evidence; a live full-lifecycle run requires separate authorization. M04-D measures repeated context,
checks and approvals using the existing measurement contract. Reuse a matching
sealed plan, journal, receipt and check evidence, and keep unavailable resource
measurements UNKNOWN.

[delivery-candidate]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L755
[delivery-identity]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L715
[delivery-push]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L794
[delivery-replies]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L693
[delivery-ambiguous]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L707
[delivery-ci]: https://github.com/mmontielpz/kuwaken/blob/edbd0b06aadd4812ae2eba5399f5ccd647921cab/tests/test_delivery_native_integration.py#L730
[delivery-m04]: https://github.com/mmontielpz/kuwaken/pull/84
[delivery-candidate-ci]: https://github.com/mmontielpz/kuwaken/actions/runs/47269827546
[delivery-trunk-ci]: https://github.com/mmontielpz/kuwaken/actions/runs/47271783686

## Repeatable checks

`tests/run.py` runs the suite in parallel by module; its levels and release option are described in the file.
`tests/impact.py` holds the Python 3.9 and website relevance decisions used by required CI, and marks which pull
requests may compare website builds; the repository's `website/README.md` states the browser omission rule.

```sh
python3 -B -m unittest discover -s tests -p 'test_delivery*.py'
python3 -B -m unittest discover -s tests
python3.14 -B -m unittest discover -s tests
# Run the same suite with python3.9 when installed.
git diff --check
```

Tests use disposable local Git repositories and remote doubles. They establish
local behavior and interface orchestration, not live server behavior or authority
of a host-provided approval, journal or backend. CI retains the Python 3.9/3.14
matrix with an updated exact test inventory and existing skip policy.
