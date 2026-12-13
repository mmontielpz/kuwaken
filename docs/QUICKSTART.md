# First Five Minutes with KUWAKEN

This guide walks from installation to your first verified `PASS` and `BLOCKED` result. The CLI uses Python 3.9+ and Git. Ubuntu 24.04 is the tested platform. macOS and Windows are untested.

## 1. Install

Acquiring the source and Ubuntu build prerequisites requires network access unless you already have local copies. Building the wheel from that checkout, installing it, initializing the Skill and running the deterministic example can then run offline. The wheel has no runtime dependencies.

**Ubuntu 24.04 prerequisites** (the system packages; installing them needs network access once):

```bash
sudo apt-get install git python3-pip python3-venv python3-setuptools python3-wheel
```

With `setuptools` older than 70.1 (Ubuntu 24.04 ships 68.1.2) the build also needs the `wheel` package; without it the build stops with `invalid command 'bdist_wheel'`.

**Build the wheel once, from a clean checkout of the reviewed commit:**

```bash
umask 022                                   # before cloning: file modes are stored in the wheel
git clone https://github.com/mmontielpz/kuwaken.git && cd kuwaken
git checkout --detach <reviewed-commit>
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python3 -m pip wheel --no-build-isolation --no-deps -w dist .
sha256sum dist/*.whl        # record or compare the digest before distributing the file
```

The same commit, build tool versions, `umask` and `SOURCE_DATE_EPOCH` give the same bytes. A different toolchain can give a different digest. A leftover `build/` directory can change the contents, so build from a fresh clone.

**Install it, in a Python 3.9+ virtual environment, wherever you work** (no checkout is needed from here on):

```bash
python3 -m venv .venv
. .venv/bin/activate
# reviewed-requirements.txt contains one local wheel path followed by --hash=sha256:<recorded-digest>.
python -m pip install --no-index --no-deps --isolated --disable-pip-version-check \
  --require-hashes --force-reinstall -r reviewed-requirements.txt
kuwaken --version
kuwaken doctor
```

The wheel carries the CLI and the reviewed Skill bundle. An agent that finds no `kuwaken` command must stop and ask you to install it.

Take the digest from the reviewed artifact record before installation, not from the file you are about to install. Write `reviewed-requirements.txt` first, with one explicit local path and that digest:

```text
/path/to/kuwaken-2.0.0a1-py3-none-any.whl --hash=sha256:<recorded-digest>
```

Pip refuses missing and mismatched hashes. A local sdist uses the same hash option and also requires `--no-build-isolation` and an already available build backend. For Python package upgrades and downgrades, install the selected reviewed artifact with the same command, then run `kuwaken --version`. Use `python -m pip uninstall kuwaken` to remove the package and its entry points from the active environment.

From a checkout you can still install in place with `pip install --no-build-isolation --no-deps .`, or run without installing:

```bash
python3 -B -m kuwaken --help
```

Upgrades and rollbacks: finish or abandon any guided verification run before you replace, upgrade or roll back the installed package, and before you switch the checkout it uses. A verification runner is written for one run and imports the package layout that existed when it was created (`ai_sdlc` before the namespace change, `kuwaken` after). A runner that meets the other layout fails with `ModuleNotFoundError` before it runs any authorized check; start a new run after the change.

### Native `uv` tool lifecycle (optional)

With `uv` and a compatible Python already installed, install or upgrade from a local reviewed wheel. KUWAKEN is awaiting PyPI publication.

Compare the wheel to its recorded digest before using these commands. Use `--reinstall` with the previous verified wheel to downgrade.

```bash
uv tool install --offline /path/to/reviewed.whl
uv tool install --offline --reinstall /path/to/next-reviewed.whl
uv tool uninstall kuwaken
```

## 2. Initialize a Target Repository

From anywhere inside the target Git working tree, run:

```bash
kuwaken init
```

Setup checks PATH for `codex`, `agy`, `copilot` and `claude` without running them. Codex, Antigravity and Copilot share `.agents/skills/kuwaken/`. Claude Code uses `.claude/skills/kuwaken/`. If none are found, setup selects the shared `agents` target. PATH detection establishes executable presence only. Setup is offline and requires no API keys. See the [qualification matrix](../QUALIFICATION_MATRIX.md) for separate native Skill discovery and runtime evidence.

Setup publishes exact, root-anchored rules to the local Git `info/exclude` file after all selected bundles verify. Linked worktrees share that file. Git's higher-priority ignore rules still apply, and already-tracked files remain tracked. Setup preserves project instructions and stops on conflicting installations. Use `kuwaken init --dry-run` to preview the automatic target selection.

Use explicit commands to choose one target, check it, migrate an intact older managed bundle, or remove it. The explicit interface manages bundle files only. The local exclusion rules remain after uninstall and can be removed from `info/exclude` if desired. When migrating from an older `ai-sdlc-lite` or `forgi-sdlc` Python distribution, use a fresh environment or uninstall the legacy distribution first to avoid shared package ownership.

```bash
kuwaken init --repo /path/to/repo --target claude-code --dry-run
kuwaken init --repo /path/to/repo --target claude-code --apply
kuwaken init --repo /path/to/repo --target claude-code --check
kuwaken init --repo /path/to/repo --target claude-code --upgrade --dry-run
kuwaken init --repo /path/to/repo --target claude-code --upgrade
kuwaken init --repo /path/to/repo --target claude-code --uninstall
```

### Existing installations

An installation made by an earlier build can report `installation_version_conflict` even when both builds print the same `kuwaken --version`: the installed bundle differs from the one your CLI ships. `--check` and `--apply` refuse and leave it unchanged. For an intact older installation, run `kuwaken init --repo /path/to/repo --target claude-code --uninstall`, then run the same command with `--apply` and then with `--check`. Use `--target agents` for `.agents/skills/kuwaken/`.

Add `--dry-run` to `--uninstall` to list what would be removed. Uninstall first verifies the installation against its own manifest: an edited managed file stops it with `installation_content_conflict`, and an added or missing file with `installation_inventory_conflict`. Nothing is removed then. Copy your changes outside the project and inspect them before any retry.

A v2 target contains `SKILL.md`, `framework/LICENSE`, `framework/README.md`, `references/` and `.install-manifest.json`. The manifest lists the exact managed payload. The local framework README preserves existing task-record links. For detailed contracts, templates, adapter evidence and the standalone verifier, run `kuwaken doctor` and use its offline framework root.

The v1 project-local `framework/scripts/verify_scope.py` path is deprecated. It remains available throughout the migration period while you keep the v1 installation and matching wheel. Ordinary install never converts v1. Update scripts to call `kuwaken verify` (or Python on `<framework root>/scripts/verify_scope.py`) before explicitly upgrading each target. Source checkouts and single-file native Skills have no managed receipt. A native provider smoke observation has its recorded platform/version and qualification limits.

Keep the previous offline wheel. The preview lists removed paths. Edited files, extra entries or mismatched hashes stop conversion. On a clean upgrade the new CLI validates both inventories. To roll back, uninstall the intact v2 with its matching CLI and reapply v1 using the previous wheel. Active task records live outside the bundle.

An interrupted upgrade can leave a sibling `.ai-sdlc-lite-upgrade` directory. Further managed operations on that target stop. With other writers stopped, preserve the recovery directory and current target together outside the project. Inspect `previous` (the original bundle), `next` (the staged replacement) and the current target with their matching offline tools. Restore an intact v1 under the original target name or reinstall from your retained wheel into an empty destination, verify with `--check`, then retry. Keep ambiguous files for owner inspection.

### Recover an interrupted automatic install

A reported `PARTIAL` (exit 1) can leave complete or incomplete bundles. Git keeps the original `info/exclude` until setup publishes the prepared rules, so Skill files may be visible to Git while recovery is pending.

From the repository root, run `kuwaken init --repo . --target agents --check` or use `--target claude-code` for that target. Leave verified bundles and missing destinations alone. With other writers stopped, move any incomplete destination outside the working tree for inspection. If `info/exclude.lock` remains, confirm that no process owns it before moving the stale lock out of Git metadata. Run `kuwaken init` again to reuse intact bundles, install missing targets, and add the exclusions.

> **Runtime boundaries & limitations:** Post-execution verification is not runtime confinement, independent command execution is not automatic (re-run required checks at Gate 2), human approval remains required, macOS and Windows qualification is deferred (Linux only), and Experience schema `/1` refuses dotted/leading-symbol `task_id`s or `BLOCKED`/`PARTIAL` reports with empty `failure_reasons`.

## 3. Diagnose Environment and Repository State

```bash
kuwaken doctor
kuwaken doctor --repo /path/to/repo
kuwaken status --repo /path/to/repo
```

`doctor` and `status` are read-only and never execute repository Git hooks or filters. Pass `--repo PATH` to `doctor` to inspect a specific repository's Skill markers from any working directory; missing or non-directory paths fail closed with exit code `2`.

Run `doctor` from the project directory (or with `--repo PATH`) to see canonical launchers found on PATH and matching project Skill markers. Native discovery and activation require separate evidence. Doctor identifies an `ai-sdlc-lite` Skill by project scope, name and SHA-256 and prints a backup command. Keep the backup outside the project before any owner-run retirement. To restore it, copy the saved directory back into its original Skill scope once that destination is clear. Package uninstall and managed KUWAKEN Skill uninstall preserve separate `ai-sdlc-lite` and unrelated Skills.

## 4. Run the Bounded Example

See [examples/first-five-minutes/README.md](https://github.com/mmontielpz/kuwaken/blob/main/examples/first-five-minutes/README.md) for a self-contained disposable example that:

1. Initializes a temporary Git repository.
2. Makes one permitted change in `src/greeter.py`.
3. Runs `unittest` and records output to `out.txt`.
4. Verifies `result.pass.json` (`PASS`, exit `0`).
5. Verifies `result.blocked.json` (`BLOCKED`, exit `2`).

## 5. Deterministic Verification

Autonomous E2E lifecycle: `Intent -> Plan -> Implement -> Test -> Analyze -> Correct -> Verify -> Commit -> Push -> PR -> CI -> Guarded Merge -> Closure`, operating under the default `supervised` tier (human Gate 1 and Gate 2) or an explicit owner-authorized `delegated`/`standing` tier (see [WORKFLOW.md](../WORKFLOW.md) and [RESULT_CONTRACT.md](../RESULT_CONTRACT.md)).

Store `baseline.json`, `result.json`, and test output (`out.txt`) outside the repository so they do not pollute workspace diffs:

```bash
kuwaken baseline --repo /path/to/repo --out /safe/place/baseline.json   # prints a short summary
kuwaken result-template --repo /path/to/repo --out /safe/place/result.json --baseline-record /safe/place/baseline.json
kuwaken verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json
kuwaken verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json --format summary
```

`result-template` populates repository-derived fields (`schema`, `baseline_sha`, `baseline_dirty_paths`, `modified_paths`, and `baseline_ignored_paths` when no `--baseline-record` is given; with a record the verifier reads the ignored list from the record, so the template stays small and prints a short summary of the ignored directories instead) and sets fail-closed defaults (`verification: []`, `claimed_status: "BLOCKED"`, `execution_state: "in_progress"`). Before running `verify`, the developer or agent must fill in `task_id`, `allowed_paths`, `modified_paths` (if further changes occurred), observed `verification` entries (`command`, `exit_code`, `evidence`), `claimed_status`, and `execution_state: "complete"`.

By default `verify` prints machine-readable JSON (`--format json`). Add `--format summary` for a concise human-readable terminal view (for example, `Status: PASS (computed: PASS, claimed: PASS)` with modified paths, evidence completeness, failure codes, and guidance) while preserving the exact same exit codes (`0`/`1`/`2`). The summary separates `Scope verification`, `Agent-reported checks` and `Independently executed checks` (`none` when the report states that independent execution is not verified, as in any completed `verify` run, since `verify` never runs commands; `unknown` when the report carries no trust information, for example when verification stopped early), so a `PASS` means no violation was detected in the supplied contract and evidence, not that the recorded checks ran or passed. Re-run the required checks yourself before accepting a result. The JSON output is unchanged.

**Untracked files are not read by default.** `baseline` and `verify` list their names only, so an untracked file that already existed cannot be shown unchanged: outside `allowed_paths` it is `BLOCKED`, inside it the result stays `PARTIAL`. To compare such files by content, pass `--hash-untracked` to both `baseline` and `verify`; that authorizes reading them. Evidence files inside the repository that Git does not track are also refused without that flag.

If the repository is already dirty, capture `kuwaken baseline` before the task and pass it with `--baseline-record`. Pre-existing dirty files that stay exactly as recorded (content, index entry, executable bit, symlink target) keep the result at `PARTIAL` instead of `BLOCKED`; any change to them, an older baseline record without `baseline_dirty_state`, or no record at all is treated as before (`BLOCKED` unless the path is allowed). Re-take the baseline with the current tool if you want this behavior.

`result.json` (`ai-sdlc-lite-result/1`) is the machine-verifiable artifact (`schema`, `task_id`, `baseline_sha`, `baseline_dirty_paths`, `allowed_paths`, `modified_paths`, `verification`, `claimed_status` mandatory; `modified_paths` and `verification[].exit_code` must come from observed evidence). `RESULT.md` is optional human-readable documentation. Commands recorded in `result.json` are **never** executed by `verify`, and unverified claims never produce `PASS`.

### Prepare evidence in one command

Before edits, use a new directory under an existing, writable parent outside Git repositories:

```bash
kuwaken result-template --repo /path/to/repo --prepare-dir /safe/place/attempt-1 \
  --task-id TASK-1 --attempt-id attempt-1 --classification internal
```

This captures a local baseline and creates a blocked, in-progress result draft, a measurement draft and `RECEIPT.md`. The receipt lists their paths, sizes, SHA-256 digests and the preparation time through artifact readback. Unknown mission measurements remain unknown. The command needs no administrator privileges. Local evidence is writable by the capturing account.

If the task requires independent custody, have the operator capture the baseline outside worker write access. For preparation from a readable, protected baseline, supply `--baseline-record FILE --expected-baseline-sha256 HEX` together. The receipt records declared operator provenance and the matched byte digest. It leaves custody unverified. The command references the input in place and does not copy it into worker storage.

Only a complete `RECEIPT.md` marks preparation complete. Keep any partial directory and use a fresh directory if preparation is interrupted. Preparation runs no task checks and grants no approval. Continue with the existing result and verification steps using the recorded baseline.

## 6. Interpreting Outcomes

| Status | Exit Code | Meaning |
| --- | --- | --- |
| `PASS` | `0` | Operator baseline record supplied, clean baseline, all changes within `allowed_paths`, required checks recorded, no violation detected. It does not show that a check ran. |
| `PARTIAL` | `1` | Incomplete or unproven: no baseline record, dirty baseline, content Git does not list, a check declared non-live, or unsealed evidence when `--require-sealed` is set. |
| `BLOCKED` | `2` | Out-of-scope, protected, test, or governance modification, missing evidence, hash mismatch, or invalid contract. |
| `UNKNOWN` | `3` | Unreadable or invalid input (used by `delivery` preflight; `verify` fails closed as `BLOCKED` exit `2`). |

## 7. Controlled Local Delivery

Run `kuwaken delivery --help` (or `-h`) at any time for a read-only summary of delivery subcommands and flags without initiating any delivery operation.

After verification passes, create a sealed delivery plan (`operations: ["commit"]`), verify it, and execute a local-only commit with an external journal and interactive terminal confirmation:

```bash
kuwaken delivery plan --repo /path/to/repo --input /safe/place/delivery-request.json > /safe/place/delivery-plan.json
kuwaken delivery verify --repo /path/to/repo --input /safe/place/delivery-plan.json
kuwaken delivery execute --repo /path/to/repo --input /safe/place/delivery-plan.json \
  --journal /safe/place/delivery-journal.jsonl --author-name "Owner" --author-email "owner@example.com"
```

`delivery execute` only performs the bounded local commit (no push, pull request, or remote mutation), stores the hash-chained journal outside the repository, and requires typing `YES` in an interactive terminal. Non-interactive runs and JSON-only approvals fail closed with no repository mutation.

Interactive TTY confirmation is an operational safeguard, not cryptographic human authentication. A process with the same OS-user privileges may allocate a PTY and simulate interactive input.

To reconcile an interrupted local delivery from its external journal without re-running Git mutations or rolling back automatically:

```bash
kuwaken delivery recover --repo /path/to/repo --journal /safe/place/delivery-journal.jsonl \
  --repository https://example.invalid/owner/repo --branch feature/branch
```

`delivery recover` is observe-only with respect to Git (never commits, retries, or rolls back), may append reconciliation events to the external journal, and exits `0` (`RECONCILED`), `1` (`PARTIAL` when ambiguous/unresolved operations remain), `2` (`BLOCKED` on tampered, missing, or mismatched journal), or `3` (`UNKNOWN`).

## 8. One Mission from Gate 1 to Closure

For a GitHub repository with an authenticated `gh`, on a new mission branch at the base:

1. At a trusted terminal, grant Gate 1: `kuwaken mission grant --mission-text 'One line' --allow src/ --check <required check>`. Add `--attempts 2` to allow one corrective candidate.
2. Describe the mission to your native provider. After verification it runs `kuwaken mission resume --message 'One line'`, with `--wait 600` to stay until checks settle.
3. At `AWAITING_GATE_2`, review the draft pull request and run `kuwaken mission accept` at a trusted terminal. It accepts that exact commit and closes the mission.

If a session cannot complete a step, it prints the exact command to run elsewhere. Both gates are `POLICY_ONLY`; see [the lifecycle and its limits](DELIVERY_EXECUTOR.md#mission-lifecycle).
