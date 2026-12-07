"""Normalized, attributable usage: baseline fixtures of Claude, Codex and gentle/pi, and its failure modes.

`PANTHEON_REGEN=1 python3 -I tests/run.py test_usage.py` rewrites the versioned
snapshot (`fixtures/usage/baseline/baseline.json`) and its coverage report.
"""

import json
import os
import re
import shutil
from pathlib import Path

from env import Env
from pantheon import sessions, store, usage

BASE = Path(__file__).parent / "fixtures" / "usage" / "baseline"
WINDOWS = {
    "claude": [("10:00:00", "10:05:00"), ("11:00:00", "11:05:00"), ("12:00:00", "12:05:00")],
    "codex": [("10:00:00", "10:05:00"), ("11:00:00", "11:05:00"), ("12:00:00", "12:05:00"), ("12:10:00", "12:15:00")],
    "pi": [("10:00:00", "10:05:00"), ("11:00:00", "11:05:00")],
}
HARNESS = {"claude": "00000000-0000-4000-8000-0000000000a1", "codex": "00000000-0000-4000-8000-0000000000c1", "pi": "00000000-0000-4000-8000-0000000000b1"}
AGENT = {"claude": ("claude", "claude-sonnet-5-5", "coder"), "codex": ("codex", "gpt-6.1-sol", "coder"), "pi": ("gentle", "deepseek/deepseek-v4-pro", "reviewer")}
LOG = {"claude": "claude/claude.log", "codex": "codex/codex.log", "pi": "pi/pi.log"}
TURNS = {"claude": ["0", "2", "4"], "codex": ["0", "2", "4", "4"], "pi": ["1", "3"]}

# Common fields of the baseline, derived by hand from the fixtures with the rules of research/extract.py:
# input is uncached, output includes thinking, and requests are deduplicated messages or counter increments.
EXPECTED = {
    "claude": [
        dict(input=6, output=90, cache_read=4500, cache_write=2100, thinking=15, requests=3, first=3003, max=3003),
        dict(input=1, output=25, cache_read=3500, cache_write=300, thinking=None, requests=1, first=3801, max=3801),
        dict(input=1, output=10, cache_read=3800, cache_write=0, thinking=None, requests=1, first=3801, max=3801),
    ],
    "codex": [
        dict(input=1500, output=120, cache_read=1000, cache_write=None, thinking=60, requests=2, first=1000, max=1500),
        dict(input=500, output=140, cache_read=3000, cache_write=None, thinking=40, requests=2, first=2000, max=2000),
        dict(input=200, output=40, cache_read=800, cache_write=None, thinking=0, requests=1, first=1000, max=1000),
        dict(input=300, output=100, cache_read=1700, cache_write=None, thinking=50, requests=1, first=2000, max=2000),
    ],
    "pi": [
        dict(input=150, output=70, cache_read=2100, cache_write=0, thinking=None, requests=2, first=1000, max=1250),
        dict(input=20, output=10, cache_read=1500, cache_write=0, thinking=None, requests=1, first=1520, max=1520),
    ],
}


def flat(entry):
    context = entry["context"] or {}
    return dict(entry["tokens"], thinking=entry["thinking"], requests=entry["requests"], first=context.get("first"), max=context.get("max"))


class Usage(Env):
    def setUp(self):
        super().setUp()
        self.ok(self.alpha, "init", "X")
        self.codex_pattern = f"{BASE}/codex/sessions/**/*{{session}}.jsonl"
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(
                "[usage.transcripts]\n"
                f'claude = ["{BASE}/claude/projects/*/{{session}}.jsonl"]\n'
                f'codex = ["{BASE}/codex/sessions/**/*{{session}}.jsonl"]\n'
                f'pi = ["{BASE}/pi/sessions/*/*{{session}}.jsonl"]\n'
            )

    def replay(self, kind, transcripts=True, harness=None, model=None, log=None, windows=None):
        """Capture every attempt of a fixture session in order, like a resumed launched session would."""
        agent, cast_model, role = AGENT[kind]
        source = Path(log) if log else BASE / LOG[kind]
        data = source.read_bytes()
        starts = [m.start() for m in re.finditer(rb"\n===== ", data)]
        harness = HARNESS[kind] if harness is None else harness
        record = sessions.create(agent, role, repo="alpha", item="X", model=cast_model if model is None else model, mode="headless", harness_session=harness)
        if not transcripts:
            record = sessions.touch(record, harness_session="")
        history, entries = [], []
        for number, (begin, end) in enumerate(windows or WINDOWS[kind]):
            part = Path(self.tmp.name) / f"{kind}-{number}.log"
            part.write_bytes(data[: starts[number + 1] if number + 1 < len(starts) else len(data)])
            launched = f"2026-12-01T{begin}Z"
            history.append({"number": number + 1, "turn": TURNS[kind][number], "launched": launched, "ended": f"2026-12-01T{end}Z"})
            record = usage.capture({
                **record, "log": str(part), "log_offset": starts[number], "attempt": number + 1,
                "launched_turn": TURNS[kind][number], "launched": launched, "history": list(history),
            })
            entries.append(record["usage"][-1])
        return record, entries

    def test_baseline_reproduces_extract_numbers_for_each_harness(self):
        for kind, expected in EXPECTED.items():
            with self.subTest(kind=kind):
                _, entries = self.replay(kind)
                self.assertEqual([flat(entry) for entry in entries], expected)
                self.assertEqual({entry["source"] for entry in entries}, {"transcript"})
                self.assertEqual({entry["coverage"] for entry in entries}, {"complete"})
                for entry in entries:
                    self.assertEqual((entry["item"], entry["role"], entry["agent"], entry["session"]), ("X", AGENT[kind][2], AGENT[kind][0], entry["session"]))
                    self.assertTrue(entry["interval"]["start"] and entry["interval"]["end"])

    def test_codex_uncached_input_and_thinking_stay_a_breakdown(self):
        _, entries = self.replay("codex")
        first = entries[0]
        self.assertEqual((first["tokens"]["input"], first["tokens"]["cache_read"], first["tokens"]["output"], first["thinking"]), (1500, 1000, 120, 60))
        totals = usage.summarize(entries)["totals"]
        self.assertEqual((totals["input"], totals["cache_read"], totals["output"], totals["thinking"]), (2500, 6500, 400, 150))
        self.assertEqual(first["rate_limits"]["primary"]["used_percent"], 4.0)

    def test_codex_json_only_differences_cumulative_counters_and_flags_the_unmeasured_crash(self):
        _, entries = self.replay("codex", transcripts=False)
        self.assertEqual({entry["source"] for entry in entries[:2] + entries[3:]}, {"json"})
        self.assertEqual([entry["tokens"]["input"] for entry in entries], [1500, 500, None, 500])
        self.assertEqual([entry["tokens"]["output"] for entry in entries], [120, 140, None, 140])
        self.assertEqual(entries[2]["coverage"], "none")
        self.assertIsNone(entries[2]["tokens"]["cache_read"])
        self.assertEqual(entries[3]["coverage"], "incomplete")
        self.assertTrue(any("sin medición" in gap for gap in entries[3]["gaps"]))
        self.assertEqual(sum(entry["tokens"]["input"] or 0 for entry in entries), 2500)

    def test_claude_json_only_matches_transcript_common_fields_and_never_adds_subagents_or_cost_twice(self):
        _, with_transcript = self.replay("claude")
        _, json_only = self.replay("claude", transcripts=False)
        for field in ("input", "output", "cache_read", "cache_write"):
            self.assertEqual([e["tokens"][field] for e in json_only[:2]], [e["tokens"][field] for e in with_transcript[:2]])
        self.assertEqual(json_only[2]["source"], "none")
        self.assertIsNone(json_only[2]["tokens"]["input"])
        self.assertAlmostEqual(with_transcript[0]["cost_reported"], 0.05)
        self.assertAlmostEqual(with_transcript[1]["cost_reported"], 0.03)
        self.assertIsNone(with_transcript[2]["cost_reported"])
        self.assertEqual(with_transcript[0]["cache_write_ttl"], {"5m": 100, "1h": 2000})
        self.assertEqual(sorted(with_transcript[0]["by_model"]), ["claude-haiku-5-5", "claude-sonnet-5-5"])
        self.assertEqual(with_transcript[0]["by_model"]["claude-haiku-5-5"]["output"], 20)

    def test_claude_crash_after_consuming_keeps_the_spend_and_dedupes_forked_messages(self):
        _, entries = self.replay("claude")
        self.assertEqual(entries[2]["tokens"], {"input": 1, "output": 10, "cache_read": 3800, "cache_write": 0})
        self.assertEqual(entries[1]["requests"], 1)

    def test_gentle_has_data_from_its_transcript_and_its_own_cost(self):
        _, entries = self.replay("pi")
        self.assertTrue(all(entry["source"] == "transcript" for entry in entries))
        self.assertAlmostEqual(entries[0]["cost_reported"], 0.003)
        self.assertEqual(entries[0]["models"], ["deepseek/deepseek-v4-pro"])

    def test_capturing_an_attempt_twice_changes_nothing(self):
        record, entries = self.replay("codex")
        again = usage.capture({**record, "attempt": 4, "launched_turn": "4"})
        self.assertEqual(again["usage"], record["usage"])
        again = usage.capture({**record, "attempt": 9, "launched": "2026-12-01T12:10:00Z", "launched_turn": "4"})
        self.assertEqual(len(again["usage"]), 4)
        header, history = store.read("alpha", "X")
        self.assertEqual(history.count("## usage ·"), 4)
        self.assertEqual(usage.summarize(again["usage"])["totals"]["input"], 2500)

    def test_json_and_transcript_of_the_same_consumption_are_not_summed(self):
        _, entries = self.replay("codex")
        total = usage.summarize(entries)["totals"]
        self.assertEqual(total["input"] + total["cache_read"], 9000)
        self.assertEqual(entries[0]["alternate"]["tokens"]["input"], 1500)
        self.assertIn("no se suma", entries[0]["alternate"]["note"])

    def point_codex(self, pattern):
        Path(self.config).write_text(Path(self.config).read_text().replace(self.codex_pattern, pattern))
        self.codex_pattern = pattern

    def test_missing_corrupt_and_truncated_transcripts_are_gaps_not_zeros(self):
        fixture = BASE / "codex" / "sessions" / f"rollout-2026-12-01T10-00-00-{HARNESS['codex']}.jsonl"
        for name, damage, gap in (
            ("corrupto", lambda lines: lines[:3] + ["{not json"] + lines[3:], "transcripción corrupto"),
            ("truncado", lambda lines: lines[:5] + [lines[5][:30]], "transcripción truncado"),
        ):
            with self.subTest(name):
                directory = Path(self.tmp.name) / name
                directory.mkdir()
                (directory / f"rollout-{HARNESS['codex']}.jsonl").write_text("\n".join(damage(fixture.read_text().splitlines())), encoding="utf-8")
                self.point_codex(f"{directory}/*{{session}}.jsonl")
                _, entries = self.replay("codex", windows=WINDOWS["codex"][:1])
                self.assertEqual(entries[0]["coverage"], "incomplete")
                self.assertIn(gap, entries[0]["gaps"])
                self.assertEqual(entries[0]["tokens"]["output"], 120)
        self.point_codex(f"{self.tmp.name}/nowhere/*{{session}}.jsonl")
        empty = Path(self.tmp.name) / "empty.log"
        empty.write_text("\n===== 2026-12-01T10:00:00Z coder@codex [s-x] on alpha/X\n$ codex exec\n")
        _, entries = self.replay("codex", log=empty, windows=WINDOWS["codex"][:1])
        self.assertEqual((entries[0]["source"], entries[0]["coverage"]), ("none", "none"))
        self.assertTrue(all(value is None for value in entries[0]["tokens"].values()))
        self.assertIsNone(entries[0]["requests"])

    def test_a_restarted_counter_is_not_turned_into_zero(self):
        log = Path(self.tmp.name) / "reset.log"
        log.write_text(
            "\n===== 2026-12-01T10:00:00Z c@codex [s-x] on alpha/X\n$ codex exec\n"
            '{"type":"turn.completed","usage":{"input_tokens":1000,"cached_input_tokens":200,"output_tokens":100}}\n'
            "\n===== 2026-12-01T11:00:00Z c@codex [s-x] on alpha/X\n$ codex exec\n"
            '{"type":"turn.completed","usage":{"input_tokens":300,"cached_input_tokens":50,"output_tokens":400}}\n'
        )
        _, entries = self.replay("codex", transcripts=False, log=log, windows=WINDOWS["codex"][:2])
        second = entries[1]
        self.assertIsNone(second["tokens"]["input"])
        self.assertEqual(second["tokens"]["output"], 300)
        self.assertIn("contador input reiniciado", second["gaps"])
        self.assertEqual(second["coverage"], "incomplete")

    def test_unknown_or_different_models_and_shared_sessions_are_incomplete(self):
        _, entries = self.replay("codex", transcripts=False, model="")
        self.assertIn("modelo desconocido", entries[0]["gaps"])
        self.assertEqual(entries[0]["coverage"], "incomplete")
        _, entries = self.replay("claude", model="claude-opus-5-5")
        self.assertTrue(any(gap.startswith("modelo del cast claude-opus-5-5") for gap in entries[0]["gaps"]))
        other = sessions.create("claude", "qa", repo="alpha", item="X", model="claude-sonnet-5-5", mode="interactive", harness_session=HARNESS["claude"])
        _, entries = self.replay("claude")
        self.assertTrue(any(other["id"] in gap for gap in entries[0]["gaps"]))
        self.assertEqual(entries[0]["coverage"], "incomplete")
        self.assertEqual(entries[0]["model"], "claude-sonnet-5-5")

    def test_interactive_usage_is_cut_between_posts_and_item_switches_stay_separate(self):
        self.ok(self.alpha, "init", "Y")
        record = sessions.create("claude", "coder", repo="alpha", item="X", model="claude-sonnet-5-5", mode="interactive", harness_session=HARNESS["claude"])
        record["usage_mark"] = {"at": "2026-12-01T10:00:00Z", "repo": "alpha", "item": "X", "turn": "0"}
        record = usage.checkpoint(record, "alpha", "X", now="2026-12-01T10:05:00Z")
        self.assertEqual(flat(record["usage"][0])["input"], 6)
        self.assertEqual((record["usage"][0]["item"], record["usage"][0]["coverage"]), ("X", "complete"))
        self.assertEqual(usage.parse_time(record["usage_mark"]["at"]), usage.parse_time("2026-12-01T10:05:01Z"))
        record = usage.checkpoint(record, "alpha", "Y", now="2026-12-01T11:05:00Z")
        separate = record["usage"][1]
        self.assertEqual((separate["item"], separate["coverage"]), ("", "incomplete"))
        self.assertEqual(separate["unattributed_from"], {"repo": "alpha", "item": "X"})
        self.assertTrue(any("sin atribución inequívoca" in gap for gap in separate["gaps"]))
        _, history = store.read("alpha", "X")
        self.assertEqual(history.count("## usage ·"), 1)
        self.assertEqual(store.read("alpha", "Y")[1].count("## usage ·"), 0)

    def test_interactive_session_stores_its_harness_session_and_post_closes_an_interval(self):
        out = self.ok(self.alpha, "join", "X", "--role", "coder", "--agent", "claude", "--model", "claude-sonnet-5-5", "--harness-session", HARNESS["claude"])
        session = out.split()[1]
        self.assertEqual(sessions.load(session)["harness_session"], HARNESS["claude"])
        self.ok(self.alpha, "note", "X", "--role", "human", "-m", "tarea")
        sha = store.git(self.alpha, "rev-parse", "HEAD")
        text = "## Qué hice\nx\n## Por qué\ny\n## Cómo lo probé\nz\n"
        self.ok(self.alpha, "post", "X", "--session", session, "--commit", sha, "--next", "human", "-m", text)
        record = sessions.load(session)
        self.assertEqual(len(record["usage"]), 1)
        self.assertEqual(record["usage"][0]["harness_session"], HARNESS["claude"])
        self.assertEqual(record["usage"][0]["item"], "X")
        self.assertIn("usage_mark", record)
        headless = sessions.create("claude", "coder", repo="alpha", item="X", model="m", mode="headless")
        self.assertNotIn("usage", sessions.touch(headless))

    def claude_session(self, lines):
        directory = Path(self.tmp.name) / "probe"
        directory.mkdir(exist_ok=True)
        (directory / "probe-session.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
        Path(self.config).write_text(Path(self.config).read_text().replace(f"{BASE}/claude/projects/*/{{session}}.jsonl", f"{directory}/{{session}}.jsonl"))
        log = Path(self.tmp.name) / "probe.log"
        log.write_text("".join(f"\n===== 2026-12-01T10:00:0{n}Z c@claude [s-x] on alpha/X\n$ claude -p\n" for n in range(2)))
        return log

    def message(self, stamp, name, **usage_fields):
        return {"type": "assistant", "timestamp": stamp, "message": {"id": name, "model": "claude-sonnet-5-5", "usage": usage_fields}}

    def test_spend_in_the_closing_second_survives(self):
        log = self.claude_session([self.message("2026-12-01T10:00:02.100Z", "m", input_tokens=1, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)])
        _, entries = self.replay("claude", harness="probe-session", log=log, windows=[("10:00:00", "10:00:02")])
        self.assertEqual((entries[0]["source"], entries[0]["tokens"]["output"]), ("transcript", 20))
        later = self.message("2026-12-01T10:00:03.000Z", "n", input_tokens=1, output_tokens=7, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        log = self.claude_session([self.message("2026-12-01T10:00:02.100Z", "m", input_tokens=1, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0), later])
        _, entries = self.replay("claude", harness="probe-session", log=log, windows=[("10:00:00", "10:00:02")])
        self.assertEqual(entries[0]["tokens"]["output"], 20)

    def test_resumed_attempts_closed_and_relaunched_in_one_second_do_not_share_spend(self):
        log = self.claude_session([
            self.message("2026-12-01T10:00:02.100Z", "a", input_tokens=1, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            self.message("2026-12-01T10:00:02.900Z", "b", input_tokens=1, output_tokens=7, cache_read_input_tokens=0, cache_creation_input_tokens=0),
        ])
        windows = [("10:00:00.000", "10:00:02.800"), ("10:00:02.850", "10:00:03.500")]
        _, entries = self.replay("claude", harness="probe-session", log=log, windows=windows)
        self.assertEqual([entry["tokens"]["output"] for entry in entries], [20, 7])
        self.assertEqual(usage.summarize(entries)["totals"]["output"], 27)

    def test_launch_start_and_capture_end_are_precise(self):
        record = {"launched": "2026-12-01T10:00:02Z", "history": [{"launched": "2026-12-01T10:00:02Z", "launched_at": "2026-12-01T10:00:02.850000+00:00", "ended": ""}]}
        start, end = usage.launch_interval(record)
        self.assertEqual(start, "2026-12-01T10:00:02.850000+00:00")
        self.assertIn(".", end)

    def test_a_counter_missing_in_one_event_is_not_a_complete_sum(self):
        log = self.claude_session([
            self.message("2026-12-01T10:00:01Z", "a", input_tokens=10, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            self.message("2026-12-01T10:00:02Z", "b", input_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0),
        ])
        _, entries = self.replay("claude", harness="probe-session", log=log, windows=[("10:00:00", "10:00:03")])
        entry = entries[0]
        self.assertIsNone(entry["tokens"]["output"])
        self.assertEqual(entry["tokens"]["input"], 20)
        self.assertEqual(entry["coverage"], "incomplete")
        self.assertTrue(any(gap.startswith("output ausente en 1 evento") for gap in entry["gaps"]))

    def test_summarize_keeps_unmeasured_attempts_visible(self):
        _, entries = self.replay("codex", transcripts=False)
        summary = usage.summarize(entries)
        self.assertEqual(summary["coverage"], {"complete": 2, "none": 1, "incomplete": 1})
        self.assertEqual(summary["unmeasured"]["input"], 1)

    def test_versioned_baseline_snapshot_and_coverage_report(self):
        snapshot = {}
        for kind in EXPECTED:
            _, entries = self.replay(kind)
            snapshot[kind] = [{**entry, "session": f"{kind}-session"} for entry in entries]
            snapshot[kind + "_summary"] = usage.summarize(entries)
        report = ["# Cobertura del conjunto base de uso\n", "Generado por `test_versioned_baseline_snapshot_and_coverage_report`; fixtures sintéticas sanitizadas.\n",
                  "| harness | intentos | fuente | completos | incompletos | sin datos | input | output | cache_read | cache_write | thinking | peticiones |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for kind in EXPECTED:
            summary = snapshot[kind + "_summary"]
            totals = summary["totals"]
            report.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                kind, summary["attempts"], ",".join(summary["source"]), summary["coverage"].get("complete", 0), summary["coverage"].get("incomplete", 0),
                summary["coverage"].get("none", 0), *(totals[f] if totals[f] is not None else "sin datos" for f in ("input", "output", "cache_read", "cache_write", "thinking", "requests"))))
        _, json_only = self.replay("codex", transcripts=False)
        gaps = usage.summarize(json_only)
        report += ["", "Codex solo con JSON (sin transcripción): " + ", ".join(f"{k}={v}" for k, v in gaps["coverage"].items()),
                   "Huecos: " + "; ".join(gaps["gaps"]), ""]
        text = json.dumps(snapshot, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        if os.environ.get("PANTHEON_REGEN") or not (BASE / "baseline.json").exists():
            (BASE / "baseline.json").write_text(text, encoding="utf-8")
            (BASE / "COVERAGE.md").write_text("\n".join(report), encoding="utf-8")
        self.assertEqual(json.loads((BASE / "baseline.json").read_text()), json.loads(text))
        self.assertEqual((BASE / "COVERAGE.md").read_text(), "\n".join(report))
