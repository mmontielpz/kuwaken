# Benchmarks and measurements

**No result here shows that KUWAKEN makes anyone more productive or their code better.** These results concern the
**unreleased** reduced core (`2d824ef`, not yet in this repository). The benchmark scripts are not yet published, so
you cannot reproduce them from this page.

## Offline detection (2026-12-29)

23 prepared changes in disposable repositories, no model. Predictions and the decision rule were fixed before the run
by the person who knows the code; all 23 behaved as predicted, so this confirms behaviour rather than discovering it.

| Arm | What it does |
|---|---|
| Tests only | runs the declared tests |
| Tests and Git | also reads `git status` and `git diff` against the agreed paths |
| KUWAKEN | `mission start`, the change, `kw check` |

| Result | Tests only | Tests and Git | KUWAKEN |
|---|---|---|---|
| Should be stopped and in reach (11: scope, failing tests, incomplete evidence) | 5 | 9 | 11 |
| Known blind spots (6) detected | 0 | 0 | 0 |
| False blocks on 6 acceptable changes | 0 | 0 | 2 |
| Median seconds, trivial project, 7 runs | | 0.05 | 0.65 |

- The two extra detections: a new ignored `.env` outside the agreed paths (`git status --ignored` would also show it),
  and checks edited after approval (the other arms record no checks).
- **Not detected by anyone:** a skipped, weakened or deleted test inside allowed paths; wrong behaviour that no test
  covers; edits to already ignored files; writes outside the repository.
- **False blocks:** Python bytecode left by an ordinary test run (set `PYTHONDONTWRITEBYTECODE=1`; `--artifact`
  cannot excuse it) and an undeclared ignored build log (declare it with `--artifact`).
- Human time to read and approve is not included in the timing.

## Real use

One supervised mission with the reduced core, on another project of the author: the change passed after one block
caused by leftover bytecode and a test environment problem. KUWAKEN detected nothing that Git and the tests would not
have. One mission proves nothing either way.

## Size and speed against earlier builds

One Linux x86_64 workstation, Python 3.14.10. A smaller package comes from removing features.

| Measure | `2.0.0.dev1` | `2.0.0a1` | Reduced core |
|---|---|---|---|
| Wheel bytes | 234,375 | 450,260 | 89,336 |
| `--help`, median | 25 ms | 32 ms | 28 ms |
| `doctor`, median | 29 ms | 59 ms | 55 ms |

## Paired real tasks (2026-12-29): the rule was not met

A feature, a bug fix and a refactor, each done with and without KUWAKEN by one person with the same agent, on a reduced
development build (not a published release). The rule was fixed beforehand.

| Condition | Result |
|---|---|
| Quality not worse | met |
| At most one false block | met (none) |
| Prompts and commands rise by at most five per task | **not met**: 25 with KUWAKEN against 3 without, over three tasks |
| Owner time at most 15 % higher | **not met** |
| A detection Git and tests would likely have missed, or owner time down by at least 15 % | **not met** |

One defect was missed. **Decision: keep KUWAKEN as a small personal tool.** Three tasks by one person are not a study:
they cannot show that KUWAKEN never helps, and they give no reason to claim that it does.
