# Token recordings

Captured on 2026-12-03 with minimal prompts requesting OK without tools.
Claude was run with `-p --output-format json --max-turns 1`. Codex was run
with `exec --json`, then twice with `exec resume --json` on the same
conversation. Only usage/result fields remain; messages and conversation IDs
were removed. The first capture and two resumes exercise two rounds and a
retry; the round and attempt numbers are test metadata, not provider fields.

`codex-crash.jsonl` is a truncated `thread.started` event from the existing
Pantheon log for this item, with its conversation ID replaced. It represents
an attempt ending before any usage event. No missing counts were invented.
`baseline/` is the versioned base set of PLAN-TOKENS step 1: synthetic,
sanitized transcripts and launch logs of Claude (with a subagent file, a
streamed duplicate and a forked copy), Codex (rollout counters, resume, crash
without final JSON and retry) and gentle/pi (text log, transcript only), with
fake conversation ids and no paths or messages. `baseline.json` is the
normalized snapshot of every attempt and `COVERAGE.md` its coverage report;
`tests/test_usage.py` asserts both, and the hand-derived common-field numbers
follow the rules of `research/extract.py`. Regenerate them after an intended
change with `PANTHEON_REGEN=1 python3 -I tests/run.py test_usage.py` and review
the diff. Transcript locations are set in the tests through
`[usage.transcripts]` in the config (`{session}` is the harness conversation id).

The existing historical Pantheon logs used text output and contained no
completed JSON usage events, so the success recordings were captured afresh.
