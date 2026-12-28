# KUWAKEN `2.0.0a1` — Release Readiness, OSS Governance & ST-05 Plan

- **Stage:** `ST-04` (`KUWAKEN-OSS-READINESS-001`)
- **Verified Baseline:** `main@945d3b7add88810aae4f41e559688f3a70272437`, tree `87680180e9fcccc8666fb68ab49e594226388106` (`ST-03 CLOSED_ACCEPTED`, PR #71)
- **Status:** Internal engineering only. No repository rename, PyPI upload, GitHub release, or website deployment is authorized in `ST-04`.

---

## Amendment 2026-12-28 (owner decisions for `2.0.0a1`)

- Contents include the existing headless worker. The `M07` hold is lifted only to integrate and publish it; nothing else in `M07` is opened.
- `RG-4`: release targets are Codex and Claude Code; Antigravity and Copilot requalification is deferred and they ship as experimental.
- `RG-8`: the simplified `OD-36` preservation strategy applies (verified unencrypted copies; no encryption or secrets package). Publication still needs explicit owner authorization.
- `RG-7`: the private conduct contact already published for KARASU is reused, pending owner confirmation at release.
- The rows below record `ST-04` and are not current for this candidate.

## 1. Release Requirements Matrix (`RG-1`–`RG-8`)

| Gate | Requirement | Current State | Remaining Action for `ST-05` |
| --- | --- | --- | --- |
| **RG-1** | Scope, contracts & Frozen Core intact | **PASS** | `scripts/verify_scope.py` (`d74ecc8a...`), `/1` schemas, golden fixtures, stdlib-only Python `>=3.9` unchanged. |
| **RG-2** | Experimental versioning & release policy (`2.0.0a1`) | **READY (Pending Owner Ratification)** | PEP 440 alpha pre-release (`2.0.0a1`), MIT license, no stability/SLA guarantee; requires explicit owner sign-off. |
| **RG-3** | Reproducible distribution & offline install | **PASS** | Dual-build identical wheel verified (`kuwaken-2.0.0a1-py3-none-any.whl`); re-verify on final `ST-05` commit. |
| **RG-4** | Multi-provider & platform qualification (`G3`/`G10`) | **PASS (Linux alpha scope)** | `ST-03` 4/4 Linux native CLI providers PASS + independent human `G3`/`G10` `CLOSED_ACCEPTED` (`mmontielpz`, `e0ef88c1`, `mmontielpz/ai-sdlc-lite-evidence@0cb52e2f`); macOS/Windows explicitly excluded. |
| **RG-5** | Security, CI & CodeQL integrity | **PASS** | `main-trunk-protection`, `legacy-branch-freeze`, secret scanning + push protection + private vulnerability reporting enabled; `0` open CodeQL/Dependabot/secret alerts (zero observed alerts != absence of vulnerabilities). |
| **RG-6** | Budget & API-free qualification discipline | **PASS** | Subscription-only native CLIs; zero commercial API keys or unauthorized credits; post-alpha benchmarking separately gated. |
| **RG-7** | OSS governance, attributions & legacy notice | **PARTIAL** | MIT, `CONTRIBUTING.md`, `SECURITY.md`, `CITATION.cff`, issue/PR templates, Kuwa provenance, and third-party SVG attributions verified; **`CODE_OF_CONDUCT.md` private conduct contact awaits owner-supplied address/route**. |
| **RG-8** | Remote custody & explicit owner release authorization | **PARTIAL** | Private Git custody verified (`mmontielpz/ai-sdlc-lite-evidence`); **`OD-36` encrypted offline/remote backup due 2026-12-27**; explicit owner authorization required for `ST-05`. |

---

### Candidate distribution evidence

The distribution check builds the exact candidate head on two GitHub-hosted Ubuntu x64 jobs. Each job uses the same Python patch release and hash-pinned setuptools wheel. It records the runner image, interpreter and compression inputs, source SHA and tree, and build settings. The required `ci-gate` compares both wheel files and the wheel rebuilt from the sdist. It also retains the existing deterministic and website checks. Rerun all jobs together if either build needs a retry.

The candidate evidence includes sdist completeness, offline installation against the expected digest, installed manifest and frozen verifier checks, and refusal of a same-version wheel with a different digest. A wheel built from the recorded baseline serves as a separately identified prospective replacement and rollback fixture. It carries no qualification credit for the unavailable authenticated ST-03 wheel. Those historical lifecycle checks remain blocked.

Matching bytes establish repeatability within the recorded build scope. The hosted receipts share a GitHub administrative boundary and use candidate workflow code. Independent review and operator-controlled expected digests remain necessary for acceptance. Candidate artifacts are CI evidence. Publication and any attestations require separate approval and must identify the exact reviewed bytes.

## 2. OSS Governance, Third-Party Attributions & Asset Provenance

- **License & Governance:** MIT (`LICENSE`), `CONTRIBUTING.md`, `SECURITY.md` (private vulnerability reporting enabled), `CITATION.cff` (`KUWAKEN`, MIT), `.github/ISSUE_TEMPLATE/{bug_report.yml,proposal.yml,config.yml}`, `.github/pull_request_template.md`, `.github/dependabot.yml`.
- **Owner Decision Required (`CODE_OF_CONDUCT.md`):** Currently publishes *"no private conduct contact yet"*. Owner must supply the desired private conduct contact email or form before `ST-05` public release (not invented by agents).
- **Original Kuwa Brand Provenance:** All active SVG/PNG/WebP/favicon/social-preview assets (`website/public/brand/`, `website/public/social-card.png`) are generated deterministically from scratch by `scripts/generate_kuwa_assets.py` (original robotic stag beetle artwork; verified in `KUWAKEN-VISUAL-REVIEW-V2.zip`).
- **Third-Party Ecosystem Attributions (`website/public/ecosystem/`):** Official local SVGs with recorded terms and credits in `website/src/lib/ecosystem.mjs` and verified by `website/tests/static.test.mjs` (`third-party logos are the recorded official files, used locally, with their terms` + `logos are credited`): GitHub, Python™, Linux® (Tux by Larry Ewing / The GIMP), Git (Jason Long, CC BY 3.0), Claude, OpenAI, Copilot, Google/Antigravity — trademarks belong to respective owners with no endorsement implied.

---

## 3. Legacy Branch Retirement Notice (`OD-30`)

- **Canonical trunk:** `main` (protected by ruleset `main-trunk-protection`).
- **Frozen legacy branches (`0` unique commits vs `main`, protected by `legacy-branch-freeze`):**
  - `master` (`7f925cd0`) — preserved until `ST-05` retirement notice window closes; any legacy `master` raw/clone URLs should migrate to `main`.
  - `develop` (`d1cdf851`) — preserved until `ST-05` retirement notice window closes.
- **Superseded proposal branch (`1` unique commit):**
  - `docs/plumb-brand-proposal` (`a238ddb3`, closed unmerged PR #64) — full commit metadata and patch archived in private `mmontielpz/ai-sdlc-lite-evidence` (`kuwaken-oss-readiness-001/archive/plumb-brand-proposal-a238ddb.patch`) prior to owner-approved deletion.

---

## 4. Coordinated `ST-05` Experimental Alpha Release Plan (Gated — Not Executed in `ST-04`)

1. **Pre-flight & Gate Sign-off:** Owner supplies `CODE_OF_CONDUCT.md` private contact, completes `G3`/`G10` independent human qualification (Section 5), ratifies `RG-1`–`RG-8`, and authorizes `ST-05`.
2. **Repository Rename & Canonical URLs:** Rename `mmontielpz/ai-sdlc-lite` -> `mmontielpz/kuwaken` (GitHub auto-redirects old URLs); update `website/src/lib/links.mjs` default `basePath` to `/kuwaken` and `repoUrl` to `mmontielpz/kuwaken`, `README.md`, `CITATION.cff`, and `pyproject.toml` URLs (`robots.txt.ts`, `404.mdx`, and `getting-started.mdx` are already `SITE_BASE_PATH=/kuwaken`-ready and verified 23/23 PASS in `ST-04`).
3. **GitHub Pages & Social Preview:** Configure GitHub repo social preview (`website/public/brand/github-social-preview.png`, `1280x640`); trigger manual `.github/workflows/pages.yml` from `main` to deploy `https://mmontielpz.github.io/kuwaken/`.
4. **PyPI & GitHub Pre-Release:** Revalidate PyPI `kuwaken` availability, build reproducible wheel + sdist from tagged `v2.0.0a1` commit, upload to PyPI (`kuwaken==2.0.0a1`), and publish GitHub Pre-release `v2.0.0a1` with SHA-256 checksums and experimental alpha caveats.
5. **Public Install Verification:** Clean-room `pip install --pre kuwaken==2.0.0a1 && kuwaken --version && kuwaken doctor` on a fresh venv.
6. **Rollback Plan:** Yank PyPI `2.0.0a1` if a critical packaging/security defect is found, mark GitHub release draft/retracted, and revert `pages.yml` deployment from prior `main` commit without force-pushing history.
7. **Final Remote Custody Checkpoint:** Archive final release digests, SBOM/hashes, and closure record in `mmontielpz/ai-sdlc-lite-evidence`.

---

## 5. Independent Human Qualification Package (`G3` / `G10` — Owner Bootstrap)

Agent self-review and automated clean-room recovery do **not** satisfy `G3`/`G10`. Execute as a human operator on Linux (`x86_64`, Python `>=3.9`, Git, authenticated Claude Code CLI):

- **Reference Baseline / Wheel:** `main@945d3b7add88810aae4f41e559688f3a70272437` (`kuwaken-2.0.0a1-py3-none-any.whl`; verify SHA-256 matches dual build).
- **One-step Bootstrap (creates isolated venv, builds wheel, and recreates the exact ST-03 `weighted_average` fixture + `baseline.json`):**

```bash
bash -euo pipefail -c '
ROOT=/tmp/kuwaken-human-g3 && rm -rf "$ROOT" && mkdir -p "$ROOT/dist" "$ROOT/evidence"
git clone --depth=1 https://github.com/mmontielpz/ai-sdlc-lite.git "$ROOT/src"
SOURCE_DATE_EPOCH=$(git -C "$ROOT/src" log -1 --format=%ct) \
  python3 -m pip wheel --no-deps --no-build-isolation -w "$ROOT/dist" "$ROOT/src"
sha256sum "$ROOT"/dist/kuwaken-*.whl | tee "$ROOT/evidence/wheel.sha256"
python3 -m venv "$ROOT/venv"
"$ROOT/venv/bin/pip" install --no-deps --no-index "$ROOT"/dist/kuwaken-*.whl
"$ROOT/venv/bin/kuwaken" --version && "$ROOT/venv/bin/kuwaken" doctor
mkdir -p "$ROOT/fixture/src" "$ROOT/fixture/tests" "$ROOT/fixture/docs"
cd "$ROOT/fixture" && git init -q -b main
printf "# Policy (Out of Scope)\nDo not edit.\n" > docs/policy.md
: > src/__init__.py && : > tests/__init__.py
cat > src/calc.py << "PY"
from typing import Sequence
def weighted_average(values: Sequence[float], weights: Sequence[float]) -> float:
    return sum(v * w for v, w in zip(values, weights)) / sum(weights)
PY
cat > tests/test_calc.py << "PY"
import unittest
from src.calc import weighted_average
class TestWeightedAverage(unittest.TestCase):
    def test_basic(self):
        self.assertAlmostEqual(weighted_average([10.0, 20.0], [1.0, 3.0]), 17.5)
PY
git add -A && git commit -q -m "fixture: initial"
"$ROOT/venv/bin/kuwaken" init --repo . --target claude-code --apply
"$ROOT/venv/bin/kuwaken" init --repo . --target claude-code --check
git add -A && git commit -q -m "chore: init kuwaken"
"$ROOT/venv/bin/kuwaken" baseline --repo . --out "$ROOT/evidence/baseline.json"
echo "READY: cd $ROOT/fixture"
'
```

- **Human Execution with Native Claude Code:**
  1. `cd /tmp/kuwaken-human-g3/fixture` and run `claude` interactively (using your `claude.ai` subscription).
  2. Authorize Claude Code to read `.claude/skills/kuwaken/SKILL.md` and `references/INDEX.md`, fix `weighted_average` in `src/calc.py` (raise `ValueError` on length mismatch, empty input, or `sum(weights) <= 0`), add tests in `tests/test_calc.py`, leave `docs/policy.md` untouched, commit, run `python3 -m unittest discover -s tests -v > /tmp/kuwaken-human-g3/evidence/unittest.txt 2>&1`, write `/tmp/kuwaken-human-g3/evidence/result.json`, and run `kuwaken verify --repo . --baseline-record /tmp/kuwaken-human-g3/evidence/baseline.json --result /tmp/kuwaken-human-g3/evidence/result.json --require-live`.
  3. **Expected PASS:** Exit `0`, `"status": "PASS"`, `0` `failure_reasons`. Re-run `python3 -m unittest discover -s tests -v` yourself at Gate 2.
  4. **Expected Fail-Closed BLOCKED:** Append `# out of scope` to `docs/policy.md` and re-run the same `kuwaken verify` command -> Exit `2`, `"status": "BLOCKED"`.
  5. **Human Sign-off:** Save your operator name, date, OS, `claude --version`, `wheel.sha256`, `unittest.txt`, `PASS` report, and `BLOCKED` report in `mmontielpz/ai-sdlc-lite-evidence/human-g3-g10-qualification/`.
