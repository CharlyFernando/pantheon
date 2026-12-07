"""Tests for PLAN-UI step 1: the JSON contract and the --expect-turn guard.

Run: python3 -I tests/run.py test_json_contract.py
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from env import Env, description

from pantheon import board, sessions, store

PLAN = """## Goal
Ship it.

## Steps

1. **Core.** The board. Depende de: nada.
2. **Sessions.** Who acts. Depende de: 1.
3. **Docs.** Words.
4. **Launch.** Run the agents. Depende de: 2 y 3.
"""


def json_out(result):
    """The parsed JSON of a successful `--json` run, or fail."""
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


class JsonContract(Env):
    def test_list_json_returns_schema_and_fields(self):
        self.ok(self.alpha, "init", "A-1")
        self.ok(self.alpha, "note", "A-1", "--role", "human", "-m", "Tarea de A-1.")
        payload = json_out(self.cli(self.alpha, "list", "--json"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["hidden"], 0)
        items = payload["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["item"], "alpha/A-1")
        self.assertEqual(item["repo"], "alpha")
        self.assertEqual(item["name"], "A-1")
        self.assertEqual(item["next"], "coder")
        self.assertEqual(item["turn"], "0")
        self.assertEqual(item["state"], "active")
        for field in ("title", "turn", "next", "holder", "verdict", "mr", "plan", "updated", "state"):
            self.assertIn(field, item)

    def test_list_json_all_includes_finished_items(self):
        header = board.new_item("Done", "alpha", "Finished", 3, branch="b", worktree="/w")
        header.update(next="human", verdict="PASSED", turn="4", reason="")
        store.write("alpha", "Done", header, "")
        plain = json_out(self.cli(self.alpha, "list", "--json"))
        self.assertNotIn("alpha/Done", [i["item"] for i in plain["items"]])
        self.assertEqual(plain["hidden"], 1)
        everything = json_out(self.cli(self.alpha, "list", "--json", "--all"))
        done = next(i for i in everything["items"] if i["item"] == "alpha/Done")
        self.assertEqual(done["state"], "finished")
        self.assertEqual(done["verdict"], "PASSED")

    def test_show_json_returns_header_and_history(self):
        self.ok(self.alpha, "init", "A-1")
        self.ok(self.alpha, "note", "A-1", "--role", "human", "-m", "Tarea de A-1.")
        payload = json_out(self.cli(self.alpha, "show", "A-1", "--json"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["item"], "alpha/A-1")
        self.assertEqual(payload["header"]["item"], "A-1")
        self.assertIn("Tarea de A-1.", payload["history"])

    def test_sessions_json_is_a_pure_read(self):
        self.ok(self.alpha, "init", "A-1")
        record = sessions.create("claude", "coder", repo="alpha", item="A-1", model="m", mode="headless", pid=99999999)
        payload = json_out(self.cli(self.alpha, "sessions", "--json"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(record["id"], payload["sessions"][0]["session"])
        self.assertEqual(payload["sessions"][0]["state"], "stale")
        self.assertEqual(sessions.load(record["id"])["state"], "active", "the read must not settle (close) the session")

    def test_alerts_json(self):
        self.ok(self.alpha, "init", "A-1")
        header, history = store.read("alpha", "A-1")
        header, history = board.apply_note(header, history, "elios", "falló algo; decidí reintentar", key="alert")
        store.write("alpha", "A-1", header, history)
        payload = json_out(self.cli(self.alpha, "alerts", "--json"))
        self.assertEqual(payload["schema"], 1)
        alert = payload["alerts"][0]
        self.assertEqual(alert["item"], "alpha/A-1")
        self.assertEqual(alert["author"], "elios")
        self.assertIn("falló algo", alert["text"])
        self.assertIn("stamp", alert)

    def test_ready_json_returns_plan_steps(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        path = os.path.join(self.tmp.name, "plan.md")
        with open(path, "w", encoding="utf-8") as target:
            target.write(PLAN)
        planner = self.join(self.alpha, "planner", "P")
        self.ok(self.alpha, "plan", "P", "--session", planner, "--file", path)
        payload = json_out(self.cli(self.alpha, "ready", "--json"))
        self.assertEqual(payload["schema"], 1)
        plan = payload["plans"][0]
        self.assertEqual(plan["plan"], "alpha/P")
        self.assertEqual(plan["version"], "1")
        self.assertEqual(plan["state"], "not approved")
        steps = {s["step"]: s for s in plan["steps"]}
        self.assertEqual(steps[1]["needs"], [])
        self.assertEqual(steps[1]["state"], "ready")
        self.assertEqual(steps[2]["needs"], [1])
        self.assertEqual(steps[2]["state"], "blocked")
        self.assertEqual(steps[4]["needs"], [2, 3])


class ExpectTurn(Env):
    def setUp(self):
        super().setUp()
        self.ok(self.alpha, "init", "A-1")

    def session_count(self):
        return len(sessions.every())

    def test_post_rejects_a_stale_turn_without_effects(self):
        before = store.read("alpha", "A-1")
        result = self.cli(self.alpha, "post", "A-1", "--role", "human", "--expect-turn", "999", "-m", "hola")
        self.assertEqual(result.returncode, 1)
        self.assertIn("moved to turn", result.stderr)
        after = store.read("alpha", "A-1")
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[1], after[1])

    def test_note_rejects_a_stale_turn_and_accepts_the_current_one(self):
        stale = self.cli(self.alpha, "note", "A-1", "--role", "human", "--expect-turn", "999", "-m", "nota")
        self.assertEqual(stale.returncode, 1)
        self.assertNotIn("## note · human", store.read("alpha", "A-1")[1])
        self.ok(self.alpha, "note", "A-1", "--role", "human", "--expect-turn", "0", "-m", "nota buena")
        self.assertIn("nota buena", store.read("alpha", "A-1")[1])

    def test_approve_rejects_a_stale_turn_without_effects(self):
        result = self.cli(self.alpha, "approve", "A-1", "--expect-turn", "999", "--cast", "coder=claude:m-coder", "--cast", "reviewer=gentle:m-review", "--cast", "qa=opencode:m-qa")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(store.read("alpha", "A-1")[0].get("approved", ""), "")

    def test_revoke_rejects_a_stale_turn_without_effects(self):
        self.ok(self.alpha, "note", "A-1", "--role", "human", "-m", "Tarea de A-1.")
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=claude:m-coder", "--cast", "reviewer=gentle:m-review", "--cast", "qa=opencode:m-qa")
        self.assertTrue(store.read("alpha", "A-1")[0]["approved"])
        result = self.cli(self.alpha, "revoke", "A-1", "--expect-turn", "999")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(store.read("alpha", "A-1")[0]["approved"])

    def test_dispatch_rejects_a_stale_turn_without_launching(self):
        before = self.session_count()
        result = self.cli(self.alpha, "dispatch", "A-1", "--expect-turn", "999")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.session_count(), before)
        self.assertEqual(store.read("alpha", "A-1")[0].get("holder", ""), "")

    def test_hold_rechecks_the_turn_under_the_lock(self):
        header, _ = store.read("alpha", "A-1")
        header.update(next="coder", turn="3")
        store.write("alpha", "A-1", header, "")
        record = sessions.create("claude", "coder", repo="alpha", item="A-1", model="m")
        with self.assertRaises(PermissionError):
            sessions.hold("alpha", "A-1", "coder", record, expect_turn=0)
        self.assertEqual(store.read("alpha", "A-1")[0].get("holder", ""), "")
        sessions.hold("alpha", "A-1", "coder", record, expect_turn=3)
        self.assertEqual(store.read("alpha", "A-1")[0]["holder"], record["id"])
