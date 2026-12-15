"""Tests for step 5: cast, approval, worktrees and launching agents headless.

Run: python3 -I ~/.agents/skills/pantheon/tests/run.py
"""

import json
import os
import re
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from env import Env

from pantheon import agents, cli, dispatch, elios, sessions, store

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_agent.py")


class CastRules(unittest.TestCase):
    def test_cast_round_trips_and_validates(self):
        cast = agents.parse_cast(["coder=claude:claude-opus-5-5", "reviewer=gentle"])
        self.assertEqual(cast, {"coder": ("claude", "claude-opus-5-5"), "reviewer": ("gentle", "")})
        self.assertEqual(agents.parse_cast(agents.format_cast(cast)), cast)
        with self.assertRaises(ValueError):
            agents.parse_cast(["coder"])

    def test_argv_fills_placeholders_and_drops_an_empty_model_flag(self):
        template = ["x", "--session-id", "{session}", "--model", "{model}", "{prompt}"]
        self.assertEqual(agents.argv(template, "do it", "u1", "m1"), ["x", "--session-id", "u1", "--model", "m1", "do it"])
        self.assertEqual(agents.argv(template, "do {it}", "u1", ""), ["x", "--session-id", "u1", "do {it}"])


class DispatchEnv(Env):
    def setUp(self):
        super().setUp()
        self.record = os.path.join(self.tmp.name, "record.txt")
        self.env["FAKE_RECORD"] = self.record
        fake = f'["{sys.executable}", "-I", "{FAKE}"'
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(
                f"""
[worktrees]
path = "{self.tmp.name}/wt/{{repo}}/{{item}}"

[agents.fake]
launch = {fake}, "launch", "{{session}}", "--settings", "{{settings}}", "--model", "{{model}}", "{{prompt}}"]
resume = {fake}, "resume", "{{session}}", "--settings", "{{settings}}", "--model", "{{model}}", "{{prompt}}"]

[agents.fake2]
launch = {fake}, "launch", "{{session}}", "--settings", "{{settings}}", "--model", "{{model}}", "{{prompt}}"]
resume = {fake}, "resume", "{{session}}", "--settings", "{{settings}}", "--model", "{{model}}", "{{prompt}}"]

[agents.fcodex]
launch = {fake}, "launch", "{{session}}", "--sandbox", "{{sandbox}}", "--add-dir", "{{board}}", "--model", "{{model}}", "{{prompt}}"]
codex_home = "{self.tmp.name}/codex-home"

[agents.badtpl]
launch = {fake}, "launch", "{{session}}", "--model", "{{nope}}", "{{prompt}}"]

[agents.noresume]
launch = {fake}, "launch", "{{session}}", "--model", "{{model}}", "{{prompt}}"]
resume = []

[agents.oneshot]
launch = {fake}, "launch", "{{session}}", "--model", "{{model}}", "{{prompt}}"]
resume = []

[agents.ide]
headless = false

[agents.off]
enabled = false
launch = ["true"]
"""
            )
        self.opened(self.alpha, "A-1", "--new-worktree")
        self.worktree = store.read("alpha", "A-1")[0]["worktree"]

    def settle(self, item="A-1", turn=None, timeout=15):
        """Wait until the launched agent posted (the turn moved past `turn`)."""
        deadline = time.monotonic() + timeout
        start = int(store.read("alpha", item)[0]["turn"]) if turn is None else turn
        while time.monotonic() < deadline:
            header, _ = store.read("alpha", item)
            if int(header["turn"]) > start and not sessions.holder_alive(header):
                return header
            time.sleep(0.1)
        log = "".join(open(os.path.join(self.home, "logs", f), encoding="utf-8").read() for f in os.listdir(os.path.join(self.home, "logs")))
        self.fail(f"the agent did not post in time:\n{log}")

    def records(self):
        with open(self.record, encoding="utf-8") as source:
            return [line.split() for line in source]


class Dispatch(DispatchEnv):
    def test_approve_uses_default_cast_with_and_without_models(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[defaults.cast]\ncoder = "fake"\nreviewer = "fake2:m2"\nqa = "fake:m3"\n')
        self.assertEqual(agents.default_cast(), {"coder": ("fake", ""), "reviewer": ("fake2", "m2"), "qa": ("fake", "m3")})
        self.ok(self.alpha, "approve", "A-1")
        header, _ = store.read("alpha", "A-1")
        self.assertEqual(header["cast"], "coder=fake reviewer=fake2:m2 qa=fake:m3")

    def test_new_worktree_follows_the_convention(self):
        self.assertEqual(self.worktree, os.path.join(self.tmp.name, "wt", "alpha", "A-1"))
        self.assertTrue(os.path.isdir(self.worktree))
        self.assertEqual(store.read("alpha", "A-1")[0]["branch"], "pantheon/a-1")
        again = self.cli(self.alpha, "init", "A-1b", "--new-worktree", "--branch", "pantheon/a-1")
        self.assertEqual(again.returncode, 1)

    def test_nothing_launches_before_the_human_approves(self):
        refused = self.cli(self.alpha, "dispatch", "A-1")
        self.assertIn("is not approved", refused.stderr)
        self.assertFalse(os.path.exists(self.record))

    def test_approve_completes_and_checks_the_cast(self):
        missing = self.cli(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1")
        self.assertIn("no agent for reviewer", missing.stderr)
        same = self.cli(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m1", "--cast", "qa=fake2:m3")
        self.assertIn("runs another model", same.stderr)
        self.assertIn("disabled", self.cli(self.alpha, "approve", "A-1", "--cast", "coder=off", "--cast", "reviewer=fake:m2", "--cast", "qa=fake:m3").stderr)
        self.assertIn("has no planner", self.cli(self.alpha, "approve", "A-1", "--cast", "planner=fake").stderr)
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[defaults.cast]\ncoder = "fake"\n')
        self.ok(self.alpha, "approve", "A-1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        header, history = store.read("alpha", "A-1")
        self.assertEqual(header["cast"], "coder=fake reviewer=fake2:m2 qa=fake2:m3")
        self.assertTrue(header["approved"])
        self.assertIn("Approved for dispatch", history)

    def test_an_agent_session_cannot_approve(self):
        coder = self.join(self.alpha, "coder", "A-1")
        self.env["PANTHEON_SESSION"] = coder
        refused = self.cli(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.assertIn("is the human's", refused.stderr)

    def test_a_full_round_trip_resumes_each_agent_conversation(self):
        self.env["FAKE_REVIEWER"] = "CHANGES_REQUESTED,APPROVED"
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3", "--dispatch")
        self.assertEqual(self.settle(turn=0)["next"], "reviewer")
        self.assertIn("launched reviewer@fake2", self.ok(self.alpha, "dispatch", "A-1"))
        self.assertEqual(self.settle(turn=1)["next"], "coder")
        self.assertIn("resumed coder@fake", self.ok(self.alpha, "dispatch", "A-1"))
        self.assertEqual(self.settle(turn=2)["round"], "2")
        self.assertIn("resumed reviewer@fake2", self.ok(self.alpha, "dispatch", "A-1"))
        self.assertEqual(self.settle(turn=3)["next"], "qa")
        self.ok(self.alpha, "dispatch", "A-1")
        header = self.settle(turn=4)
        self.assertEqual((header["next"], header["verdict"]), ("human", "PASSED"))
        self.assertIn("waits on the human", self.cli(self.alpha, "dispatch", "A-1").stderr)

        runs = self.records()
        self.assertEqual([r[0] for r in runs], ["launch", "launch", "resume", "resume", "launch"])
        self.assertEqual(runs[0][1], runs[2][1], "the coder's second round continues its conversation")
        self.assertEqual(runs[1][1], runs[3][1])
        self.assertEqual([r[2] for r in runs], ["m1", "m2", "m1", "m2", "m3"])
        self.assertTrue(all(r[4] == self.worktree for r in runs), "agents run in the item's worktree")
        history = store.read("alpha", "A-1")[1]
        self.assertIn("coder@fake [", history)
        self.assertIn("qa@fake2 [", history)
        self.assertEqual(len([s for s in sessions.every() if s["item"] == "A-1"]), 3)

    def test_an_agent_that_cannot_resume_starts_a_new_conversation(self):
        self.env["FAKE_REVIEWER"] = "CHANGES_REQUESTED,APPROVED"
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=oneshot:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3", "--dispatch")
        self.settle(turn=0)
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=1)
        self.assertIn("launched coder@oneshot", self.ok(self.alpha, "dispatch", "A-1"))
        self.settle(turn=2)
        coder_runs = [r for r in self.records() if r[3] == "coder"]
        self.assertNotEqual(coder_runs[0][1], coder_runs[1][1])

    def test_dispatch_refuses_a_held_or_revoked_item(self):
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        holder = self.join(self.alpha, "coder", "A-1", model="m1")
        self.assertIn(f"held by session {holder}", self.cli(self.alpha, "dispatch", "A-1").stderr)
        self.ok(self.alpha, "leave", holder)
        self.ok(self.alpha, "revoke", "A-1")
        self.assertIn("is not approved", self.cli(self.alpha, "dispatch", "A-1").stderr)

    def test_dry_run_and_manual_agents_launch_nothing(self):
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=ide:gemini-3", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        manual = self.cli(self.alpha, "dispatch", "A-1")
        self.assertEqual(manual.returncode, 3)
        self.assertIn("join alpha/A-1 --role coder --agent ide --model gemini-3", manual.stdout)
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        dry = self.ok(self.alpha, "dispatch", "A-1", "--dry-run")
        self.assertIn("would run in", dry)
        self.assertIn("--model m1", dry)
        self.assertEqual(sessions.every(), [])
        self.assertFalse(os.path.exists(self.record))

    def test_a_plan_runs_in_the_main_checkout_of_its_repo(self):
        self.opened(self.alpha, "P-1", "--kind", "plan", "--title", "Plan")
        self.assertEqual(store.read("alpha", "P-1")[0].get("worktree", ""), "")
        self.ok(self.alpha, "approve", "P-1", "--cast", "planner=fake:m1", "--cast", "reviewer=fake2:m2")
        header = store.read("alpha", "P-1")[0]
        self.assertEqual(header["next"], "planner")
        dry = self.ok(self.alpha, "dispatch", "P-1", "--dry-run")
        self.assertIn(f"would run in {os.path.realpath(self.alpha)}", dry)

    def test_a_missing_binary_frees_the_item(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.ghost]\nlaunch = ["/nonexistent/agent", "{prompt}"]\n')
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=ghost:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        failed = self.cli(self.alpha, "dispatch", "A-1")
        self.assertIn("could not start ghost", failed.stderr)
        self.assertEqual(store.read("alpha", "A-1")[0]["holder"], "")

    def test_a_failed_launch_closes_its_attempt_and_the_next_one_counts_on(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.ghost]\nlaunch = ["/nonexistent/agent", "{prompt}"]\n')
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=ghost:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.cli(self.alpha, "dispatch", "A-1")
        entry = sessions.every()[0]["history"][0]
        self.assertEqual((entry["outcome"], bool(entry["ended"])), ("no se pudo lanzar", True))
        self.assertIn("could not start ghost", entry["cause"])
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        history = sessions.turn_history("alpha", "A-1", "0")
        self.assertEqual([attempt["number"] for _, attempt in history], [1, 2])
        self.assertEqual(history[0][1]["outcome"], "no se pudo lanzar")
        self.assertTrue(history[0][1]["ended"])


class RolePermissions(DispatchEnv):
    def extras(self):
        with open(self.record + ".extra", encoding="utf-8") as source:
            return [json.loads(line) for line in source]

    def approve(self, coder="fake:m1", reviewer="fake2:m2", qa="fake2:m3"):
        self.ok(self.alpha, "approve", "A-1", "--cast", f"coder={coder}", "--cast", f"reviewer={reviewer}", "--cast", f"qa={qa}")

    def drive(self):
        for turn in range(3):
            self.ok(self.alpha, "dispatch", "A-1")
            self.settle(turn=turn)

    def test_designer_launches_with_coder_profile_and_contract(self):
        self.opened(self.alpha, "A-2", "--new-worktree", "--flow", "designer,reviewer")
        self.ok(self.alpha, "approve", "A-2", "--cast", "designer=fake:m1", "--cast", "reviewer=fake2:m2")
        self.ok(self.alpha, "dispatch", "A-2")
        header = self.settle(item="A-2", turn=0)
        self.assertEqual(header["next"], "reviewer")
        extra = self.extras()[0]
        self.assertEqual(extra["role"], "designer")
        self.assertIn("Rol: designer (Apolo)", extra["prompt"])
        self.assertIn("Edit", extra["settings"]["permissions"]["allow"])
        self.assertIn("Bash(git commit *)", extra["settings"]["permissions"]["allow"])

    def test_designer_can_request_a_commit(self):
        self.opened(self.alpha, "A-2", "--new-worktree", "--flow", "designer,reviewer")
        self.env["FAKE_STAGE"] = "design.html"
        self.ok(self.alpha, "approve", "A-2", "--cast", "designer=fake:m1", "--cast", "reviewer=fake2:m2")
        self.ok(self.alpha, "dispatch", "A-2")
        header = self.settle(item="A-2", turn=0)
        self.assertEqual(json.loads(header["pending_commit"]), ["design.html"])
        self.assertEqual(header["next"], "reviewer")

    def test_process_exit_records_usage_for_each_dispatched_role(self):
        self.env["FAKE_USAGE"] = os.path.join(os.path.dirname(__file__), "fixtures", "usage", "codex-first.jsonl")
        self.approve()
        self.drive()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            sessions.settle_all()
            records = sessions.every()
            if all(record["state"] == "finished" for record in records):
                break
            time.sleep(0.05)
        expected = json.loads(open(self.env["FAKE_USAGE"], encoding="utf-8").read())["usage"]
        for record in records:
            self.assertEqual(record["attempt"], 1)
            self.assertEqual(len(record["usage"]), 1)
            self.assertIn(".", record["history"][0]["launched_at"])
            self.assertEqual(record["usage"][0]["interval"]["start"], record["history"][0]["launched_at"])
            self.assertEqual(record["usage"][0]["tokens"]["input"], expected["input_tokens"] - expected["cached_input_tokens"])
            self.assertEqual(record["usage"][0]["tokens"]["cache_read"], expected["cached_input_tokens"])
        header, history = store.read("alpha", "A-1")
        self.assertEqual(header["turn"], "3")
        self.assertEqual(history.count("## usage ·"), 3)

    def test_each_role_receives_the_settings_of_its_profile(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[permissions.alpha]\nallow = ["Bash(make test *)"]\n')
        self.approve()
        self.drive()
        by_role = {e["role"]: e["settings"]["permissions"] for e in self.extras()}
        self.assertEqual(set(by_role), {"coder", "reviewer", "qa"})
        for role, rules in by_role.items():
            self.assertIn("Read", rules["allow"])
            self.assertIn("Bash(git status *)", rules["allow"])
            self.assertIn("Bash(make test *)", rules["allow"])
            self.assertTrue(any(r.startswith("Bash(python3 -I ") and r.endswith(" post *)") for r in rules["allow"]))
            for denied in ("Bash(gh *)", "Bash(glab *)", "Read(**/.env)"):
                self.assertIn(denied, rules["deny"])
            self.assertFalse([r for r in rules["allow"] if re.search(r"\w=\S*\*", r)])
        self.assertIn("Bash(git push origin pantheon/a-1)", by_role["coder"]["allow"])
        self.assertIn("Bash(git push -u origin pantheon/a-1)", by_role["coder"]["allow"])
        self.assertNotIn("Bash(git push *)", by_role["coder"]["deny"])
        self.assertIn("Edit", by_role["coder"]["allow"])
        self.assertIn("Write", by_role["coder"]["allow"])
        self.assertIn("Bash(git commit *)", by_role["coder"]["allow"])
        self.assertIn("Bash(git add -A *)", by_role["coder"]["deny"])
        for role in ("reviewer", "qa"):
            self.assertIn("Bash(git push *)", by_role[role]["deny"])
            self.assertNotIn("Edit", by_role[role]["allow"])
            self.assertNotIn("Write", by_role[role]["allow"])
            self.assertFalse([r for r in by_role[role]["allow"] if "git commit" in r or "git add" in r])

    def test_qa_settings_allow_session_probes_and_read_only_filters(self):
        self.approve()
        self.drive()
        extras = self.extras()
        for extra in extras:
            allow = extra["settings"]["permissions"]["allow"]
            for utility in ("tail", "head", "grep", "wc", "sort", "cat", "ls", "echo"):
                self.assertIn(f"Bash({utility} *)", allow)
        qa = next(extra for extra in extras if extra["role"] == "qa")
        rules = qa["settings"]["permissions"]
        record = next(record for record in sessions.every() if record["role"] == "qa")
        directory = f"/tmp/pantheon-qa/{record['id']}"
        self.assertIn(f"Write(/{directory}/**)", rules["allow"])
        for rule in (f"Edit(/{directory}/**)", f"Bash(PANTHEON_HOME={directory}/home python3 -I pantheon.py *)"):
            with self.subTest(rule=rule):
                self.assertIn(rule, rules["allow"])
        self.assertIn(f"Bash(python3 -I {directory}/*)", rules["allow"])
        self.assertTrue(any(rule.startswith(f"Bash(PANTHEON_HOME={directory}/home python3 -I ") and rule.endswith(" *)") for rule in rules["allow"]))
        self.assertNotIn("Bash(python3 *)", rules["allow"])
        for denied in ("Bash(git push *)", "Bash(gh *)", "Bash(glab *)", "Read(**/.env)"):
            self.assertIn(denied, rules["deny"])

    def test_the_settings_file_goes_when_the_session_closes(self):
        self.approve()
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        time.sleep(0.5)
        sessions.settle_all()
        record = [s for s in sessions.every() if s["role"] == "coder"][0]
        self.assertEqual(record["state"], "finished")
        self.assertEqual(os.listdir(os.path.join(self.home, "agents")), [])

    def test_codex_sandbox_follows_the_role_and_codex_home_is_per_agent(self):
        self.approve(coder="fcodex:m1", reviewer="fcodex:m2", qa="fcodex:m3")
        self.drive()
        coder, reviewer, qa = self.extras()
        for each, sandbox in ((coder, "danger-full-access"), (reviewer, "workspace-write"), (qa, "workspace-write")):
            self.assertEqual((each["sandbox"], each["add_dir"]), (sandbox, self.home))
        self.assertEqual(coder["codex_home"], os.path.join(self.tmp.name, "codex-home"))

    def test_agents_run_in_their_own_group_with_stdin_closed(self):
        self.approve()
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        extra = self.extras()[0]
        self.assertEqual(extra["stdin"], "")
        self.assertTrue(extra["group_leader"])

    def test_dispatch_checks_everything_before_taking_the_item(self):
        refused = self.cli(self.alpha, "approve", "A-1", "--cast", "coder=badtpl:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.assertIn("unknown placeholder {nope}", refused.stderr)
        self.assertFalse(store.read("alpha", "A-1")[0].get("approved"))
        failed = self.cli(self.alpha, "dispatch", "A-1")
        self.assertIn("is not approved", failed.stderr)
        self.assertEqual(sessions.every(), [])
        self.assertEqual(store.read("alpha", "A-1")[0].get("holder", ""), "")

    def test_a_failure_after_taking_the_item_frees_it_and_the_settings(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.ghost]\nlaunch = ["/nonexistent/agent", "--settings", "{settings}", "{prompt}"]\n')
        self.approve(coder="ghost:m1")
        self.assertIn("could not start ghost", self.cli(self.alpha, "dispatch", "A-1").stderr)
        self.assertEqual(store.read("alpha", "A-1")[0]["holder"], "")
        self.assertEqual(os.listdir(os.path.join(self.home, "agents")), [])
        self.assertEqual([s["state"] for s in sessions.every()], ["left"])

    def test_it_does_not_launch_over_a_running_attempt(self):
        self.approve()
        sleeper = subprocess.Popen(("sleep", "30"))
        self.addCleanup(sleeper.kill)
        record = sessions.create("fake", "coder", repo="alpha", item="A-1", model="m1", mode="headless")
        sessions.touch(record, pid=sleeper.pid, pid_start=sessions.process_stat(sleeper.pid)[1], launched_turn="0")
        busy = self.cli(self.alpha, "dispatch", "A-1")
        self.assertIn(f"session {record['id']} is still running", busy.stderr)
        self.assertFalse(os.path.exists(self.record))

    def test_a_process_that_ends_without_posting_dies_and_the_next_launch_is_a_retry(self):
        self.env["FAKE_CRASH"] = "1"
        self.approve()
        self.ok(self.alpha, "dispatch", "A-1")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not os.path.exists(self.record + ".extra"):
            time.sleep(0.1)
        time.sleep(0.5)
        sessions.settle_all()
        self.assertEqual(sessions.every()[0]["state"], "died")
        self.assertNotIn("reintento", self.extras()[0]["prompt"])
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        retry = self.extras()[1]["prompt"]
        self.assertIn("reintento del mismo turno", retry)
        self.assertNotIn("nueva ronda", retry)
        self.assertEqual([r[0] for r in self.records()], ["launch", "resume"])
        self.assertEqual(len(sessions.every()), 1)

    def test_a_failure_after_the_process_started_ends_it_before_freeing_the_item(self):
        from unittest import mock

        from pantheon import dispatch

        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.slow]\nlaunch = ["sh", "-c", "(trap \'\' TERM; exec sleep 30) & wait", "x", "{prompt}"]\n')
        self.approve(coder="slow:m1")
        real = sessions.touch
        launched = []

        def failing(record, **changes):
            if changes.get("pid"):
                launched.append(changes["pid"])
                raise OSError("disk full")
            return real(record, **changes)

        with mock.patch.object(sessions, "touch", failing):
            with self.assertRaises(dispatch.Unsettled):
                dispatch.run("alpha", "A-1")
        self.assertEqual(len(launched), 1)
        self.assertFalse(sessions.pid_running(launched[0]))
        self.assertFalse(sessions.group_alive(launched[0]))
        header = store.read("alpha", "A-1")[0]
        dead = sessions.load(header["holder"])
        self.assertEqual((dead["state"], dead["uncertain"], dead["launching"]), ("died", True, ""))
        self.assertFalse(sessions.holder_alive(header))
        self.assertIsNone(dispatch.running_attempt("alpha", "A-1"))

    def test_a_left_session_whose_process_still_runs_blocks_a_launch_and_leave_stops_it(self):
        self.approve()
        sleeper = subprocess.Popen(("sleep", "30"), start_new_session=True)
        self.addCleanup(sleeper.kill)
        record = sessions.create("fake", "coder", repo="alpha", item="A-1", model="m1", mode="headless")
        start = sessions.process_stat(sleeper.pid)[1]
        sessions.touch(record, pid=sleeper.pid, pid_start=start, state="left")
        self.assertIn("is still running", self.cli(self.alpha, "dispatch", "A-1").stderr)
        sessions.touch(record, pid=sleeper.pid, pid_start=start, state="active")
        self.ok(self.alpha, "leave", record["id"])
        sleeper.wait(timeout=10)
        self.assertEqual(sessions.load(record["id"])["state"], "left")

    def test_an_unconfirmed_stop_after_a_failed_save_keeps_the_identity_and_the_hold(self):
        from unittest import mock

        from pantheon import dispatch

        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.slow]\nlaunch = ["sh", "-c", "sleep 30", "x"]\n')
        self.approve(coder="slow:m1")
        real = sessions.touch
        launched = []

        def failing(record, **changes):
            if changes.get("pid"):
                launched.append(changes["pid"])
                raise OSError("disk full")
            return real(record, **changes)

        real_stop = sessions.stop_group
        with mock.patch.object(sessions, "touch", failing), mock.patch.object(sessions, "stop_group", lambda *a, **k: False):
            with self.assertRaises(dispatch.Stuck):
                dispatch.run("alpha", "A-1")
        self.addCleanup(real_stop, launched[0], 0.2)
        header = store.read("alpha", "A-1")[0]
        saved = sessions.load(header["holder"])
        self.assertEqual((saved["pid"], saved["pgid"], saved["state"], saved["stuck"]), (launched[0], launched[0], "active", True))
        self.assertTrue(sessions.running(saved))
        self.assertEqual(dispatch.running_attempt("alpha", "A-1")["id"], saved["id"])
        self.assertRaises(dispatch.Busy, dispatch.run, "alpha", "A-1")

    def test_a_group_is_confirmed_gone_only_when_every_process_is(self):
        from unittest import mock

        leader = subprocess.Popen(
            ("sh", "-c", "(trap '' TERM; exec sleep 30) & exit 0"), start_new_session=True
        )
        leader.wait()
        self.assertTrue(sessions.group_alive(leader.pid))
        self.assertFalse(sessions.pid_running(leader.pid))
        record = {"mode": "headless", "pid": leader.pid, "pid_start": ""}
        self.assertTrue(sessions.running(record))
        with mock.patch.object(sessions.os, "killpg", side_effect=PermissionError):
            self.assertFalse(sessions.stop_group(leader.pid))
        self.assertTrue(sessions.stop_group(leader.pid, grace=0.2))
        self.assertFalse(sessions.group_alive(leader.pid))

    def test_a_new_round_is_not_a_retry(self):
        self.env["FAKE_REVIEWER"] = "CHANGES_REQUESTED,APPROVED"
        self.approve()
        for turn in range(3):
            self.ok(self.alpha, "dispatch", "A-1")
            self.settle(turn=turn)
        coder_prompts = [e["prompt"] for e in self.extras() if e["role"] == "coder"]
        self.assertIn("nueva ronda", coder_prompts[1])
        self.assertNotIn("reintento", coder_prompts[1])

    def test_join_continues_the_live_session_and_prints_no_export(self):
        first = self.ok(self.alpha, "join", "A-1", "--role", "coder", "--agent", "claude", "--model", "claude-m")
        second = self.ok(self.alpha, "join", "A-1", "--role", "coder", "--agent", "claude", "--model", "claude-m")
        self.assertEqual(first.split()[1], second.split()[1])
        self.assertNotIn("export", first + second)
        self.assertEqual(len(sessions.every()), 1)
        other = self.ok(self.alpha, "join", "A-1", "--role", "coder", "--agent", "codex", "--model", "gpt-x")
        self.assertNotEqual(other.split()[1], first.split()[1])

    def test_every_role_settings_carry_an_empty_attribution_and_the_command_has_one_settings(self):
        self.approve()
        self.drive()
        for extra in self.extras():
            self.assertEqual(extra["settings"]["attribution"], {"commit": "", "pr": "", "sessionUrl": False})
        for builtin in ("launch", "resume"):
            template = agents.definition("claude")[builtin]
            self.assertEqual(template.count("--settings"), 1)
            self.assertEqual(template[template.index("--settings") + 1], "{settings}")
        for builtin in ("launch", "resume"):
            template = agents.definition("codex")[builtin]
            self.assertNotIn("commit_attribution", " ".join(template), "codex 0.175 rejects that -c field")

    def test_a_derived_codex_resume_uses_overrides_instead_of_exec_only_options(self):
        launch = [
            "env", "CODEX_HOME=/x", "codex", "exec", "--json", "--skip-git-repo-check", "-c", 'model_reasoning_effort="high"',
            "--sandbox", "{sandbox}", "--add-dir", "{board}", "--model", "{model}", "{prompt}",
        ]
        resume = agents.derive_resume(launch)
        self.assertEqual(
            resume,
            [
                "env", "CODEX_HOME=/x", "codex", "exec", "resume", "{session}", "--json", "--skip-git-repo-check",
                "-c", 'model_reasoning_effort="high"', "-c", 'sandbox_mode="{sandbox}"', "-c", "{writable}",
                "--model", "{model}", "{prompt}",
            ],
        )
        for forbidden in ("--sandbox", "--add-dir"):
            self.assertNotIn(forbidden, resume)
        literal = agents.derive_resume(["codex", "exec", "--sandbox", "read-only", "--add-dir", "/b", "{prompt}"])
        self.assertNotIn("--sandbox", literal)
        self.assertIn('sandbox_mode="read-only"', literal)
        self.assertIn('sandbox_workspace_write.writable_roots=["/b"]', literal)
        agents.check_template(resume)
        values = {"sandbox": "danger-full-access", "board": "", "writable": "", "settings": ""}
        filled = agents.argv(resume, "P", "T1", "m", **values)
        self.assertIn('sandbox_mode="danger-full-access"', filled)
        self.assertNotIn("--add-dir", filled)
        self.assertEqual(filled[-3:], ["--model", "m", "P"])

    def test_resume_is_derived_from_launch(self):
        self.assertEqual(
            agents.derive_resume(["c", "--session-id", "{session}", "{prompt}"]), ["c", "--resume", "{session}", "{prompt}"]
        )
        self.assertEqual(
            agents.derive_resume(["codex", "exec", "--json", "{prompt}"]),
            ["codex", "exec", "resume", "{session}", "--json", "{prompt}"],
        )
        self.assertEqual(agents.derive_resume(["tool", "{prompt}"]), [])
        self.assertEqual(agents.definition("noresume")["resume"], [])
        self.assertEqual(agents.definition("claude")["resume"][:4], ["claude", "-p", "--resume", "{session}"])
        self.assertIn("resume", agents.definition("codex")["resume"])

    def test_the_codex_conversation_id_comes_from_the_json_of_the_first_turn(self):
        log = os.path.join(self.tmp.name, "codex.log")
        with open(log, "w", encoding="utf-8") as target:
            target.write('$ codex exec\nnot json\n{"type":"thread.started","thread_id":"t-123"}\n{"type":"turn.completed"}\n')
        self.assertEqual(sessions.harness_id(log), "t-123")
        self.assertEqual(sessions.harness_id(os.path.join(self.tmp.name, "none.log")), "")

    def test_the_prompt_names_the_configured_command(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[pantheon]\ncommand = "python3 -I /stable/pantheon.py"\n')
        self.approve()
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        self.assertIn("python3 -I /stable/pantheon.py post alpha/A-1", self.extras()[0]["prompt"])

    def test_tests_do_not_inherit_a_session(self):
        self.assertNotIn("PANTHEON_SESSION", os.environ)
        self.assertNotIn("PANTHEON_SESSION", self.env)


class TurnGuardRace(DispatchEnv):
    def approve(self):
        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")

    def moved_before_lock(self):
        original = sessions.hold

        def moved(slug, item, role, record, **kwargs):
            with store.locked(slug):
                header, history = store.read(slug, item)
                header["turn"] = "1"
                store.write(slug, item, header, history)
            return original(slug, item, role, record, **kwargs)

        return moved

    def test_a_turn_advance_before_hold_leaves_no_session(self):
        self.approve()
        before = sessions.every()
        args = cli.parser().parse_args(["dispatch", "alpha/A-1", "--expect-turn", "0"])
        with patch.object(sessions, "hold", side_effect=self.moved_before_lock()):
            with self.assertRaises(cli.Failure):
                args.run(args)
        self.assertEqual(store.read("alpha", "A-1")[0].get("holder", ""), "")
        self.assertEqual(sessions.every(), before)

    def test_a_turn_advance_before_hold_preserves_a_finished_session(self):
        self.approve()
        old = sessions.create("fake", "coder", repo="alpha", item="A-1", model="m1", mode="headless", harness_session="fixture-id")
        sessions.close(old, "finished")
        before = sessions.every()
        args = cli.parser().parse_args(["dispatch", "alpha/A-1", "--expect-turn", "0"])
        with patch.object(sessions, "hold", side_effect=self.moved_before_lock()):
            with self.assertRaises(cli.Failure):
                args.run(args)
        self.assertEqual(store.read("alpha", "A-1")[0].get("holder", ""), "")
        self.assertEqual(sessions.every(), before)

    def test_elios_between_hold_and_save_preserves_holder_at_start(self):
        self.approve()
        watcher = elios.Elios()
        original = sessions.hold
        observed = {}

        def tick_after_hold(slug, item, role, record, **kwargs):
            original(slug, item, role, record, **kwargs)
            header, _ = store.read(slug, item)
            observed["taken"] = header["holder"]
            observed["session_exists"] = sessions.load(record["id"]) is not None
            watcher.watch_holder(slug, item, header)
            observed["after_watch"] = store.read(slug, item)[0].get("holder", "")

        def observe_start(slug, item, role, agent, model, spec, header, record, *args):
            observed["start_holder"] = store.read(slug, item)[0].get("holder", "")
            observed["start_session"] = record["id"]
            return "launch boundary reached"

        args = cli.parser().parse_args(["dispatch", "alpha/A-1", "--expect-turn", "0"])
        with patch.object(sessions, "hold", side_effect=tick_after_hold), \
                patch.object(dispatch, "start", side_effect=observe_start), \
                patch.object(watcher, "alert") as alert:
            args.run(args)
        self.assertTrue(observed["session_exists"])
        self.assertEqual(observed["after_watch"], observed["taken"])
        self.assertEqual(observed["start_holder"], observed["start_session"])
        self.assertEqual(alert.call_count, 0)


if __name__ == "__main__":
    unittest.main()
