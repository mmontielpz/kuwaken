# Contributing

KUWAKEN is an experimental alpha (`2.0.0a1`) open-source project. Small documentation improvements and reports of confusing steps are useful. Keep the core beginner-friendly, tool-agnostic, and free of mandatory dependencies or services.

## The short path

1. **Clarify intent.** State the problem and what done looks like before you write code. Ask when it is ambiguous.
2. **Plan in proportion.** A small change needs a sentence in the pull request. A new feature, policy change or restructuring needs a plan agreed with a maintainer first.
3. **Test first where behavior changes.** Write the failing test, watch it fail, then make it pass. For a bug, find the root cause before patching the symptom.
4. **Verify with evidence.** Run the documented checks on the exact commit and report the commands and real results. Write `NOT RUN` for anything you did not run.
5. **Review proportionally.** Have someone other than the author read the diff when the authorization or repository rules require independent review, and say so in the pull request when you have it. Self-review is not independent review.
6. **Deliver cleanly.** Use a short-lived topic branch from `main`, open one pull request, and let the merge close the branch.

## Propose a bounded change

- Explain the problem, intended behavior, scope, and how the change will be checked.
- For new features, policy changes, or wider restructuring, agree on the plan with a maintainer before implementation. Use an issue or pull request when repository collaboration is available.
- Keep each change focused. Preserve existing work and avoid unrelated formatting or generated files.

Aim for one useful vertical slice with observable value, then use feedback to choose the next increment. Follow the [incremental delivery guidance](WORKFLOW.md#deliver-one-useful-increment); keep one authoritative task brief and one result record, reusing relevant context and still-valid evidence. Match checks to risk and maturity. A verified PoC, Prototype, or Pilot does not establish production readiness.

## Run the checks

Linux, Python 3.9+ and Git; no network or model calls. From the repository root:

```bash
# Fast local feedback while iterating (target the changed domain, ~1–5s):
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests/test_<module>.py
# Full local verification before handoff / PR:
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
git diff --check
```

If a `copilot` executable is on your `PATH`, two native tests run it; remove it from `PATH` to match CI. CI additionally fixes the set of test modules and allowed skips, requires that the Copilot CLI is absent, runs the declaration validators and builds the wheel twice to compare it; see [`.github/workflows/ci.yml`](.github/workflows/ci.yml). If you change the website, or a file it reads, follow [website/README.md](website/README.md) or rely on the hosted `website` job.

If you installed the project Skill in this checkout, verify its integrity explicitly before you rely on it and before handoff, with the CLI from an installed wheel:

```bash
kuwaken init --repo . --target claude-code --check
```

It must report `CHECK_OK`; it compares the installed files with the bundle of that wheel. It does not show that an agent loads or follows them.

## AI-assisted and agent-authored contributions

AI assistance is welcome. A person must stand behind every issue and pull request: they have read it, can explain it, have the right to submit it and answer review. Say which agent or tool and model materially produced the change (where you know it), what you reviewed yourself, and which checks you ran yourself; an agent's report is not evidence that a check passed. Unattended automated submissions without a responsible person may be closed. Dependency update pull requests from the configured Dependabot are the exception and are reviewed like any change.

## Prepare for review

Read [README.md](README.md) and follow its two human gates and outcome definitions. The contributor remains responsible for accuracy, rights, and verification. Disclose material AI assistance in the change description without uploading private prompts or transcripts.

For documentation changes, check Markdown headings, code fences, local links, terminology, and consistency with the project status. Check external references when changing claims about them. For future code or examples, run the documented deterministic checks and report commands and actual results. State what was not tested and why. Do not claim compatibility based only on a tool's documentation.

Include the problem solved, resulting behavior, validation evidence, and remaining limitations in the review description. A maintainer must explicitly accept the reviewed revision. Acceptance does not independently authorize publication or release.

For GitHub contributions, follow the [optional task-to-merge mapping](WORKFLOW.md#optional-github-mapping). Link the task and result in the PR rather than duplicating them. PR and merge permissions follow repository rules and explicit authorization; an existing approval need not be repeated. Local contributions do not require GitHub.

## Branch & Release Governance (D04)

Current state (hosted settings read on 2026-11-27, with `delete_branch_on_merge` read back on 2026-12-06; they can change): `main` is the GitHub default branch and the single canonical trunk (OD-24, OD-26). A repository ruleset (id 28257917, active) targets `main` only and requires a pull request (zero approving reviews) and the `ci-gate` check (strict), blocks non-fast-forward updates and deletion, and has no bypass actors. Merge commits are the only enabled merge method, repository-wide. Secret scanning and push protection are enabled. The legacy branches `master` and `develop` were documented as frozen and retained (OD-30; absent from the 2026-12-03 remote inventory, see below): a second active ruleset (id 28258852) targets both, restricts updates, blocks deletion and non-fast-forward updates, and has no bypass actors. Their earlier classic protection (a pull request and `ci-gate`, strict; administrators are not bound) is preserved. While frozen, the content of `master`, including the file served by its raw installation URL, cannot change. These are configuration facts verified by read-back; direct-push, force-push and deletion rejection have not been tested. Repository administrators can still change settings, so these rulesets are controls, not impossibilities.

```mermaid
flowchart LR
  TOPIC["feat/* | fix/* | refactor/* | docs/* | test/* | ci/* | chore/* | experiment/*"] -- "PR -> main (ci-gate, merge commit, exact-candidate Gate 2)" --> MAIN["main (single permanent trunk)"]
  MAIN -- "Owner Tag + Pre-Release (separate explicit authorization)" --> REL["Tagged Wheel + SHA-256"]
```

- **Model:** GitHub Flow with trunk-based integration, under BOV governance (OD-39). Adopted standards: Conventional Commits and Semantic Versioning (SemVer). No `develop` branch is used.
- **Permanent branch:** `main` is the sole active canonical branch. `master` and `develop` are documented as frozen legacy branches (OD-30), but neither appeared in the remote branch inventory read on 2026-12-03 and the cause is `UNKNOWN`; see the [draft retirement notice](docs/LEGACY_BRANCH_RETIREMENT.md).
- **One active increment:** one authorized increment, one temporary branch, one pull request into `main`. An idle remote holds `main` only. Active implementation adds one temporary branch, created after Gate 1 authorization. When the increment is delivered, cancelled or suspended, the branch is retired once any evidence it holds is in verified custody; a branch is active work, not evidence storage. An exception needs explicit authorization, a reason and a retirement condition. No extra gate, form or tooling backs this: it is how the existing two gates are applied.
- **Topic branches:** short-lived, semantic and one per change: `feat/*`, `fix/*`, `refactor/*`, `docs/*`, `test/*`, `ci/*`, `chore/*`, `experiment/*`, originating from `main` and targeting `main`. `release/*` is reserved for release preparation or an older-version fix, and needs its own authorization. Existing `work/*` branches are valid historical mission references; do not rename or delete them. Use a separate worktree for concurrent work.
- **Commits and versions:** use [Conventional Commits](https://www.conventionalcommits.org/) (`type(scope): summary`, where `type` matches the branch prefix families) and [SemVer](https://semver.org/). Version and tag changes need release authorization.
- **Gates:** Gate 1 is explicit authorization of the plan, scope and tier. Gate 2 is acceptance of one exact candidate SHA; any new commit needs new acceptance. These are the two ordinary engineering gates.
- **Merge and CI:** merge commits only, after required CI (`ci-gate`, strict) passes on the exact head, with a head-match guard (`--match-head-commit`). After the merge, reconcile the merge commit, remote `main`, the source branch and post-merge CI before recording closure.
- **Branch retirement:** GitHub deletes the head branch of a merged pull request automatically (`delete_branch_on_merge=true`, enabled under owner authorization during Foundation Reset I1 and read back on 2026-12-06; it can change). Any other branch is retired only on explicit owner authorization. The owner may include that authorization in Gate 2, conditional on successful delivery reconciliation; no authorization exists unless it is recorded. Before retiring, verify merged ancestry, evidence retention, dependent or stacked pull requests, active worktrees, and uncommitted or untracked content. Delete a local branch or worktree only when its commits are on `main` and nothing uncommitted or untracked would be lost. PR #77 and PR #78 lost their source branches while the setting was enabled; the responsible actor remains `UNKNOWN`.
- **Releases and maintenance:** releases are annotated tags on `main`, authorized separately from merging. Create `release/X.Y` from a tag only when an older published version needs a fix; fix `main` first, then cherry-pick.
- **Synchronizing an accepted pull request:** the strict check may require merging `main` into an already accepted branch. That creates a new head, and Gate 2 acceptance binds to the exact accepted SHA, so it does not carry over, even when the pull request diff is unchanged. Pass `ci-gate` on the new head, record both head SHAs in the pull request and obtain acceptance of the new SHA before merging.
- **Review policy:** the `main` ruleset requires a pull request and `ci-gate` (strict). The project's own rule is explicit maintainer acceptance (Gate 2) recorded in the pull request; GitHub's approving-review count stays at zero for the one-maintainer model, so a checklist or review click is not an authenticated approval. The ruleset also carries a GitHub-supplied setting for extra approval of unattributed changes; its behavioral effect with zero required approvals is UNKNOWN. A governance or acceptance-policy change never authorizes its own acceptance.
- **Release promotion:** tag experimental releases from `main` only after explicit owner authorization (`RG-2`/`RG-3`); immutable releases and tag protection belong to M-04 and are not enabled.
- **Emergency recovery (approved procedure, not yet exercised):** requires explicit owner authorization; a recorded reason and scope; the minimum necessary temporary settings change, never a standing bypass actor; restoration of the exact ruleset definition; an authenticated read-back against the record; and a recorded incident outcome. Live protections are not disabled to test it.
- **Accepted work and closure:** accepted work is closed only when it is synchronized with the canonical remote (see [Repository-first lifecycle](WORKFLOW.md#repository-first-lifecycle-and-closure)). Publishing commits, branches, packages, tags or releases needs explicit authorization; public visibility is not blanket authorization.
- **Automated checks and updates:** `ci-gate` runs the suite on Python 3.14 and on Python 3.9 unless the change classifier records an explicit omission for a change confined to website files and inert Markdown. Dependabot proposes updates to GitHub Actions pins, which need review and acceptance like any change. Dependency alerts and default code scanning are informative, not required checks. The `website` job installs, builds and tests the site when `website/` or the documents it reads change, and passes without installing Node otherwise; `ci-gate` requires it. The website is published only by the manual `Publish website` workflow on `main`, with owner authorization; merging does not publish it.
- **Commit identity and records:** use your GitHub account's noreply address for commits to this repository so personal addresses stay out of public history. Never commit credentials, personal data or absolute local paths. Restricted evidence stays outside the repository and is indexed in `docs/engineering/EVIDENCE_INDEX.csv`; essential evidence is held in a private companion repository, and restricted originals remain local under the time-limited exception in OD-36.

## Rights and conduct

Submit original work or material you have permission to contribute under the [MIT License](LICENSE). Preserve applicable notices, attribute external ideas, and identify third-party material and its license before inclusion. Do not submit proprietary code, private data, secrets, or copied vendor documentation. Contributions to original project material use the same MIT license.

Follow the [code of conduct](CODE_OF_CONDUCT.md). Report security-sensitive concerns according to [SECURITY.md](SECURITY.md), rather than in public issues.

Versioning policy and unreleased changes are recorded in [CHANGELOG.md](CHANGELOG.md).
