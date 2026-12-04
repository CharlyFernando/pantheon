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
The existing historical Pantheon logs used text output and contained no
completed JSON usage events, so the success recordings were captured afresh.
