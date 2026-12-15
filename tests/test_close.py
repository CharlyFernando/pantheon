import json

from env import Env
from pantheon import plans


class CloseTests(Env):
    def test_reopen_restores_turn_and_revokes_approval(self):
        from pantheon import store
        self.opened(self.alpha, "A")
        self.ok(self.alpha, "approve", "A", "--cast", "coder=claude:m-coder", "--cast", "reviewer=gentle:m-review", "--cast", "qa=opencode:m-qa")
        self.ok(self.alpha, "close", "A", "--reason", "done")
        before, history = store.read("alpha", "A")
        stale = self.cli(self.alpha, "reopen", "A", "--role", "human", "--expect-turn", "999", "-m", "retry")
        self.assertNotEqual(stale.returncode, 0)
        self.ok(self.alpha, "reopen", "A", "--role", "human", "--next", "reviewer", "--expect-turn", before["turn"], "-m", "retry")
        after, new_history = store.read("alpha", "A")
        self.assertNotIn("closed", after)
        self.assertEqual(after["next"], "reviewer")
        self.assertEqual(int(after["turn"]), int(before["turn"]) + 1)
        self.assertEqual(int(after["round"]), int(before["round"]) + 1)
        self.assertFalse(after["approved"])
        self.assertFalse(after["approval"])
        self.assertIn(history.strip(), new_history)
        self.assertIn("retry", new_history)
        self.assertNotEqual(self.cli(self.alpha, "reopen", "A", "--role", "coder", "-m", "x").returncode, 0)

    def test_closed_steps_show_their_reason(self):
        from pantheon import store
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        self.opened(self.alpha, "S")
        with store.locked("alpha"):
            header, history = store.read("alpha", "P")
            header["steps"] = "1"
            store.write("alpha", "P", header, history)
            header, history = store.read("alpha", "S")
            header.update(plan="P", step="1")
            store.write("alpha", "S", header, history)
        plan = {"item": "P", "steps": "1"}
        for reason in ("done", "superseded", "abandoned"):
            child = {"plan": "P", "step": "1", "closed": reason}
            self.assertEqual(plans.step_states(plan, [("S", child)])[0][3], reason)
            self.ok(self.alpha, "close", "S", "--reason", reason)
            step = json.loads(self.ok(self.alpha, "ready", "P", "--json"))["plans"][0]["steps"][0]
            self.assertEqual(step["state"], reason)

    def test_reopen_defaults_and_missing_worktree(self):
        self.opened(self.alpha, "A", "--worktree", "/missing/pantheon-worktree", "--branch", "work")
        self.ok(self.alpha, "close", "A", "--reason", "abandoned")
        result = self.ok(self.alpha, "reopen", "A", "--role", "human", "-m", "retry")
        self.assertIn("worktree", result)
        self.assertIn("git worktree add", result)
        header = json.loads(self.ok(self.alpha, "show", "A", "--json"))["header"]
        self.assertEqual(header["next"], "coder")

    def test_agent_session_cannot_reopen(self):
        self.opened(self.alpha, "A")
        session = self.join(self.alpha, "coder")
        self.ok(self.alpha, "close", "A", "--reason", "done")
        result = self.cli(self.alpha, "reopen", "A", "--session", session, "-m", "retry")
        self.assertNotEqual(result.returncode, 0)

    def test_reasons_control_dependencies(self):
        passed = {"next": "human", "verdict": "PASSED", "kind": "change"}
        self.assertTrue(plans.finished({"closed": "done"}))
        for reason in ("superseded", "abandoned"):
            self.assertFalse(plans.finished({**passed, "closed": reason}))

    def test_close_visibility_and_guards(self):
        self.opened(self.alpha, "A")
        self.ok(self.alpha, "close", "A", "--reason", "done", "-m", "resolved")
        data = json.loads(self.ok(self.alpha, "list", "--closed", "--json"))
        self.assertEqual(data["items"][0]["closed"], "done")
        self.assertEqual(data["items"][0]["state"], "closed")
        self.assertNotIn("alpha/A", self.ok(self.alpha, "list"))
        for args in (("note", "A", "--role", "human", "-m", "x"),
                     ("post", "A", "--role", "human", "-m", "x"),
                     ("approve", "A"), ("dispatch", "A"),
                     ("wait", "A", "--role", "human", "--after-turn", "0")):
            result = self.cli(self.alpha, *args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn("done", result.stderr)
        self.ok(self.alpha, "close", "A", "--reason", "abandoned")
        self.assertIn("abandoned", self.ok(self.alpha, "show", "A"))

    def test_partial_failure_with_live_holder(self):
        self.opened(self.alpha, "A")
        self.opened(self.alpha, "B")
        self.join(self.alpha, "coder", "A")
        result = self.cli(self.alpha, "close", "A", "B", "--reason", "done")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("holder", result.stderr)
        self.assertIn("closed: done", self.ok(self.alpha, "show", "B"))

    def test_inbox_and_elios_ignore_closed(self):
        from pantheon import elios, store
        self.opened(self.alpha, "A")
        self.ok(self.alpha, "close", "A", "--reason", "superseded")
        result = self.cli(self.alpha, "inbox", "--role", "coder", "--timeout", "0.01", "--interval", "0.01")
        self.assertEqual(result.returncode, 2)
        header, _ = store.read("alpha", "A")
        self.assertFalse(elios.launchable("alpha", "alpha/A", header, {}, []))
        watcher = elios.Elios()
        watcher.state["waiting"]["alpha/A"] = "old"
        watcher.state["waiting_order"]["alpha/A"] = 1
        watcher.clean_waiting()
        self.assertNotIn("alpha/A", watcher.state["waiting"])

    def test_dependencies_for_each_reason(self):
        plan = {"item": "P", "steps": "1 2<1"}
        for reason, expected in (("done", "ready"), ("superseded", "blocked"), ("abandoned", "blocked")):
            child = {"plan": "P", "step": "1", "closed": reason, "next": "human", "verdict": "PASSED"}
            self.assertEqual(plans.step_states(plan, [("S", child)])[1][3], expected)

    def test_closed_plan_has_no_ready_steps(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        self.ok(self.alpha, "close", "P", "--reason", "abandoned")
        data = json.loads(self.ok(self.alpha, "ready", "P", "--json"))
        self.assertEqual(data["plans"], [])

    def test_pending_commit_blocks_close(self):
        from pantheon import store
        self.opened(self.alpha, "A")
        with store.locked("alpha"):
            header, history = store.read("alpha", "A")
            header["pending_commit"] = '["file"]'
            store.write("alpha", "A", header, history)
        result = self.cli(self.alpha, "close", "A", "--reason", "done")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pending_commit", result.stderr)
        self.assertNotIn("closed:", self.ok(self.alpha, "show", "A"))
