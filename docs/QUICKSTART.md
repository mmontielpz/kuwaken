# KUWAKEN Quickstart

This guide walks from installation to your first verified `PASS` and `BLOCKED` result. The CLI uses Python 3.9+ and Git. Ubuntu 24.04 is the tested platform. macOS and Windows are untested.

> **2.0.0a2 is a security maintenance release that removes function.** `kw worker exec`, `kw mission resume`,
> `kw mission accept`, `kw mission reconcile`, `kw doctor preflight --delivery`, native authenticated delivery and
> `kw codex` implement mode refuse. Text elsewhere that describes them applies to earlier builds. See the
> changelog in the source repository.

## 0. From the release

These commands install the `v2.0.0a2` release asset and fail until that release exists. To verify checksums first, download the wheel and `SHA256SUMS` and run
`sha256sum --check --ignore-missing SHA256SUMS`.

```bash
uv tool install https://github.com/mmontielpz/kuwaken/releases/download/v2.0.0a2/kuwaken-2.0.0a2-py3-none-any.whl
kw --version
```

Or with `pip`, in an environment of its own:

```bash
python3 -m venv ~/.venvs/kuwaken
~/.venvs/kuwaken/bin/pip install https://github.com/mmontielpz/kuwaken/releases/download/v2.0.0a2/kuwaken-2.0.0a2-py3-none-any.whl
~/.venvs/kuwaken/bin/kw --version
```

Then try it in a disposable repository:

```bash
cd "$(mktemp -d)" && git init -q && mkdir src && echo 'answer = 41' > src/answer.py
git config user.name Example && git config user.email example@example.invalid
git add -A && git commit -qm base

kw mission start --mission-text "make it 42" --allow src/ --check "grep -q 42 src/answer.py"   # type YES
echo 'answer = 42' > src/answer.py
kw check          # PASS
echo notes > NOTES.md
kw check          # BLOCKED: CHANGE_OUTSIDE_GRANT, NOTES.md
kw mission end --outcome ABANDONED   # type YES; ending is not acceptance
```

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
git clone https://github.com/mmontielpz/kuwaken.git kuwaken-source && cd kuwaken-source
REVISION=$(git rev-parse origin/main)         # or the SHA of the commit you reviewed
git log -1 --stat "$REVISION"                 # read what you are about to build
git checkout --detach "$REVISION"
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python3 -m pip wheel --no-build-isolation --no-deps -w dist .
sha256sum dist/*.whl        # record or compare the digest before distributing the file
```

The same commit, build tool versions, `umask` and `SOURCE_DATE_EPOCH` give the same bytes. A different toolchain can give a different digest. A leftover `build/` directory can change the contents, so build from a fresh clone.

**Install it with `uv tool` (recommended).** With `uv` and a Python 3.9+ already installed, this puts KUWAKEN in an environment of its own. From the directory where you built it:

```bash
umask 022
uv tool install --offline dist/kuwaken-*.whl
kw --version && kw doctor
```

`uv tool install` stops with `Executable already exists: kw` when another program owns that name in the tool folder. If your shell then cannot find `kw`, add that folder to `PATH` with `uv tool update-shell` and open a new shell.

**Or with `pip`, in a new virtual environment that holds nothing else.** `pip` and `uv pip` replace an existing `bin/kw` without asking, even one that belongs to another program, and uninstalling KUWAKEN then deletes it. The package cannot prevent that, so choose a new folder; these commands do nothing if it already exists:

```bash
umask 022
env_dir=$HOME/.venvs/kuwaken   # choose a new folder, for KUWAKEN alone
test ! -e "$env_dir" && test ! -L "$env_dir" && python3 -m venv "$env_dir" && . "$env_dir/bin/activate" &&
  python -m pip install --no-index --no-deps dist/kuwaken-*.whl &&
  kw --version &&
  kw doctor
```

`kw` is the only installed command. Agent sessions start only from the `kw` script your installer wrote: it must match the checksum the installer recorded, run this installation's interpreter, and have a header that means that path literally. Otherwise `kw doctor` reports `launcher: NOT_IDENTIFIED` and says why. That happens with `pip install --user`, a group-writable script (install with `umask 022`), an edited or copied script, an installer that records no checksum, and some folder names: with `pip`, avoid spaces combined with `$`, backticks or backslashes. The check identifies the installation. It is not tamper protection: your account can rewrite both the script and the record.

The wheel carries the CLI and the reviewed Skill bundle. An agent that finds no `kw` command must stop and ask you to install it.

**Optional: pin the wheel by digest.** Take the digest from the reviewed artifact record before installation, not from the file you are about to install. Write `reviewed-requirements.txt` first, with one explicit local path and that digest:

```text
/path/to/kuwaken-2.0.0a2-py3-none-any.whl --hash=sha256:<recorded-digest>
```

```bash
# reviewed-requirements.txt contains that one line.
python -m pip install --no-index --no-deps --isolated --disable-pip-version-check \
  --require-hashes --force-reinstall -r reviewed-requirements.txt
```

Run it only in KUWAKEN's own environment, one that still holds nothing else. Pip refuses missing and mismatched hashes. A local sdist uses the same hash option and also requires `--no-build-isolation` and an already available build backend. For Python package upgrades and downgrades, install the selected reviewed artifact with the same command, then run `kw --version`. Use `python -m pip uninstall kuwaken` in that environment to remove the package and `kw`; it deletes whatever file is at `bin/kw`, so run `kw doctor` first.

From a checkout you can still install in place with `pip install --no-build-isolation --no-deps .`, or run without installing:

```bash
python3 -B -m kuwaken --help
```

**Coming from an earlier build.** Earlier builds installed `kuwaken`, `forgi` and `ai-sdlc`; this one installs only `kw`. Reinstalling the new wheel (`--force-reinstall`, or `uv tool install --reinstall`) removes the old commands, so update your scripts, CI and aliases to `kw`. The package, the repository and `python3 -m kuwaken` keep the name `kuwaken`, and existing baselines, results and grants keep their formats. Installing the previous wheel restores the old commands.

Upgrades and rollbacks: finish or abandon any guided verification run before you replace, upgrade or roll back the installed package, and before you switch the checkout it uses. A verification runner is written for one run and imports the package layout that existed when it was created (`ai_sdlc` before the namespace change, `kuwaken` after). A runner that meets the other layout fails with `ModuleNotFoundError` before it runs any authorized check; start a new run after the change.

### Native `uv` tool lifecycle (optional)

With `uv` and a compatible Python already installed, install or upgrade from a local reviewed wheel. KUWAKEN is not published to PyPI.

Compare the wheel to its recorded digest before using these commands. Use `--reinstall` with the previous verified wheel to downgrade. Pass `--force` only if you mean to replace another program's `kw`.

```bash
uv tool install --offline /path/to/reviewed.whl
uv tool install --offline --reinstall /path/to/next-reviewed.whl
uv tool uninstall kuwaken
```

## 2. Initialize a Target Repository

From anywhere inside the target Git working tree, run:

```bash
kw init
```

Setup checks PATH for `codex`, `agy`, `copilot` and `claude` without running them. Codex, Antigravity and Copilot share `.agents/skills/kuwaken/`. Claude Code uses `.claude/skills/kuwaken/`. If none are found, setup selects the shared `agents` target. PATH detection establishes executable presence only. Setup is offline and requires no API keys. See the [qualification matrix](../QUALIFICATION_MATRIX.md) for separate native Skill discovery and runtime evidence.

Setup publishes exact, root-anchored rules to the local Git `info/exclude` file after all selected bundles verify. Linked worktrees share that file. Git's higher-priority ignore rules still apply, and already-tracked files remain tracked. Setup preserves project instructions and stops on conflicting installations. Use `kw init --dry-run` to preview the automatic target selection.

Use explicit commands to choose one target, check it, migrate an intact older managed bundle, or remove it. The explicit interface manages bundle files only. The local exclusion rules remain after uninstall and can be removed from `info/exclude` if desired. When migrating from an older `ai-sdlc-lite` or `forgi-sdlc` Python distribution, use a fresh environment or uninstall the legacy distribution first to avoid shared package ownership.

```bash
kw init --repo . --target claude-code --dry-run
kw init --repo . --target claude-code --apply
kw init --repo . --target claude-code --check
kw init --repo . --target claude-code --upgrade --dry-run
kw init --repo . --target claude-code --upgrade
kw init --repo . --target claude-code --uninstall
```

### The MCP server in `.mcp.json`

`kw init --repo . --target claude-code --apply` writes a `.mcp.json` whose KUWAKEN MCP server runs the installation that wrote it. An existing file is never edited. When the file cannot be used, `kw init` and `kw claude` stop, change nothing and name the state:

| State | Meaning |
| --- | --- |
| `mcp_config_unsafe` | `.mcp.json` is a link, folder, special file, hard link or too large to read safely. |
| `mcp_config_invalid` | It is not JSON with an `mcpServers` object. |
| `mcp_config_conflict` | A KUWAKEN entry runs another installation or is not written the way `init` writes it. |

`kw claude` reports these inside `MCP_RUNTIME_MISMATCH`. The message says what to do for that state. For a conflict, replace every KUWAKEN entry (one named `kuwaken`, or one that runs `kuwaken.native_mcp`) with the printed entry, keep your other servers, and run `kw init --repo . --target claude-code --check`. Where the file can be set aside whole, the message prints one command that moves it to a new `.mcp.json.kuwaken-saved` name and writes a fresh one. Nothing is deleted or overwritten. The saved copy is untracked: move it out of the repository before Gate 1.

KUWAKEN recognizes its server under another name when the entry runs the module with `-m`: for a `python` command, the module Python itself runs; for any other command, any such argument. It does not recognize wrappers that name the module otherwise (a shell script or `python -c`), and it does not detect a different program later placed at the same interpreter path.

### Existing installations

An installation made by an earlier build can report `installation_version_conflict` even when both builds print the same `kw --version`: the installed bundle differs from the one your CLI ships. Bare `kw init` automatically upgrades intact manifest-verified format-2 managed bundles (`RESULT: UPGRADED`), while refusing legacy format-1 or unmanaged/edited files (`BLOCKED`, with sanitized path diffs). With explicit `--repo`, `--check` and `--apply` still refuse and leave it unchanged; for an intact older installation, run `kw init --repo /path/to/repo --target claude-code --uninstall`, then run the same command with `--apply` and then with `--check` (or use `--upgrade`). Use `--target agents` for `.agents/skills/kuwaken/`.

Add `--dry-run` to `--uninstall` to list what would be removed. Uninstall first verifies the installation against its own manifest: an edited managed file stops it with `installation_content_conflict`, and an added or missing file with `installation_inventory_conflict`. Nothing is removed then. Copy your changes outside the project and inspect them before any retry.

A v2 target contains `SKILL.md`, `framework/LICENSE`, `framework/README.md`, `references/` and `.install-manifest.json`. The manifest lists the exact managed payload. The local framework README preserves existing task-record links. For detailed contracts, templates, adapter evidence and the standalone verifier, run `kw doctor` and use its offline framework root.

The v1 project-local `framework/scripts/verify_scope.py` path is deprecated. It remains available throughout the migration period while you keep the v1 installation and matching wheel. Ordinary install never converts v1. Update scripts to call `kw verify` (or Python on `<framework root>/scripts/verify_scope.py`) before explicitly upgrading each target. Source checkouts and single-file native Skills have no managed receipt. A native provider smoke observation has its recorded platform/version and qualification limits.

Keep the previous offline wheel. The preview lists removed paths. Edited files, extra entries or mismatched hashes stop conversion. On a clean upgrade the new CLI validates both inventories. To roll back, uninstall the intact v2 with its matching CLI and reapply v1 using the previous wheel. Active task records live outside the bundle.

An interrupted upgrade can leave a sibling `.ai-sdlc-lite-upgrade` directory. Further managed operations on that target stop. With other writers stopped, preserve the recovery directory and current target together outside the project. Inspect `previous` (the original bundle), `next` (the staged replacement) and the current target with their matching offline tools. Restore an intact v1 under the original target name or reinstall from your retained wheel into an empty destination, verify with `--check`, then retry. Keep ambiguous files for owner inspection.

### Recover an interrupted automatic install

A reported `PARTIAL` (exit 1) can leave complete or incomplete bundles. Git keeps the original `info/exclude` until setup publishes the prepared rules, so Skill files may be visible to Git while recovery is pending.

From the repository root, run `kw init --repo . --target agents --check` or use `--target claude-code` for that target. Leave verified bundles and missing destinations alone. With other writers stopped, move any incomplete destination outside the working tree for inspection. If `info/exclude.lock` remains, confirm that no process owns it before moving the stale lock out of Git metadata. Run `kw init` again to reuse intact bundles, install missing targets, and add the exclusions.

> **Runtime boundaries & limitations:** Post-execution verification is not runtime confinement, independent command execution is not automatic (re-run required checks at Gate 2), human approval remains required, macOS and Windows qualification is deferred (Linux only), and Experience schema `/1` refuses dotted/leading-symbol `task_id`s or `BLOCKED`/`PARTIAL` reports with empty `failure_reasons`.

## 3. Diagnose Environment and Repository State

```bash
kw doctor [--repo .] [--verbose] [--json]
kw status [--repo .] [--verbose] [--json]
kw --help --all
```

`doctor` and `status` are read-only and never execute repository Git hooks or filters. Pass `--repo PATH` to `doctor` to inspect a specific repository's Skill markers from any working directory; missing or non-directory paths fail closed with exit code `2`. Pass `--verbose` for full framework file details or `--json` for machine-readable output. `kw status` also detects unborn `HEAD` (`no commits yet`), installed project Skills, and read-only local mission grant state (`GRANT_RECORDED` with `binding=UNVERIFIED`, `GRANT_EXPIRED`, or `GRANT_INVALID`). Because `status` never invokes Git, it cannot verify live origin or ancestry binding; execution (`kw check` / `kw verify --mission`) is the binding authority.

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
kw baseline --repo /path/to/repo --out /safe/place/baseline.json   # prints a short summary
kw result-template --repo /path/to/repo --out /safe/place/result.json --baseline-record /safe/place/baseline.json
kw verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json
kw verify --repo /path/to/repo --result /safe/place/result.json --baseline-record /safe/place/baseline.json --format summary
```

`result-template` populates repository-derived fields (`schema`, `baseline_sha`, `baseline_dirty_paths`, `modified_paths`, and `baseline_ignored_paths` when no `--baseline-record` is given; with a record the verifier reads the ignored list from the record, so the template stays small and prints a short summary of the ignored directories instead) and sets fail-closed defaults (`verification: []`, `claimed_status: "BLOCKED"`, `execution_state: "in_progress"`). Before running `verify`, the developer or agent must fill in `task_id`, `allowed_paths`, `modified_paths` (if further changes occurred), observed `verification` entries (`command`, `exit_code`, `evidence`), `claimed_status`, and `execution_state: "complete"`.

By default `verify` prints machine-readable JSON (`--format json`). Add `--format summary` for a concise human-readable terminal view (for example, `Status: PASS (computed: PASS, claimed: PASS)` with modified paths, evidence completeness, failure codes, and guidance) while preserving the exact same exit codes (`0`/`1`/`2`). The summary separates `Scope verification`, `Agent-reported checks` and `Independently executed checks` (`none` when the report states that independent execution is not verified, as in any completed `verify` run, since `verify` never runs commands; `unknown` when the report carries no trust information, for example when verification stopped early), so a `PASS` means no violation was detected in the supplied contract and evidence, not that the recorded checks ran or passed. Re-run the required checks yourself before accepting a result. The JSON output is unchanged.

**Untracked files are not read by default.** `baseline` and `verify` list their names only, so an untracked file that already existed cannot be shown unchanged: outside `allowed_paths` it is `BLOCKED`, inside it the result stays `PARTIAL`. To compare such files by content, pass `--hash-untracked` to both `baseline` and `verify`; that authorizes reading them. Evidence files inside the repository that Git does not track are also refused without that flag.

If the repository is already dirty, capture `kw baseline` before the task and pass it with `--baseline-record`. Pre-existing dirty files that stay exactly as recorded (content, index entry, executable bit, symlink target) keep the result at `PARTIAL` instead of `BLOCKED`; any change to them, an older baseline record without `baseline_dirty_state`, or no record at all is treated as before (`BLOCKED` unless the path is allowed). Re-take the baseline with the current tool if you want this behavior.

`result.json` (`ai-sdlc-lite-result/1`) is the machine-verifiable artifact (`schema`, `task_id`, `baseline_sha`, `baseline_dirty_paths`, `allowed_paths`, `modified_paths`, `verification`, `claimed_status` mandatory; `modified_paths` and `verification[].exit_code` must come from observed evidence). `RESULT.md` is optional human-readable documentation. Commands recorded in `result.json` are **never** executed by `verify`, and unverified claims never produce `PASS`.

### Prepare evidence in one command

Before edits, use a new directory under an existing, writable parent outside Git repositories:

```bash
kw result-template --repo /path/to/repo --prepare-dir /safe/place/attempt-1 \
  --task-id TASK-1 --attempt-id attempt-1 --classification internal
```

This captures a local baseline and creates a blocked, in-progress result draft, a measurement draft and `RECEIPT.md`. The receipt lists their paths, sizes, SHA-256 digests and the preparation time through artifact readback. Unknown mission measurements remain unknown. The command needs no administrator privileges. Local evidence is writable by the capturing account.

If the task requires independent custody, have the operator capture the baseline outside worker write access. For preparation from a readable, protected baseline, supply `--baseline-record FILE --expected-baseline-sha256 HEX` together. The receipt records declared operator provenance and the matched byte digest. It leaves custody unverified. The command references the input in place and does not copy it into worker storage.

Only a complete `RECEIPT.md` marks preparation complete. Keep any partial directory and use a fresh directory if preparation is interrupted. Preparation runs no task checks and grants no approval. Continue with the existing result and verification steps using the recorded baseline.

### Local-first mission startup and deterministic `kw check`

For local-first repositories (with or without a remote; pass `--init-baseline` on a clean fresh `git init` repository with unborn `HEAD` to include one empty baseline commit in Gate 1 authorization):

```bash
kw mission start --mission-text "Implement feature" --allow src/app.py --allow tests/test_app.py \
  --check "python3 -m unittest discover -s tests" [--init-baseline]
kw claude --mode implement [--scoped-tools]   # optional native session (POLICY_ONLY)
kw check [--verbose] [--json]
```

`kw mission start` validates a clean working tree and non-shell check commands before Gate 1 `YES`, creates the approved unborn branch ref conditionally when `--init-baseline` is authorized, binds `local-checks.json` by SHA-256 into `grant.json['mission']`, and captures and validates `baseline.json` outside the repository. `kw check` runs those bound commands with a sanitized environment, writes each run into its own immutable attempt directory `<mission>/evidence/attempts/attempt-NNNN/` (`check-<i>.log`, `result.json`, `check-report.json`, and `attempt-state.json`), and runs `mission_run._grant_verification` plus Frozen Core `scripts/verify_scope.py`. Passing tests alone never yield `PASS`.

The mission text can be written in any language and is stored exactly as typed, never normalized; control and format characters, including direction overrides, are refused (a few invisible letters and variation marks are not). Paths, checks, branch and approver names stay printable ASCII. Runtimes without this support refuse such a grant with `GRANT_INVALID`.

#### Project defaults

Set once what you would otherwise retype; the values live in this repository's own `.git/config` (`kuwaken.*`), are not committed and do not arrive with a clone:

```bash
kw init --set-agent claude --set-check 'npm test' --set-check 'npm run build' --set-artifact 'dist/**/*.js'
kw mission start --mission-text "Fix the parser" --allow src/parser.py   # checks, artifacts and launch from defaults
kw init --show-defaults        # --set-* replaces a setting; --unset check (or all) removes it
```

Settings: `--set-agent claude|agy`, `--set-permission-mode manual|auto`, `--set-check`, `--set-artifact`, `--set-minutes`. A command-line value replaces the default (lists are not merged); `--no-defaults`, `--no-launch` and `--no-auto` suppress them. Gate 1 shows each effective value and where it came from. Defaults are preferences, not authorization: task scope, Git operations and grant expiry cannot be stored.

Every mission fingerprints the `kuwaken.*` entries before Gate 1. A change during authorization grants nothing; a later change blocks `kw check` and `kw mission handoff` until the authorized values are restored (nothing is restored for you). This also applies to your own edits and to other missions of the same repository. It is detection (`POLICY_ONLY`): a same-user process can change a value and change it back unseen, or rewrite the mission records.

#### One-command launch and reviewer handoff (experimental)

```bash
kw mission start --mission-text "Fix the parser" --allow src/parser.py \
  --check "python3 -m unittest discover -s tests" --launch claude|agy [--auto] [--minutes 30] [--allow-commit] [--context notes.md] [--mcp]
kw mission status                 # inside the launched session, or on the mission branch
kw mission handoff                # writes a reviewer bundle and prints the file to give the reviewer
kw mission handoff --record       # validates the verdict.json the reviewer left in that bundle
```

`--launch claude|agy` checks the native CLI, previews the provider Skill installation (`.claude/skills/kuwaken/` for Claude Code; `.agents/skills/kuwaken/` for AGY), and asks one Gate 1 `YES` that covers both the grant and the listed files. Existing files are never overwritten; a conflicting Skill blocks before the question. Only newly created paths are added to `.git/info/exclude`. It then writes a mission brief outside the repository and starts the native provider with the exact brief as its first prompt (`--prompt-interactive` for AGY), so no extra folder has to be trusted. The grant binds the brief (its digest, taken with the base and grant lines blanked), so `kw claude` and `kw agy` in implement mode send the same brief again and refuse one that is missing or changed, or that a session record contradicts, even if `telemetry.json` is gone. A mission granted before this binding is restarted without a brief, as before; other providers never receive it. This detects loss and inconsistency; someone who can rewrite the whole mission directory can defeat it (POLICY_ONLY). **The brief, including `--context`, is visible to other local users in the process list while the session runs: put no credentials, secrets or personal data in it.** KUWAKEN does not scan for them. A brief too large for the command line is refused before Gate 1. Resuming with `claude --resume` or `agy --resume` is outside KUWAKEN and is not recorded. No MCP server is registered unless you pass `--mcp` (Claude Code only; its tools are fixture-only); an existing `.mcp.json` is left as it is.

- **Git operations:** a launched mission grants none. `--allow-commit` grants `stage` and `commit`. Plain `mission start` keeps both.
- **Auto Mode:** `--auto` needs a CLI that lists it and is bound to that exact provider in the grant (a Claude Auto Mode grant never authorizes AGY, and an AGY Auto Mode grant never authorizes Claude). A later `kw claude` or `kw agy` needs `--auto` again. KUWAKEN records the mode it **requested**; the effective mode is `UNKNOWN`, and the native provider may still prompt. Its native mode replaces per-action approval; scope is still checked only afterwards by `kw check`.
- **Outer post-session verification (AGY):** after an AGY session started with `--launch agy` terminates cleanly (`exit 0`), its session record is reconciled, and the live mission/configuration remain valid, KUWAKEN automatically runs deterministic `kw check` from the outer host process and prints a compact outcome. Agent exit `0` is not engineering completion, deterministic `PASS` is not Gate 2 acceptance, and mandatory independent review (`kw mission handoff`) remains required before Gate 2. Existing Claude workflows do not automatically run post-session verification. On failure or interruption, relaunch is suggested only when the mission remains live, intact, and recoverable (not expired, altered, misconfigured, or terminal).
- **Time budget:** `--minutes` is recorded and `NOT_ENFORCED`.
- **Build and test output:** declare each generated file type with `--artifact 'dist/**/*.js'`, or one file with `--artifact next-env.d.ts` (repeatable, shown at Gate 1, fixed for the mission; also on plain `mission start`). Whole folders (`dist/**`) are refused. Only new regular files that are untracked **and** ignored by Git are excused: never instructions, native settings, `node_modules`, databases, keys, `.env*` or files named `credentials.*` or `secrets.*` (this can also block a build file with such a name), and a pattern may not cover a tracked file. A link or special file at or inside a declared place blocks the check; a hard-linked file is not excused. Execute permission is not judged. **Excused files are not certified:** their contents are never read, so they may still hold sensitive information. They are not reviewed, not staged, and not evidence of anything.
- **Agent files:** every mission fingerprints instruction and native configuration files (`AGENTS.md`, `CLAUDE.md`, `.claude/`, `.agents/`, `.mcp.json` and similar), ignored ones included. `kw check` blocks an added, changed or removed one unless `--allow` covers it. A linked folder or special file there refuses the mission. If Claude Code writes `.claude/settings.local.json` during a session, the check blocks.
- **Git filters:** a repository-configured clean, smudge, process or diff program is refused before Git can run it. Filters in your global or system Git configuration are trusted.
- **Limits:** changes inside dependency files that already existed (such as `node_modules`) are not detected. Install dependencies from a lockfile before the mission and confirm results on a clean checkout. Nothing here is a sandbox.
- **After a launched or plain mission:** `kw check`, `kw verify`, commit (if granted) and handoff. A mission started this way records its own branch as the pull request base, so it cannot currently be delivered, reconciled or accepted through KUWAKEN.
- **Sessions:** `telemetry.json` records each start and end. A start with no end is reported as open.
- **Handoff:** the bundle names the candidate tree and diff digest, and says whether the latest `kw check` belongs to these files. Building it adds Git objects but changes no index, ref or file. A recorded verdict has reviewer independence `UNVERIFIED` and is **not** acceptance. No reviewer is launched.

#### Attempt layout and evidence publication

There is no `latest.json`. Each `kw check` invocation allocates the next `<mission>/evidence/attempts/attempt-NNNN/` directory and preserves earlier attempts unchanged. `attempt-state.json`, written last, is the single authoritative commit record for that attempt. The highest-numbered attempt is current; an incomplete or indeterminate newer attempt never falls back to an earlier `PASS`. Every failure after an attempt exists exits non-zero and names the attempt in both JSON and text output.

| Outcome of the highest-numbered attempt | On disk | Consumer action |
| --- | --- | --- |
| `COMPLETE` | `state=complete`, `result.json` and `check-report.json` digests match | A recorded verdict. Accept `PASS` only if also `CONFIRMED` |
| `INCOMPLETE` | no state record, or `state=in_progress` (running or interrupted) | No verdict. Re-run |
| `INDETERMINATE` | `state=indeterminate`, unreadable record, or digest mismatch | No verdict. Re-run |

**`CONFIRMED PASS` rule.** A `PASS` is confirmed only when **all** of the following hold: the consumer observed its own `kw check` invocation exit `0`; that output names attempt `N` and its `result_sha256`; and attempt `N`'s `attempt-state.json` is `COMPLETE` with `status: "PASS"` and matching digests. A `COMPLETE` record whose execution outcome the consumer did not observe is never accepted automatically.

**Recovery.** Run `kw check` again to create a new attempt. Never edit, repair, or delete an earlier attempt. An in-progress attempt and an interrupted one look alike on disk; the new run queues on the mission lock, and check commands run again so they must tolerate repetition. A refusal before an attempt exists changes no evidence; the older record describes only its own run.

**Unattended consumers.** Unattended orchestrators must never accept a `PASS` by scanning disk. Record the observed exit status, attempt number, and `result_sha256` in the orchestrator's own journal before acting; if that observation is lost (crash, restart, kill), re-run within the orchestrator's own retry budget.

### Verify against your grant

For a mission, take the authorized scope from the grant instead of from the result file. Run this before you accept, while the grant is unexpired. `--mission` is the mission directory (`mission_dir`) that holds `grant.json` and `baseline.json`:

```bash
kw verify --repo /path/to/mission-checkout --result /safe/place/result.json --mission /path/to/mission-directory
```

It prints `PASS` and exits `0` only when all of these hold, and otherwise `BLOCKED` with exit `2`:

- The grant is unaltered, unexpired and agrees with its journal, and this is its checkout: same repository, branch and origin, its own `.git` folder, and a `HEAD` that descends from the start commit.
- The baseline is the one captured by `kw mission prepare` at the start commit.
- Every committed, staged, unstaged or untracked path changed since that commit is inside the grant and listed in the result's `modified_paths`. Every untracked path not already recorded in `baseline_ignored_paths` counts as a change regardless of `.gitignore`, `.git/info/exclude`, your global ignore file, or `core.ignorecase`. Because the underlying verifier's `modified_paths` covers non-ignored changes only, newly ignored files left in the checkout are `BLOCKED` (remove generated or cache files, or keep them outside the repository). File contents are compared directly, so `diff.relative`, `assume-unchanged`, `skip-worktree`, filters and attributes hide nothing.
- The result repeats the grant's `allowed_paths`, names no sensitive path outside it and no `ignorable_paths`.
- The ordinary deterministic verification returns `PASS`. A `PARTIAL` is reported as `BLOCKED`.

Grant paths are literal: a path, or a folder ending in `/`. A grant with `*`, `?` or `\` is refused. Because bytes are compared, a checkout that converts line endings or uses filters such as Git LFS is `BLOCKED`, and submodules are not supported. After delivery, check that `head` in the report is the candidate SHA you were shown.

Limits: files already ignored when the baseline was captured are compared by name only, so a change to their content is not seen. It judges the files as they are while it runs, not afterwards. It does not run your checks or observe the agent; re-run them yourself. KUWAKEN does not run this command for you and does not require it before delivery or `mission accept`.

### What `verify` does not check

This release is `supervised` and `POLICY_ONLY`: KUWAKEN records your decisions and its own commands check them. It does not confine the agent.

- Without `--mission`, `kw verify` does not read the grant. It compares the change with `allowed_paths` and `allowed_sensitive_paths` in `result.json`, which the worker can write, so a `PASS` says nothing about what you authorized.
- It does not run your checks or observe the agent. Re-run them yourself.
- Without `--mission`, a repository or global setting can hide a file: with `core.ignorecase=true` on a case-sensitive file system, a new `A.TXT` beside a tracked `a.txt` (including when ignored) is not listed and can pass. `--mission` is not affected.
- A grant limits what KUWAKEN delivers. Git commands typed inside an agent session are limited only by that agent's own permissions.
- `--mode observe` gives a session no authority from a grant. A grant that is present must still be valid for the session to start. It is not a filesystem boundary: what the agent can write is decided by its own permissions.
- Every grant records at least one delivery operation; there is no implementation-only grant.

### Successive missions on one branch

```sh
kw mission end --outcome COMPLETED     # at a terminal; asks for YES
kw mission start --mission-text "Next task" --allow src/ ...
```

`mission start` picks the mission directory: the first mission of a repository and branch uses the default one, later ones are numbered siblings (`<id>-2`, `<id>-3`). Nothing is moved, deleted or rewritten. A new mission starts only when the earlier ones are **ended** (`kw mission end`) or **closed** (Gate 2 closure receipt). An expired or interrupted mission is not superseded: end it.

Without `--mission`, commands use the one unfinished mission, or the latest if all are finished. With two or more they refuse (`MISSION_AMBIGUOUS`) and print the directories.

| Outcome | Meaning (your declaration only) |
|---|---|
| `COMPLETED` | you are done with it |
| `ABANDONED` | you are dropping it; the only choice for an unfinished operation or an unreadable or partial mission |
| `INTEGRATED_OUTSIDE` | the work was integrated without KUWAKEN acceptance |

An end record is **not** acceptance, verified integration or evidence that checks passed. It records the HEAD, tree, clean state and last check it saw, contacts no remote and cannot be undone. An ended or closed mission can still be read (`kw mission status --mission DIR`) but cannot be launched, checked, handed off or delivered.

Limits (`POLICY_ONLY`): the in-session refusal relies on an environment variable, and typed `YES` does not authenticate you against another process of your user, which can also edit or remove records. Missions in `--mission` directories of your own are not discovered, so one left unfinished there does not block a new one. One working tree runs one mission at a time.

**Do not run an older `kw` on a branch that has ended missions.** It ignores end records and always reads the first directory: its `check` can report `PASS` against that old grant. Such a result is not evidence. If you must roll back, pass `--mission` with the newest directory to every command.

## 6. Interpreting Outcomes

| Status | Exit Code | Meaning |
| --- | --- | --- |
| `PASS` | `0` | Operator baseline record supplied, clean baseline, all changes within `allowed_paths`, required checks recorded, no violation detected. It does not show that a check ran. |
| `PARTIAL` | `1` | Incomplete or unproven: no baseline record, dirty baseline, content Git does not list, a check declared non-live, or unsealed evidence when `--require-sealed` is set. |
| `BLOCKED` | `2` | Out-of-scope, protected, test, or governance modification, missing evidence, hash mismatch, or invalid contract. |
| `UNKNOWN` | `3` | Unreadable or invalid input (used by `delivery` preflight; `verify` fails closed as `BLOCKED` exit `2`). |

## 7. Controlled Local Delivery

Run `kw delivery --help` (or `-h`) at any time for a read-only summary of delivery subcommands and flags without initiating any delivery operation.

After verification passes, create a sealed delivery plan (`operations: ["commit"]`), verify it, and execute a local-only commit with an external journal and interactive terminal confirmation:

```bash
kw delivery plan --repo /path/to/repo --input /safe/place/delivery-request.json > /safe/place/delivery-plan.json
kw delivery verify --repo /path/to/repo --input /safe/place/delivery-plan.json
kw delivery execute --repo /path/to/repo --input /safe/place/delivery-plan.json \
  --journal /safe/place/delivery-journal.jsonl --author-name "Owner" --author-email "owner@example.com"
```

`delivery execute` only performs the bounded local commit (no push, pull request, or remote mutation), stores the hash-chained journal outside the repository, and requires typing `YES` in an interactive terminal. Non-interactive runs and JSON-only approvals fail closed with no repository mutation.

Interactive TTY confirmation is an operational safeguard, not cryptographic human authentication. A process with the same OS-user privileges may allocate a PTY and simulate interactive input.

To reconcile an interrupted local delivery from its external journal without re-running Git mutations or rolling back automatically:

```bash
kw delivery recover --repo /path/to/repo --journal /safe/place/delivery-journal.jsonl \
  --repository https://example.invalid/owner/repo --branch feature/branch
```

`delivery recover` is observe-only with respect to Git (never commits, retries, or rolls back), may append reconciliation events to the external journal, and exits `0` (`RECONCILED`), `1` (`PARTIAL` when ambiguous/unresolved operations remain), `2` (`BLOCKED` on tampered, missing, or mismatched journal), or `3` (`UNKNOWN`).

## 8. One Mission from Gate 1 to Closure

For a GitHub repository with an authenticated `gh`, on a new mission branch at the base:

1. At a trusted terminal, grant Gate 1: `kw mission grant --mission-text 'One line' --allow src/ --check <required check>`. Add `--attempts 2` to allow one corrective candidate.
2. Describe the mission to your native provider. After verification it runs `kw mission resume --message 'One line'`, with `--wait 600` to stay until checks settle.
3. At `AWAITING_GATE_2`, review the draft pull request and run `kw mission accept` at a trusted terminal. It accepts that exact commit and closes the mission.

### When Gate 1 reports `UNTRACKED_OUTSIDE_SCOPE`

Delivery does not read your global ignore file, so a file hidden only by it still blocks the grant. List what is refused:

```bash
git -c core.excludesFile=/dev/null ls-files --others --exclude-standard
git check-ignore -v --no-index -- PATH
```

Native providers can create local configuration after the mission is prepared; Claude Code writes `.claude/settings.local.json` when you approve a project MCP server or a lasting permission. Move the file out of the checkout, or, if you created it on purpose, add that exact path to `.git/info/exclude`, never a whole provider directory. KUWAKEN may not detect later changes to an excluded file, so this is not a security boundary; review it, and prefer one-time permission approvals.

A baseline captured before the file existed keeps `kw verify` at `BLOCKED`. Capture a new one with `kw mission prepare` and the same `--checkout` and `--branch` but a new empty private `--mission` folder, then grant and verify against it. The refusal prints these commands; when you have untracked files inside the grant they move them aside first and back afterwards, and when tracked files are modified they print no command.

Native plan approval and permission prompts are not Gate 1 or Gate 2: only `mission grant` and `mission accept` record them.

If a session cannot complete a step, it prints the exact command to run elsewhere. Both gates are `POLICY_ONLY`; see [the lifecycle and its limits](DELIVERY_EXECUTOR.md#mission-lifecycle).
