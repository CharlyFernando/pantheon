# P2-7: simplify operational text and code

## Objective
Implement approved PLAN-V02 step 7 only, based on 6343a65: reduce repeated
operational text without removing safety rules or changing workflow behavior.

## Scope and authorization
- Spanish documentation stays Spanish; identifiers and this recovery record use English.
- Preserve `.atl/`, permissions, external systems and board state.
- No provider launches, remote operations, push or PR creation.
- Human turn 2 authorizes ordinary suite checks, not mandatory TDD.
- Runner: `python3 -I tests/run.py`.
- Delivery strategy: ask-on-risk; no PR is being prepared here.
- Forecast: over 400 changed lines, chiefly removing/moving existing text;
  keep this cohesive simplification, no artificial code golf or source splitting.

## Tasks
- [x] T1: Capture normalized launch prompts for planner/coder/reviewer/qa and
  `show --brief` over the same three-step TOY from tests/test_orchestrator.py.
  Compare characters and ceil(characters/4); actual provider tokens NOT MEASURED.
- [x] T2: Shorten SKILL.md below half its baseline 2386 words; move dispatch,
  Elios and metadata detail to Spanish README; trim contracts and reconcile PLAN.
- [x] T3: Remove dead env tests, inline comments, unused VERSION and proven
  duplicate wrappers, preserving behavior and necessary directives.
- [x] T4: Run suite, focused checks, documentation/code audit and measurement;
  record proof and hand off an uncommitted candidate for parent readback.

All tasks use delegated-direct routing: broad exploration and multiple nontrivial
files require one bounded writer. No further delegation.

## Acceptance and verification
- Full suite passes; baseline already observed: 187 tests, OK, 66.539 s.
- SKILL.md has fewer than 1193 words.
- Documentation commands, roles, retry policy, plan approval and token claims
  agree with executable code; no contradictory obsolete instructions.
- `git diff --check` passes; runtime checks use disposable fake agents only.
- Reproducible before/after measurement contains no variable path/time/session noise.
- Rollback: revert only this step's documentation, cleanup and measurement files.

## Progress
- Baseline: `python3 -I tests/run.py`, 187 tests, OK, 66.539 s.
- T1: deterministic baseline captured before source edits in
  `tests/fixtures/prompt-before.json`; recreated from `git archive 6343a65`
  with the new measurement script and `cmp`: exact match. Two after runs:
  exact match. No providers invoked; real provider tokens NOT MEASURED.
- T2: SKILL.md 2386 -> 836 words (35.0% remains, below half). README owns
  launch/service/metadata; launched contracts have one finish path. PLAN
  retains nine historical steps with done/deferred status and dependencies.
- T3: dead `env.Rules` duplicated `test_core.Rules` and was not discovered;
  removed 70 lines. Removed unused VERSION and actual Python comments.
  CLI uses the existing dashboard table renderer instead of duplicate logic.
- T4: four new simplification tests pass; descriptions suite 13/13, plans
  9/9, authorship 14/14. Full final suite: see final evidence below.
- Initial intermediate suite: 3 failures (an attribution phrase, old dual-mode
  contract assertions, missing historical plan Steps). Restored attribution
  phrase, updated contract test to enforce launched-only closure, preserved
  parseable historical plan and dependencies. No test failure hidden.
- `git diff --check`: passed. All Python files parse with ast.parse.
- QA-DOCS repeated directly against cli/board/dispatch/elios/permissions:
  corrected stale no-retry descriptions, operational escalation destination,
  full commit and required post headings, reviewer_commit naming, launched
  vs interactive close, model-history comparison, mandate ownership and
  unsupported platform claims. Commands/options agree with parser; no
  contradictory old runtime statements remain in the changed guides.
- TDD: no mandatory TDD, explicit human turn 2; ordinary checks executed.
- Implementation commit: 626758d418472a4f0b90f31eabb2059331fe2be0.
- Parent spot check: measurement matches; focused simplification 4/4 pass.
- Independent verification: full suite 191 tests OK in 65.763 s; baseline
  fixture reproduced exactly; documentation/code comparison found no blockers.
- Native review mode reports on. Assessment refused the unrelated untracked
  inventory; explicit exclusion preserved `.atl/`. Committed-only preflight
  then stopped with `managed_assets_outdated`, before START or any reviewer.
  No native approval is claimed. The returned recovery operation is
  `gentle-ai sync --agent codex`; changing harness configuration is outside
  this item and requires the human. No sync was executed.
- Engram locator: odd/p2-7-simplification/tasks.

## Measurement (characters / ceil(characters/4))
| Role | Launch before -> after | Brief before = after | Contract before -> after | Launch + brief before -> after |
|---|---|---|---|---|
| planner | 1349/338 -> 880/220 | 599/150 | 2608/652 -> 1644/411 | 1948/487 -> 1479/370 |
| coder | 1351/338 -> 882/221 | 730/183 | 2990/748 -> 1858/465 | 2081/521 -> 1612/403 |
| reviewer | 1357/340 -> 888/222 | 730/183 | 3041/761 -> 1922/481 | 2087/522 -> 1618/405 |
| qa | 1345/337 -> 876/219 | 730/183 | 2770/693 -> 1773/444 | 2075/519 -> 1606/402 |

The script imports TOY unchanged from tests/test_orchestrator.py, uses fixed
paths/session/time, actual launch builder and actual cmd_show rendering over
an in-memory board. First turn with no commit: no commit stat in this sample.
Combined estimates round concatenated characters, not individual rounded totals.
The contract is additional tool-read input and is reported separately, not
misrepresented as text embedded in launch. No inference about provider billing
or cache benefit follows from these character counts.

## Next step
Post the verified implementation and native-review limitation to the human.
After harness recovery, continue review/QA of the final commit through Pantheon.
No push, PR or merge is authorized. Rollback only this step's modified/new files.

## Final suite evidence
```
.....................................................................................................................................................
----------------------------------------------------------------------
Ran 191 tests in 65.780s

OK

```
