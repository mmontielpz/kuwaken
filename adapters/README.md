# Provider adapter declarations

`ai-sdlc-adapter/1` is a small, provider-neutral description of what the repository's own records say about a
coding-agent provider. **A declaration is data. It never runs a provider, probes a version, reads credentials or
provider configuration, or authorizes anything.** It is not a qualification.

Provider-specific files stay authoritative for their own fields: the [Codex declaration](agents/codex/README.md)
and the [Godot adapter](https://github.com/mmontielpz/kuwaken/blob/main/adapters/godot/README.md) are unchanged. The BOV workflow, the
[result contract](../RESULT_CONTRACT.md) and the verifier are reused as they are.

## Files

| Path | Purpose |
| --- | --- |
| `adapter-contract.schema.json` | Field definitions and the single source of the allowed names (`x-vocabulary`) |
| `agents/<provider>/provider-adapter.json` | One declaration each for `claude-code`, `copilot` and `codex` |
| `../kuwaken/adapters.py` | Read-only validator and matrix renderer (standard library only) |

## Commands (read-only)

```bash
python3 -m kuwaken adapter list
python3 -m kuwaken adapter validate [--config FILE --project DIR]
python3 -m kuwaken adapter matrix [--json]
kw adapter profile --provider copilot [--repo PATH] [--mission DIR] [--evidence DIR] [--mode observe|implement] [--allow-kuwaken] --format json
```

Profiles are diagnostics for every provider. They are not launch commands and grant nothing; `kw <provider>` performs admission again at dispatch.

Exit 0 means every checked declaration is valid (or a profile was derived safely); exit 2 means at least one is invalid or the contract cannot be
loaded. None of these `adapter` commands executes a provider, uses the network, writes a file, or modifies global provider configuration.

## Native provider launch

```bash
kw copilot [--repo PATH] [--mission DIR] [--evidence DIR] [--allow-kuwaken] [--no-auto-update]
```

`kw copilot` reuses the same read-only General Adapter profile derivation (`derive_profile` in `kuwaken/adapters.py`) and launches the resolved native `copilot` CLI in an interactive terminal without touching `~/.copilot/`:

- **Absent grant:** defaults to `observe` (zero `write(...)` rules; never silently escalates permissions).
- **`--mode observe`:** takes no authority from a grant. A grant that is present must still be unaltered, unexpired and bound to this checkout. The provider's own permissions stay authoritative; this is not a filesystem boundary.
- **Valid persisted Gate 1 grant:** selects `implement` (`POLICY_ONLY`, grant-bound `<digest>`) with `write(<abs-path>)` scoped strictly to `grant.json`'s `allowed_paths`, injecting non-authoritative `KUWAKEN_*` session context and placing this installation's `kw` directory at index 0 of child `PATH`.
- **Invalid/expired/altered/mismatched grant, unsafe path, missing executable, nested `KUWAKEN_SESSION=1`, or non-TTY:** fails closed (exit 2) without fallback.
- **Grant checks:** as for the other providers in either mode, a present grant must be unexpired and bound to this checkout (branch, start commit, origin, its own `.git` folder) at admission and again just before launch.
- **Environment:** the session inherits yours, including GitHub token variables, because Copilot signs in with GitHub. KUWAKEN removes none of them.
- **Opt-in `--allow-kuwaken`:** explicitly enables `shell(kw:*)` and `shell(<path-to-kw>:*)` (both classified `POLICY_ONLY`, not read-only enforced).
- **Opt-in `--no-auto-update`:** passes `--no-auto-update` for controlled qualification runs without permanently disabling CLI updates.
- **Limits:** absence of `write(...)` rules and `--add-dir` path access are `POLICY_ONLY`, not strict read-only technical enforcement; interactive folder trust confirmation on a new directory is a native Copilot CLI limitation (not bypassed); `--sandbox` OS confinement is `NOT VERIFIED` where `slirp4netns` is absent; permission changes require starting a new native session while mission state persists; noninteractive (`-p`) dogfooding results remain distinct from interactive qualification. Future homogeneous providers (`codex`, `claude`, `agy`, `grok`, `opencode`) follow the same contract when qualified.

## Capability states

| State | Meaning | Requires |
| --- | --- | --- |
| `SUPPORTED` | Previously observed with recorded evidence | basis `observed` and an evidence file |
| `NOT_QUALIFIED` | Documented or configured, but not exercised | basis `documented` or `configuration` and an evidence file |
| `UNKNOWN` | Insufficient evidence | basis `none`, no evidence |
| `UNSUPPORTED` | Evidence confirms absence | basis `observed` or `documented` and an evidence file |

Capabilities (exactly these): `version_detect`, `skill_install`, `skill_discovery`, `skill_invocation`,
`instruction_file`, `noninteractive_run`, `structured_output`, `resume`, `cancellation`, `timeout`,
`native_sandbox`, `native_approval`, `usage_reporting`. Providers do not expose identical features; an unrecorded
feature is `UNKNOWN`, never assumed.

## Rules the validator enforces

- `execution_authorized` is `false`; `qualification.smoke` and `qualification.deep` are `NOT_RUN`.
- `provider_version.observed` is a historical observation or `null`; `compatibility_claim` is `none`. No automatic
  version probing exists, and no compatibility with an installed version is claimed.
- Duplicate JSON keys, unknown fields, non-finite numbers, files over 64 KiB, symlinks and malformed JSON are rejected.
- Evidence and instruction paths are repository-relative regular files inside the project: no absolute paths,
  traversal, globs or symlinks.
- Text must be display-safe: control, format, surrogate, private-use, line/paragraph separator, replacement and
  non-ASCII space characters are rejected. Untrusted text in messages is shown ASCII-escaped.

## Limits

Declaration validity is configuration consistency only. It does not establish that a provider is installed, that a
version works, that a Skill is discovered, what a native sandbox or approval policy enforces, or that a task may run.
Live discovery, execution, cancellation and timeout behavior require separately approved qualification (CODEX-003,
CODEX-004 and the equivalent gates for other providers).

## Native Codex launcher

`kw codex --repo PATH --mode observe` opens the native interactive CLI after a read-only configuration check. `--mode implement` requires a valid persisted Gate 1 grant bound to that checkout, branch and base. Without an explicit mode, an existing grant selects implement mode. In either mode a present grant is validated at dispatch. The profile command's JSON is diagnostic and does not authorize launch.

The supported configuration subset is explicit native Codex 0.174.0, 0.178.0, 0.179.0 and 0.180.0 on Linux. With 0.180.0 the writable entries must be directories: its sandbox does not start with a single-file write entry. The profile may also need a read entry for the Codex installation directory, so that the sandbox can run Codex itself. KUWAKEN reads the effective configuration and requirements over one short-lived local stdio connection without opening a model thread. It passes no permission overrides. Observation requires native read-only settings. Implementation requires a named, non-inherited profile with literal absolute filesystem entries, `:minimal` read access, disabled command network access, and write entries within the exact grant or its authorized directories. Explicit worker evidence is a separate private directory and must have its own write entry. Broad workspace permissions, unknown policy, managed requirements outside this subset, and unverified paths stop before launch. Native tool rules and runtime enforcement remain authoritative. Fixture coverage does not establish runtime enforcement.

Both modes retain native approvals. Gate 1 and Gate 2 stay explicit owner decisions with POLICY_ONLY assurance. The interactive CLI receives the existing validated session context. Guided execution reuses the same check and starts one ephemeral worker. Use existing mission status and resume for delivery recovery. Resume of a native conversation through this wrapper is outside this slice. Missing usage, native prompt counts and unverified enforcement are UNKNOWN.
