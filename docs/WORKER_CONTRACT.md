# KUWAKEN Headless Worker Contract (`kw worker exec`)

- **Status:** Implemented offline (`CONVERGENCE-002A`, stdlib only, zero external dependencies).
- **Enforcement class:** `post_execution_verification`. KUWAKEN does **not** claim OS-level sandboxing; kernel containment (such as Bubblewrap) is provided externally by an orchestrator (e.g. SHIKI).
- **Standalone preservation:** `kw mission` retains interactive Gate 1 / Gate 2 `YES` unchanged.

---

## Commands

```bash
kw worker exec --spec SPEC --authorization AUTH --receipt RECEIPT
kw worker identity
```

`kw worker identity` is read-only and prints canonical JSON:
```json
{"commit_or_digest": "<64-hex>", "git_head": "<40-hex-or-null>", "name": "kuwaken", "version": "<version>"}
```
`commit_or_digest` is a deterministic SHA-256 over sorted `(rel_posix_path, sha256_hex)` pairs of `kuwaken/*.py` and `scripts/verify_scope.py` under `framework_root()`, so it is identical in Git checkouts and installed wheels and is never `UNKNOWN`.

`kw worker exec` exit codes:
- `0`: worker exited `0`, did not time out, and `scope_check.status == "PASS"`.
- `1`: worker exited non-zero, did not time out, and `scope_check.status == "PASS"`.
- `2`: pre-launch rejection (`BLOCKED`, no agent spawned), timeout, or post-execution `scope_check.status == "BLOCKED"`.

---

## 1. Worker Specification (`kuwaken-worker-spec/1`)

Must be a regular, non-symlink JSON file located **outside** `workspace`. Duplicate keys, `NaN`/`Infinity`, and unknown fields are rejected fail-closed.

| Field | Type | Requirement |
|---|---|---|
| `schema_version` | `int` | Must be `1` |
| `contract` | `str` | Must be `"kuwaken-worker-spec/1"` |
| `run_id` | `str` | Unique run identifier (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`) |
| `provider` | `str` | One of `"codex"`, `"copilot"`, `"codewhale"` |
| `model` | `str` | Requested model identifier |
| `workspace` | `str` | Path to existing non-symlink Git repository |
| `objective` | `str` | Bounded task objective |
| `allowed_paths` | `list[str]` | Non-empty repo-relative paths (no traversal, `.git`, or symlinks) |
| `protected_paths` | `list[str]` | Repo-relative protected paths; must not overlap `allowed_paths` |
| `timeout_seconds` | `number` | Positive timeout; must be `<= auth.max_seconds` |
| `evidence_dir` | `str` | Non-symlink directory outside `workspace` for run marker and logs |
| `executable` *(optional)* | `str` | Explicit provider binary override (primarily for offline testing) |
| `wire_provider` *(optional)* | `str` | Underlying wire provider for `codewhale` (default `"deepseek"`) |
| `task_id` *(optional)* | `str` | Optional upstream task identifier bound into receipt |
| `decision_id` *(optional)* | `str` | Optional upstream routing decision identifier bound into receipt |

---

## 2. Delegated Authorization (`kuwaken-delegated-auth/1`)

An inline authorization block inside `SPEC` is **never** accepted. `AUTH` must be a separate regular, non-symlink JSON file located **outside** `workspace` (mounted read-only under external OS containment).

| Field | Type | Requirement |
|---|---|---|
| `schema_version` | `int` | Must be `1` |
| `contract` | `str` | Must be `"kuwaken-delegated-auth/1"` |
| `issuer` | `str` | Delegating authority identifier |
| `run_id` | `str` | Must match `spec.run_id` |
| `workspace_realpath` | `str` | Must match `os.path.realpath(spec.workspace)` |
| `workspace_head_sha` | `str` | Must match `git rev-parse HEAD` in `workspace` |
| `allowed_paths` | `list[str]` | Must match `spec.allowed_paths` exactly |
| `protected_paths` | `list[str]` | Must match `spec.protected_paths` exactly |
| `provider` | `str` | Must match `spec.provider` |
| `issued_at` | `str \| number` | UTC ISO-8601 or Unix epoch; must satisfy `issued_at < now < expires_at` |
| `expires_at` | `str \| number` | UTC ISO-8601 or Unix epoch; must satisfy `issued_at < now < expires_at` |
| `max_seconds` | `number` | Must satisfy `spec.timeout_seconds <= auth.max_seconds` |
| `max_output_bytes` | `int` | Positive capture limit per stream (`stdout`, `stderr`) |
| `spec_sha256` | `str` | Exact SHA-256 of canonical JSON of `SPEC` (`sort_keys=True`, compact ASCII) |
| `hmac_sha256` *(optional/enforced)* | `str` | HMAC-SHA256 over canonical `AUTH` excluding `hmac_sha256`. Verified via `hmac.compare_digest` whenever `KUWAKEN_AUTH_HMAC_KEY` is set in env **or** `hmac_sha256` is present. `KUWAKEN_AUTH_HMAC_KEY` is always stripped from child env before `Popen`. |

### Non-Replay Identity

Before spawning any subprocess, `kw worker exec` creates `<evidence_dir>/worker-run-<run_id>.json` exclusively (`O_CREAT | O_EXCL | O_NOFOLLOW`, mode `0o600`). Any duplicate `run_id` fails closed with `WORKER_REPLAY_DENIED` without launching the agent.

---

## 3. Worker Receipt (`kuwaken-worker-receipt/1`)

Written atomically (`O_EXCL` temp file + `fsync` + `os.replace` + parent-dir `fsync`) after execution:

- `schema_version`: `1`
- `contract`: `"kuwaken-worker-receipt/1"`
- `run_id`, `kuwaken_version`, `kuwaken_commit` (exact 64-hex runtime digest, never `null`/`UNKNOWN`), `auth_sha256` (SHA-256 of raw `AUTH` bytes), `workspace_head_sha`, `task_id` (`str | null`), `decision_id` (`str | null`)
- `provider`, `agent_version`, `requested_model`, `resolved_model`
- `exit_code`, `timed_out`, `elapsed_seconds`
- `usage` (`dict | null`), `usage_status`, `reported_cost_usd` (`float | null`, never fabricated as `0.0`)
- `uncertainty`: `"none" | "ambiguous_outcome" | "partial_usage"`
- `runtime_denials`: `int`
- `scope_check`: `{"ran": true, "status": "PASS|BLOCKED", "changed_paths": [...], "out_of_scope_paths": [...], "protected_violations": [...], "head_unchanged": true|false}`
- `enforcement_class`: `"post_execution_verification"`
- `stdout_excerpt`, `stderr_excerpt`, `evidence_refs`

---

## 4. Security & Enforcement Boundaries

- **Post-execution verification (`post_execution_verification`):** `scope_check` inspects `git status --porcelain` and `HEAD` after execution. Unauthorized commits (`HEAD` moved), out-of-scope edits, or protected-path edits are reported as `BLOCKED`.
- **No Git delivery capability:** `GIT_TERMINAL_PROMPT=0` and GitHub tokens (`GH_TOKEN`, `GITHUB_TOKEN`, enterprise variants) plus `KUWAKEN_AUTH_HMAC_KEY` are stripped from the child environment before `Popen`.
- **Bounded execution:** Subprocesses run in a new session (`start_new_session=True`); on timeout, the process group receives `SIGTERM`, a short grace period, and `SIGKILL`, recording `timed_out: true`, `uncertainty: "ambiguous_outcome"`, and any partial stream accounting.
- **OS containment (`os_enforced_containment`):** Provided externally (e.g. Bubblewrap read-only bind mounts for protected paths and `AUTH`/`SPEC`), never claimed by KUWAKEN itself.

When the worker receives `SIGINT`, `SIGTERM`, or `SIGHUP`, it cleans up the provider process group and completes the final scope check. The interrupted receipt records `uncertainty: "ambiguous_outcome"`, `timed_out: false`, and an `exit_code` equal to the negative of the worker's received signal number.
