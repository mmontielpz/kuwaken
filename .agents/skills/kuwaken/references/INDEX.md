# KUWAKEN Contextual Engineering Knowledge Index

Load only the references relevant to the active task during the **Bound** phase. Do not load `WORKFLOW.md` wholesale for routine tasks.

## Adaptive Selection Policy

- **Prefer repository conventions first:** Local project instructions, tests, and stricter checks always take precedence over generic guidance.
- **Default efficiency target:** Select **up to 2 modules** (typically 1 practice module + 1 use-case playbook) for routine tasks.
- **Expand when justified:** Load additional modules when task complexity, security/safety risk, cross-cutting architecture, or explicit acceptance criteria require them.
- **Selection honesty:** Reading this index is LLM-guided contextual selection, not deterministic routing. Record which references were consulted only when material to verification or handoff.

## Practice Modules (`practices/`)

| Module | Select When (Intent / Repository Signals / Risk) | Primary Focus |
| :--- | :--- | :--- |
| [architecture-and-design.md](practices/architecture-and-design.md) | New features, module boundaries, API/schema design, dependency changes, refactors | KISS/YAGNI/DRY, acyclic boundaries, trade-offs, compatibility |
| [quality-and-security.md](practices/quality-and-security.md) | Code changes, auth/input/path handling, tests, audits, security-sensitive files | MST testing, ASVS/SSDF secure coding, provenance, anti-self-certification |
| [reliability-and-devops.md](practices/reliability-and-devops.md) | Packaging, installers, CI/CD workflows, releases, rollbacks, flaky infra | Reproducibility, atomic staging/recovery, DORA metrics, CI infra vs. product triage |

## Initial Use-Case Playbooks (`use-cases/`)

| Playbook | Select When | Historical Dogfooding Reference *(not qualified experiments)* |
| :--- | :--- | :--- |
| [repository-audit.md](use-cases/repository-audit.md) | Read-only repo audit, architecture/security inventory, consolidation review | Multi-repo read-only audit (`GLOBAL-T-STRATEGIC-AUDIT-001`) |
| [repository-migration.md](use-cases/repository-migration.md) | Package/CLI/Skill rename, dependency upgrade, contract-preserving migration | FORGI identity migration (PR #66) |
| [website-engineering.md](use-cases/website-engineering.md) | Static docs site, brand assets, CSS/theme, accessibility, Playwright browser checks | Mascot & FORGI website updates (PR #65, PR #66) |

## Native Interaction

| Module | Select When |
| :--- | :--- |
| [native-interaction.md](native-interaction.md) | Using the KUWAKEN native MCP tools or a Gate decision inside Claude Code; terminal fallback |

*(Other use cases — bug fixing, feature work, REST APIs, CLI/TUI, desktop, mobile, AI/ML, legacy modernization — use the core practice modules above until dedicated playbooks are justified by real engineering demand.)*
