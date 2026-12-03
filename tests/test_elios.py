"""Tests for step 6: Elios, the watcher.

Run: python3 -I ~/.agents/skills/pantheon/tests/run.py
"""

import datetime
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from env import description, SCRIPT, Env

from pantheon import dispatch, elios, sessions, store

FAKE = os.path.join(HERE, "fake_agent.py")
NOTIFY = os.path.join(HERE, "fake_notify.py")
CAST = ("--cast", "coder=fake:m1", "--cast", "reviewer=fake:m2", "--cast", "qa=fake:m3")


class Watch(Env):
    def setUp(self):
        super().setUp()
        self.notices = os.path.join(self.tmp.name, "notices.txt")
        self.record = os.path.join(self.tmp.name, "record.txt")
        self.env["FAKE_RECORD"] = self.record
        # Agents launched by an in-process tick inherit os.environ.
        patched = mock.patch.dict(os.environ, {"FAKE_RECORD": self.record})
        patched.start()
        self.addCleanup(patched.stop)
        quiet = mock.patch.object(elios, "log", lambda text: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        python = f'"{sys.executable}", "-I"'
        fake = f'[{python}, "{FAKE}"'
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(
                f"""
[worktrees]
path = "{self.tmp.name}/wt/{{repo}}/{{item}}"

[agents.fake]
launch = {fake}, "launch", "{{session}}", "--model", "{{model}}", "{{prompt}}"]
resume = {fake}, "resume", "{{session}}", "--model", "{{model}}", "{{prompt}}"]

[agents.crash]
launch = [{python}, "-c", "raise SystemExit(1)"]

[agents.slow]
launch = [{python}, "-c", "import time; time.sleep(60)"]

[agents.ghost]
launch = ["/nonexistent/agent"]

[agents.ide]
headless = false
"""
            )
        self.elios_config()
        self.ok(self.alpha, "init", "A-1", "--new-worktree")
        self.addCleanup(self.stop_agents)

    def elios_config(self, extra=""):
        with open(self.config, encoding="utf-8") as source:
            text = source.read().split("\n[elios]\n")[0]
        command = json.dumps([sys.executable, "-I", NOTIFY, self.notices, "{title}", "{body}"])
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(f"{text}\n[elios]\nnotify = {command}\n{extra}\n")

    def stop_agents(self):
        for process in dispatch.children:
            process.kill()
            process.wait()
        dispatch.children.clear()

    def told(self):
        try:
            with open(self.notices, encoding="utf-8") as source:
                return source.read().splitlines()
        except FileNotFoundError:
            return []

    def header(self, item="A-1"):
        return store.read("alpha", item)[0]

    def approve(self, coder="fake:m1", item="A-1"):
        self.ok(self.alpha, "approve", item, "--cast", f"coder={coder}", *CAST[2:])

    def wait_children(self):
        for process in list(dispatch.children):
            process.wait(timeout=15)

    def age(self, session_id, minutes=90):
        past = sessions.utcnow() - datetime.timedelta(minutes=minutes)
        sessions.save({**sessions.load(session_id), "heartbeat": sessions.stamp(past)})

    def test_a_full_round_trip_runs_on_ticks_alone(self):
        os.environ["FAKE_REVIEWER"] = "CHANGES_REQUESTED,APPROVED"
        self.approve()
        watcher = elios.Elios()
        for _ in range(5):
            watcher.tick()
            self.wait_children()
        watcher.tick()
        self.assertEqual((self.header()["next"], self.header()["verdict"]), ("human", "PASSED"))
        with open(self.record, encoding="utf-8") as source:
            runs = [line.split() for line in source]
        self.assertEqual([r[3] for r in runs], ["coder", "reviewer", "coder", "reviewer", "qa"])
        self.assertEqual([r[0] for r in runs], ["launch", "launch", "resume", "resume", "launch"])
        self.assertEqual(self.told(), ["alpha/A-1: your turn\tPASSED · turn 5"])
        watcher.tick()
        elios.Elios().tick()
        self.assertEqual(len(self.told()), 1, "a notice is sent once, also after a restart")

    def test_a_crashed_agent_is_told_and_not_relaunched(self):
        self.approve("crash:m1")
        watcher = elios.Elios()
        watcher.tick()
        holder = self.header()["holder"]
        self.wait_children()
        watcher.tick()
        self.assertEqual(self.header()["holder"], "")
        self.assertEqual(sessions.load(holder)["state"], "died")
        self.assertEqual(len(self.told()), 1)
        self.assertIn("coder died", self.told()[0])
        self.assertIn(f"{holder}.log", self.told()[0])
        watcher.tick()
        elios.Elios().tick()
        self.assertEqual((len(sessions.every()), len(self.told())), (1, 1))

        time.sleep(1.1)  # approvals are stamped to the second
        self.approve()
        watcher.tick()
        self.wait_children()
        self.assertEqual(self.header()["next"], "reviewer", "a new approval tries the turn again")

    def test_an_agent_launched_by_hand_that_crashed_is_not_relaunched(self):
        elios.Elios().tick()
        self.approve("crash:m1")
        self.ok(self.alpha, "dispatch", "A-1")
        record = sessions.every()[0]
        deadline = time.monotonic() + 10
        while sessions.running(record) and time.monotonic() < deadline:
            time.sleep(0.05)
        watcher = elios.Elios()
        watcher.tick()
        watcher.tick()
        self.assertEqual(len(sessions.every()), 1)
        self.assertIn("coder died", self.told()[0])

    def test_a_long_turn_keeps_its_lease_while_its_process_runs(self):
        self.approve("slow:m1")
        watcher = elios.Elios()
        watcher.tick()
        holder = self.header()["holder"]
        self.age(holder)
        self.assertEqual(sessions.holder_alive(self.header()), "")
        elios.Elios().tick()
        self.assertEqual(sessions.holder_alive(self.header()), holder)
        self.assertEqual((len(sessions.every()), self.told()), (1, []))

    def test_an_expired_lease_is_freed_told_once_and_not_launched_over(self):
        self.approve()
        holder = self.join(self.alpha, "coder", "A-1", model="m1")
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual((self.header()["holder"], self.told()), (holder, []))
        self.age(holder)
        watcher.tick()
        watcher.tick()
        self.assertEqual(self.header()["holder"], "")
        self.assertEqual(len(self.told()), 1)
        self.assertIn("coder lease expired", self.told()[0])
        self.assertFalse(os.path.exists(self.record), "its agent may still be working in the worktree")

    def test_a_reused_pid_is_not_the_agent(self):
        if not sessions.process_stat(os.getpid())[1]:
            self.skipTest("needs /proc")
        self.assertTrue(sessions.pid_running(os.getpid()))
        self.assertTrue(sessions.pid_running(os.getpid(), sessions.process_stat(os.getpid())[1]))
        self.assertFalse(sessions.pid_running(os.getpid(), "another-boot:1"))

    def test_a_zombie_has_finished(self):
        if not sessions.process_stat(os.getpid())[1]:
            self.skipTest("needs /proc")
        process = subprocess.Popen([sys.executable, "-I", "-c", ""])
        try:
            deadline = time.monotonic() + 10
            while sessions.process_stat(process.pid)[0] != "Z" and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(sessions.pid_running(process.pid))
        finally:
            process.wait()

    def test_manual_agents_and_failed_launches_are_told_once(self):
        self.ok(self.alpha, "init", "A-2", "--new-worktree")
        self.approve("ide:gemini-3")
        self.approve("ghost:m1", item="A-2")
        watcher = elios.Elios()
        watcher.tick()
        watcher.tick()
        told = self.told()
        self.assertEqual(len(told), 2, told)
        self.assertIn("join alpha/A-1 --role coder --agent ide --model gemini-3", told[0])
        self.assertIn("could not start ghost", told[1])
        self.assertEqual(self.header("A-2")["holder"], "")

    def test_a_busy_item_is_tried_again(self):
        self.approve()
        watcher = elios.Elios()
        with mock.patch.object(dispatch, "run", side_effect=dispatch.Busy("closing")):
            watcher.tick()
        self.assertEqual((self.told(), sessions.every()), ([], []))
        watcher.tick()
        self.wait_children()
        self.assertEqual(self.header()["next"], "reviewer")

    def test_nothing_launches_without_approval_or_after_revoke(self):
        watcher = elios.Elios()
        watcher.tick()
        self.approve()
        self.ok(self.alpha, "revoke", "A-1")
        watcher.tick()
        self.assertEqual(sessions.every(), [])

    def test_notify_only_repos_are_watched_but_never_launched(self):
        self.elios_config('notify_only = ["alpha"]')
        self.approve()
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual(sessions.every(), [])
        self.assertIn("nothing to launch", self.ok(self.alpha, "elios", "--dry-run"))
        coder = self.join(self.alpha, "coder", "A-1", model="m1")
        self.ok(self.alpha, "post", "A-1", "--session", coder, "--next", "human", "-m", description("which one?"))
        watcher.tick()
        self.assertEqual(self.told(), ["alpha/A-1: your turn\tescalated · turn 1"])

    def test_the_first_look_is_silent_and_the_humans_own_posts_too(self):
        self.ok(self.alpha, "post", "A-1", "--role", "human", "--next", "coder", "-m", description("go"))
        coder = self.join(self.alpha, "coder", "A-1")
        self.ok(self.alpha, "post", "A-1", "--session", coder, "--next", "human", "-m", description("?"))
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual(self.told(), [])
        self.ok(self.alpha, "post", "A-1", "--role", "human", "--next", "human", "-m", description("thinking"))
        watcher.tick()
        self.assertEqual(self.told(), [])

    def test_steps_that_become_ready_are_told(self):
        elios.Elios().tick()
        plan = os.path.join(self.tmp.name, "plan.md")
        with open(plan, "w", encoding="utf-8") as target:
            target.write("## Steps\n\n1. Model.\n2. API. Depends on: 1\n")
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        self.ok(self.alpha, "plan", "P", "--role", "human", "--file", plan)
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual(self.told(), [], "a plan that is not approved has nothing to start")
        self.ok(self.alpha, "post", "P", "--role", "human", "--verdict", "APPROVED", "-m", description("yes"))
        watcher.tick()
        self.assertEqual(len(self.told()), 1)
        self.assertIn("Step 1 can start", self.told()[0])
        self.ok(self.alpha, "init", "S-1", "--plan", "P", "--step", "1")
        self.ok(self.alpha, "post", "S-1", "--role", "human", "--next", "human", "--verdict", "PASSED", "-m", description("done"))
        watcher.tick()
        watcher.tick()
        self.assertEqual(len(self.told()), 2)
        self.assertIn("Step 2 can start", self.told()[1])
        self.assertFalse(os.path.exists(store.item_path("alpha", "S-2")))

    def test_dry_run_changes_nothing(self):
        self.approve()
        out = self.ok(self.outside, "elios", "--dry-run")
        self.assertIn("alpha/A-1: would run in", out)
        self.assertEqual(sessions.every(), [])
        self.assertFalse(os.path.exists(elios.state_path()))

    def test_an_agent_session_cannot_run_elios(self):
        self.env["PANTHEON_SESSION"] = self.join(self.alpha, "coder", "A-1")
        self.assertIn("is the human's", self.cli(self.alpha, "elios", "--once").stderr)

    def test_a_broken_item_or_notifier_does_not_stop_the_watch(self):
        self.ok(self.alpha, "init", "A-0", "--new-worktree")
        header, history = store.read("alpha", "A-0")
        store.write("alpha", "A-0", {**header, "approved": "x", "cast": "broken"}, history)
        with open(self.config, encoding="utf-8") as source:
            text = source.read().replace(json.dumps(sys.executable) + f', "-I", "{NOTIFY}"', '"/nonexistent/notify"')
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(text)
        self.approve("ide:gemini-3")
        watcher = elios.Elios()
        watcher.tick()
        self.assertIn("launch of alpha/A-0", watcher.errors)
        self.assertIn("alpha/A-1", watcher.state["tried"])

    def test_one_elios_runs_and_stopping_it_leaves_its_agents_running(self):
        self.approve("slow:m1")
        command = (sys.executable, "-I", SCRIPT, "elios", "--interval", "0.1")
        service = subprocess.Popen(command, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        pid = 0
        try:
            deadline = time.monotonic() + 15
            while not pid and time.monotonic() < deadline:
                pid = next((r["pid"] for r in sessions.every() if r["pid"]), 0)
                time.sleep(0.05)
            self.assertTrue(pid, "Elios launched the approved turn")
            second = self.cli(self.outside, "elios", "--once")
            self.assertEqual(second.returncode, elios.ALREADY_RUNNING)
            self.assertIn("already running", second.stderr)
            service.send_signal(signal.SIGTERM)
            self.assertEqual(service.wait(timeout=10), 0)
            self.assertTrue(sessions.pid_running(pid))
            self.ok(self.outside, "elios", "--once")
            self.assertEqual(len(sessions.every()), 1, "the next Elios takes over without relaunching")
        finally:
            if service.poll() is None:
                service.kill()
                service.wait()
            service.stderr.close()
            if pid:
                os.kill(pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
