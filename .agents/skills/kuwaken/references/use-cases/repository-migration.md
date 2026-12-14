# Use Case: Repository Migration (Identity, Package, Skill, or Contract)

*Select alongside [architecture-and-design.md](../practices/architecture-and-design.md) and [reliability-and-devops.md](../practices/reliability-and-devops.md) when migrating package names, CLIs, Skills, or dependencies.*

## Core Migration Invariants

- **Decouple brand from frozen technical contracts:** Preserve internal import namespaces (e.g. `ai_sdlc`), legacy CLI aliases (e.g. `ai-sdlc`), and frozen schema identifiers (`/1`) unless a breaking change is explicitly authorized.
- **Preserve Git history:** Use `git mv` for relocated canonical files so `git log --follow` remains intact.
- **No duplicate active Skills or silent overwrites:** Detect legacy Skill installations (`.agents/skills/ai-sdlc-lite`, `.claude/skills/ai-sdlc-lite`), refuse duplicate installs on `--apply`/`--check`, and require explicit `--upgrade` for atomic migration.
- **Preserve user modifications:** Validate existing installations against their ownership manifest before modifying or removing; fail closed if a user edited managed files.

## Mandatory Isolated Lifecycle Checks (Lessons from PR #66)

Before Gate 2 acceptance, verify in **isolated temporary virtual environments and disposable Git repos**:
1. **Clean package migration:** Install legacy wheel → **uninstall legacy distribution first** → install new wheel → verify both primary and legacy CLIs + Python import.
2. **Coexistence & file-ownership hazard:** Test installing the new distribution over the legacy one without uninstalling; if both own shared modules or scripts (`ai_sdlc/`, `bin/ai-sdlc`), uninstalling the legacy package later can delete shared files and break the new CLI. Document the required uninstall-first order (or fresh venv) explicitly.
3. **Rollback:** Uninstall the new package/Skill and confirm clean restoration of the previous baseline.
4. **Two-build reproducibility:** Build two independent wheels from the exact candidate (`umask 022`, `SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)`) and verify byte-for-byte SHA-256 identity.

## Common Failure Modes

- Forgetting to update `distribution-manifest.json`, bundled doc relative links, or adapter schema paths when moving a canonical Skill.
- Installing a new Skill slug alongside a legacy slug, leaving agents with duplicate conflicting instructions.
- Uninstalling a legacy distribution after overlapping install and deleting shared entrypoints.

## Minimum Sufficient Evidence

- Full regression suite + dedicated migration/preservation tests (`PASS`).
- Isolated venv package lifecycle + rollback log and two-build identical SHA-256 hashes.
- `kw verify --require-live` (`PASS`) and green required CI (`ci-gate`).
- *Historical dogfooding reference (not a qualified experiment):* `FORGI-IDENTITY-MIGRATION-001` (PR #66, merged `cce7b89a`).
