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

from pantheon import agents, board, dispatch, elios, sessions, store

FAKE = os.path.join(HERE, "fake_agent.py")
FLAKY = """import os, sys
with open(sys.argv[2], "a", encoding="utf-8") as count:
    count.write("run\\n")
if os.path.exists(sys.argv[1]):
    print("Insufficient balance: add credits to continue")
    raise SystemExit(1)
print("ok")
"""
BUSTED = """import os, sys
with open(sys.argv[2], "a", encoding="utf-8") as count:
    count.write("run\\n")
if os.path.exists(sys.argv[1]):
    print("Error: unknown configuration field commit_attribution for -c/--config")
    raise SystemExit(1)
print("ok")
"""
NOTIFY = os.path.join(HERE, "fake_notify.py")
CAST = ("--cast", "coder=fake:m1", "--cast", "reviewer=fake:m2", "--cast", "qa=fake:m3")


class Watch(Env):
    def setUp(self):
        super().setUp()
        self.notices = os.path.join(self.tmp.name, "notices.txt")
        self.record = os.path.join(self.tmp.name, "record.txt")
        self.env["FAKE_RECORD"] = self.record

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

[agents.hang]
launch = ["sh", "-c", "trap '' TERM; sleep 60 & wait", "x", "{{prompt}}"]

[agents.broke]
launch = [{python}, "-c", "print('You exceeded your current quota, please check your plan and billing details. Try again in 2 hours'); raise SystemExit(1)"]

[agents.flaky]
launch = [{python}, "{self.tmp.name}/flaky.py", "{self.tmp.name}/flaky.flag", "{self.tmp.name}/flaky.count", "{{prompt}}"]

[agents.busted]
launch = [{python}, "{self.tmp.name}/busted.py", "{self.tmp.name}/busted.flag", "{self.tmp.name}/busted.count", "{{prompt}}"]

[agents.picky]
launch = [{python}, "-c", "import os, sys; raise SystemExit(0 if os.path.isdir('.git') else 1)"]
"""
            )
        for script, text in (("flaky.py", FLAKY), ("busted.py", BUSTED)):
            with open(os.path.join(self.tmp.name, script), "w", encoding="utf-8") as target:
                target.write(text)
        self.elios_config()
        self.opened(self.alpha, "A-1", "--new-worktree")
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
        for record in sessions.every():
            if record.get("pid"):
                sessions.stop_group(record["pid"], grace=0.2)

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
        self.assertEqual(self.turns(), ["alpha/A-1: your turn\tPASSED · turn 5"])
        self.assertEqual(len(self.notes("alert")), 6, "five launches and the turn handed to the human")
        self.assertEqual(len([line for line in self.told() if "launched" in line]), 5)
        watcher.tick()
        elios.Elios().tick()
        self.assertEqual(len(self.turns()), 1, "a notice is sent once, also after a restart")

    def test_the_test_home_outlives_every_cleanup_so_no_cleanup_reads_the_real_one(self):
        self.addCleanup(lambda: self.assertEqual(os.environ.get("PANTHEON_HOME"), self.home))

    def turns(self):
        return [line for line in self.told() if "your turn" in line]

    def live(self):
        return [r for r in sessions.every() if r.get("state") == "active" and r.get("pid") and sessions.running(r)]

    def notes(self, key, item="A-1"):
        return board.keyed_notes(store.read("alpha", item)[1], key)

    def age_launch(self, session_id, minutes=120):
        past = sessions.utcnow() - datetime.timedelta(minutes=minutes)
        sessions.save({**sessions.load(session_id), "launched": sessions.stamp(past)})

    def extras(self):
        with open(self.record + ".extra", encoding="utf-8") as source:
            return [json.loads(line) for line in source]

    def test_a_crash_is_retried_once_resuming_the_conversation_and_not_as_a_new_round(self):
        patched = mock.patch.dict(os.environ, {"FAKE_CRASH": "1"})
        patched.start()
        self.addCleanup(patched.stop)
        self.approve()
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        self.assertEqual(sessions.every()[0]["state"], "active", "nobody has closed it yet")
        watcher.tick()
        self.assertLessEqual(len(self.live()), 1)
        self.wait_children()
        watcher.tick()
        self.assertEqual(self.header()["next"], "reviewer")
        with open(self.record, encoding="utf-8") as source:
            runs = [line.split() for line in source]
        self.assertEqual([r[0] for r in runs[:2]], ["launch", "resume"])
        self.assertEqual(runs[0][1], runs[1][1], "the conversation is resumed")
        self.assertIn("reintento del mismo turno", self.extras()[1]["prompt"])
        self.assertNotIn("nueva ronda", self.extras()[1]["prompt"])
        self.assertEqual(sorted(s["role"] for s in sessions.every()), ["coder", "reviewer"], "the retry reused the coder session")
        self.assertEqual(len(self.notes("crash")), 1)
        coder = next(s for s in sessions.every() if s["role"] == "coder")
        first, second = coder["history"][:2]
        self.assertEqual((first["number"], first["resumed"], first["retry"], first["outcome"]), (1, False, False, "cayó"))
        self.assertEqual((second["number"], second["resumed"], second["retry"]), (2, True, True))
        self.assertTrue(first["ended"] and first["launched"])
        self.assertIn("Intentos de este turno (1 hasta ahora)", self.notes("crash")[0][2])
        alerts = [a for a in self.notes("alert") if "el intento" in a[2]]
        self.assertEqual(len(alerts), 1)
        self.assertRegex(alerts[0][2], r"^falló el intento 1 de coder con fake .* porque .*; decidí relanzarlo una vez; sigo$")
        self.assertEqual(len([line for line in self.told() if "launched coder" in line]), 1, "the retry is not a new launch")
        self.assertEqual(len([line for line in self.told() if "coder died, retrying" in line]), 1)
        self.assertIn("falló el intento 1", self.ok(self.alpha, "alerts"))

    def test_a_second_crash_hands_the_turn_to_the_human_and_nothing_launches_again(self):
        self.approve("crash:m1")
        watcher = elios.Elios()
        for _ in range(3):
            watcher.tick()
            self.assertLessEqual(len(self.live()), 1)
            self.wait_children()
        watcher.tick()
        header = self.header()
        self.assertEqual((header["next"], header["holder"]), ("human", ""))
        self.assertIn("cayó dos veces", header["reason"])
        self.assertEqual([s["state"] for s in sessions.every()], ["died", "died"])
        watcher.tick()
        elios.Elios().tick()
        self.assertEqual(len(sessions.every()), 2)
        self.assertEqual(len(self.notes("crash")), 2)
        texts = [a[2] for a in self.notes("alert") if "el intento" in a[2]]
        self.assertEqual(len(texts), 2)
        self.assertIn("el intento 1 de coder", texts[0])
        self.assertIn("el intento 2 de coder", texts[1], "a retry in a new session continues the count")
        second = self.notes("crash")[1][2]
        self.assertIn("intento 2)", second)
        self.assertIn("Intentos de este turno (2 hasta ahora)", second)
        self.assertIn("- intento 1 (", second)
        self.assertIn("resultado: cayó", second)
        history = sessions.turn_history("alpha", "A-1", "0")
        self.assertEqual([entry["number"] for _, entry in history], [1, 2])
        self.assertEqual(len({session_id for session_id, _ in history}), 2)
        self.assertTrue(all(entry["ended"] and entry["launched"] for _, entry in history))
        self.assertEqual(len(self.told()), 3, self.told())
        self.assertIn("coder died again", self.told()[2])
        self.assertEqual(self.turns(), [], "the alert already told the human")

    def test_an_agent_launched_by_hand_that_crashed_gets_the_same_single_retry(self):
        elios.Elios().tick()
        self.approve("crash:m1")
        self.ok(self.alpha, "dispatch", "A-1")
        record = sessions.every()[0]
        deadline = time.monotonic() + 10
        while sessions.running(record) and time.monotonic() < deadline:
            time.sleep(0.05)
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        watcher.tick()
        watcher.tick()
        self.assertEqual(len(sessions.every()), 2)
        self.assertEqual(self.header()["next"], "human")

    def test_a_hung_attempt_is_cut_with_the_child_that_ignores_sigterm_and_retried_once(self):
        patched = mock.patch.object(elios, "TERM_GRACE", 0.3)
        patched.start()
        self.addCleanup(patched.stop)
        self.approve("hang:m1")
        watcher = elios.Elios()
        watcher.tick()
        first = sessions.every()[0]
        self.assertTrue(sessions.group_alive(first["pid"]))
        watcher.tick()
        self.assertEqual(len(sessions.every()), 1, "within the limit nothing is touched")
        self.age_launch(first["id"])
        watcher.tick()
        self.assertFalse(sessions.group_alive(first["pid"]), "no process of the group remains")
        closed = sessions.load(first["id"])
        self.assertEqual(closed["state"], "died")
        self.assertIn("max_turn_minutes", closed["cause"])
        self.assertEqual(closed["history"][-1]["outcome"], "cortado por max_turn_minutes")
        later = [r for r in sessions.every() if r["id"] != first["id"]]
        self.assertEqual(len(later), 1)
        self.assertEqual([r["id"] for r in self.live()], [later[0]["id"]])
        self.age_launch(later[0]["id"])
        watcher.tick()
        self.assertFalse(sessions.group_alive(later[0]["pid"]))
        self.assertEqual(self.live(), [])
        self.assertEqual((self.header()["next"], len(sessions.every())), ("human", 2))
        self.assertIn("max_turn_minutes", self.notes("crash")[0][2])

    def test_the_crash_report_has_log_lines_git_status_duration_and_cause(self):
        worktree = self.header()["worktree"]
        with open(os.path.join(worktree, "wip.txt"), "w", encoding="utf-8") as target:
            target.write("x")
        log_path = os.path.join(self.tmp.name, "attempt.log")
        with open(log_path, "w", encoding="utf-8") as target:
            target.write("===== stamp coder@codex\n$ codex exec\nlast words\n" + "\n".join(f"line {i}" for i in range(30)) + "\n")
        began = sessions.stamp(sessions.utcnow() - datetime.timedelta(minutes=10))
        record = {
            "id": "s-1", "role": "coder", "agent": "codex", "attempt": 1, "cwd": worktree,
            "log": log_path, "launched": began, "ended": sessions.stamp(),
        }
        text = elios.crash_report(record, "el proceso terminó sin postear", agents.read_log(log_path))
        self.assertIn("?? wip.txt", text)
        self.assertIn("causa: el proceso terminó sin postear", text)
        self.assertIn("duración: 10 min", text)
        self.assertIn("line 29", text)
        self.assertNotIn("last words", text, "only the last lines")
        self.assertNotIn("codex exec", text, "dispatch's own header lines are not the agent's output")
        empty = os.path.join(self.tmp.name, "empty.log")
        with open(empty, "w", encoding="utf-8") as target:
            target.write("===== stamp coder@claude\n$ claude -p\n")
        silent = elios.crash_report({**record, "agent": "claude", "log": empty}, "colgado", agents.read_log(empty))
        self.assertIn("sin líneas útiles", silent)
        self.assertIn("--output-format stream-json", silent)
        self.assertNotIn("line 0", silent)

    def test_an_unreadable_state_file_is_an_error_and_not_a_first_start(self):
        self.assertIsNone(elios.load_state())
        os.makedirs(self.home, exist_ok=True)
        for content in ("{not json", "[]", '{"tried": {}}', '{"tried": {}, "told": {}, "ready": {}, "retried": []}'):
            with open(elios.state_path(), "w", encoding="utf-8") as target:
                target.write(content)
            with self.assertRaises(elios.StateError):
                elios.Elios()
            result = self.cli(self.outside, "elios", "--once")
            self.assertEqual(result.returncode, elios.STATE_UNREADABLE, content)
            self.assertIn("cannot read", result.stderr)
            with open(elios.state_path(), encoding="utf-8") as source:
                self.assertEqual(source.read(), content, "the file is not overwritten")
        with open(elios.state_path(), "w", encoding="utf-8") as target:
            target.write('{"tried": {}, "told": {}, "ready": {}}')
        elios.Elios().tick()

    def test_a_new_approval_in_the_same_second_allows_another_attempt(self):
        self.approve("ghost:m1")
        watcher = elios.Elios()
        watcher.tick()
        first = self.header()
        self.assertEqual(self.live(), [])
        self.assertIn("could not launch", self.told()[0])
        self.approve()
        second, history = store.read("alpha", "A-1")
        store.write("alpha", "A-1", {**second, "approved": first["approved"]}, history)
        self.assertNotEqual(first["approval"], second["approval"])
        watcher.tick()
        self.wait_children()
        self.assertEqual(self.header()["next"], "reviewer")

    def test_a_launch_that_could_not_save_its_pid_is_settled_without_a_human_command(self):
        patched = mock.patch.object(elios, "TERM_GRACE", 0.3)
        patched.start()
        self.addCleanup(patched.stop)
        self.approve("slow:m1")
        real_touch, real_save = sessions.touch, sessions.save

        def failing_touch(record, **changes):
            if changes.get("pid"):
                raise OSError("disk full")
            return real_touch(record, **changes)

        def failing_save(record):
            if record.get("pid"):
                raise OSError("disk full")
            return real_save(record)

        with mock.patch.object(sessions, "touch", failing_touch), mock.patch.object(
            sessions, "save", failing_save
        ), mock.patch.object(sessions, "stop_group", lambda *a, **k: False):
            with self.assertRaises(dispatch.Stuck):
                dispatch.run("alpha", "A-1")
        marked = sessions.load(self.header()["holder"])
        self.assertTrue(marked["launching"])
        self.assertFalse(marked["pid"])
        group = next(iter(sessions.groups_of(marked["id"])))
        self.addCleanup(sessions.stop_group, group, 0.2)
        self.assertTrue(sessions.group_alive(group))
        self.assertRaises(dispatch.Busy, dispatch.run, "alpha", "A-1")

        watcher = elios.Elios()
        watcher.tick()
        self.assertTrue(sessions.group_alive(group), "a fresh mark may belong to a launch in progress")
        sessions.save({**sessions.load(marked["id"]), "launching": sessions.stamp(sessions.utcnow() - datetime.timedelta(minutes=5))})
        watcher.tick()
        self.assertFalse(sessions.group_alive(group))
        closed = sessions.load(marked["id"])
        self.assertEqual((closed["state"], closed["launching"], closed["uncertain"]), ("died", "", True))
        later = [r for r in sessions.every() if r["id"] != marked["id"]]
        self.assertEqual([r["id"] for r in self.live()], [r["id"] for r in later])
        self.assertEqual(watcher.state["retried"], {}, "the single retry is still there")
        self.assertIn("no guardó su pid", self.notes("alert")[0][2])
        self.assertIn("sin gastar el reintento", self.notes("alert")[0][2])
        self.assertEqual(self.header()["next"], "coder")

    def test_a_resumed_attempt_gets_its_own_clock_after_a_long_first_one(self):
        patched = mock.patch.dict(os.environ, {"FAKE_CRASH": "1"})
        patched.start()
        self.addCleanup(patched.stop)
        self.approve()
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        first = sessions.every()[0]["id"]
        past = sessions.stamp(sessions.utcnow() - datetime.timedelta(hours=3))
        sessions.save({**sessions.load(first), "started": past, "launched": past})
        watcher.tick()
        resumed = sessions.load(first)
        self.assertEqual(resumed.get("cause", ""), "", "not cut for the time of the attempt before")
        self.assertLess((sessions.utcnow() - sessions.parse_stamp(resumed["launched"])).total_seconds(), 60)
        self.wait_children()
        watcher.tick()
        self.assertEqual(self.header()["next"], "reviewer")

    def test_a_launch_stopped_after_a_failed_pid_save_is_relaunched_without_spending_the_retry(self):
        self.approve("slow:m1")
        real = sessions.touch

        def failing(record, **changes):
            if changes.get("pid"):
                raise OSError("disk full")
            return real(record, **changes)

        with mock.patch.object(sessions, "touch", failing):
            with self.assertRaises(dispatch.Unsettled):
                dispatch.run("alpha", "A-1")
        dead = sessions.load(self.header()["holder"])
        self.assertEqual((dead["state"], dead["uncertain"]), ("died", True))
        self.assertEqual(self.live(), [])
        watcher = elios.Elios()
        watcher.tick()
        later = [r for r in sessions.every() if r["id"] != dead["id"]]
        self.assertEqual([r["id"] for r in self.live()], [r["id"] for r in later])
        self.assertEqual(watcher.state["retried"], {})
        self.assertEqual(watcher.state["recovering"], {})
        self.assertIn("no pudo guardar su pid", self.notes("alert")[0][2])
        self.assertEqual(self.header()["next"], "coder")

    def test_a_restart_between_freeing_the_item_and_deciding_completes_the_recovery(self):
        self.approve("crash:m1")
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        with mock.patch.object(elios.Elios, "after_death", side_effect=RuntimeError("killed")):
            watcher.tick()
        self.assertEqual(self.header()["holder"], "")
        self.assertEqual(len(sessions.every()), 1)
        restarted = elios.Elios()
        self.assertIn("alpha/A-1", restarted.state["recovering"])
        restarted.tick()
        self.assertEqual(len(sessions.every()), 2, "the first death still gets its retry")
        self.assertEqual(len(self.notes("crash")), 1)
        self.wait_children()
        with mock.patch.object(elios.Elios, "after_death", side_effect=RuntimeError("killed")):
            restarted.tick()
        self.assertEqual(self.header()["next"], "coder")
        again = elios.Elios()
        again.tick()
        header = self.header()
        self.assertEqual((header["next"], header["holder"]), ("human", ""))
        self.assertIn("cayó dos veces", header["reason"])
        self.assertEqual((len(sessions.every()), len(self.notes("crash"))), (2, 2))
        self.assertEqual(again.state["recovering"], {})
        again.tick()
        self.assertEqual(len(sessions.every()), 2)

    def test_launches_and_notices_leave_alert_notes_and_alerts_lists_them(self):
        elios.Elios().tick()
        self.approve()
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        notes = self.notes("alert")
        self.assertEqual(len(notes), 1)
        self.assertRegex(notes[0][2], r"^lancé a coder con fake en el turno \d+$")
        self.assertNotIn("lancé a coder", self.ok(self.alpha, "alerts", "--failures"))
        self.assertIn("launched coder", self.told()[0])
        watcher.tick()
        for _ in range(3):
            self.wait_children()
            watcher.tick()
        self.assertEqual(self.header()["verdict"], "PASSED")
        listing = self.ok(self.alpha, "alerts")
        self.assertIn("avisarte", listing)
        self.assertIn("alpha/A-1", listing)

    def test_a_long_turn_keeps_its_lease_while_its_process_runs(self):
        self.approve("slow:m1")
        watcher = elios.Elios()
        watcher.tick()
        holder = self.header()["holder"]
        self.age(holder)
        self.assertEqual(sessions.holder_alive(self.header()), "")
        elios.Elios().tick()
        self.assertEqual(sessions.holder_alive(self.header()), holder)
        self.assertEqual(len(sessions.every()), 1)
        self.assertEqual([line for line in self.told() if "launched" not in line], [])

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
        self.opened(self.alpha, "A-2", "--new-worktree")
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

    def test_manual_turn_is_a_notice_once_per_turn(self):
        self.approve("ide:gemini-3")
        watcher = elios.Elios()
        watcher.tick()
        watcher.tick()
        self.assertEqual(len(self.told()), 1)
        self.assertIn("alpha/A-1: le toca a coder (ide)", self.told()[0])
        self.assertIn("join alpha/A-1 --role coder --agent ide --model gemini-3", self.told()[0])
        self.assertNotIn("falló", self.notes("alert")[0][2])
        self.assertIn("le toca a coder (ide)", self.ok(self.alpha, "alerts"))
        header, history = store.read("alpha", "A-1")
        header["approval"] = "new-approval"
        store.write("alpha", "A-1", header, history)
        elios.Elios().tick()
        self.assertEqual(len(self.told()), 1)
        header, history = store.read("alpha", "A-1")
        header["turn"] = "1"
        store.write("alpha", "A-1", header, history)
        watcher.tick()
        self.assertEqual(len(self.told()), 2)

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
        elios.Elios().tick()
        self.assertEqual(self.told(), [], "an agent turn that was already pending at the start is old")
        self.opened(self.alpha, "A-2", "--new-worktree")
        watcher = elios.Elios()
        watcher.tick()
        self.approve(item="A-2")
        watcher.tick()
        watcher.tick()
        self.assertEqual(sessions.every(), [])
        self.assertEqual(self.told(), ["alpha/A-2: coder turn\tfake:m1 is up; launch it with: pantheon dispatch alpha/A-2"])
        self.assertIn("nothing to launch", self.ok(self.alpha, "elios", "--dry-run"))
        coder = self.join(self.alpha, "coder", "A-1", model="m1")
        self.ok(self.alpha, "post", "A-1", "--session", coder, "--next", "human", "-m", description("which one?"))
        watcher.tick()
        self.assertEqual(self.told()[1], "alpha/A-1: your turn\tescalated · turn 1")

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
        self.opened(self.alpha, "A-0", "--new-worktree")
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

    def test_an_agent_out_of_balance_is_marked_hands_the_turn_over_and_keeps_the_retry(self):
        self.opened(self.alpha, "A-2", "--new-worktree")
        self.approve("broke:m1")
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        watcher.tick()
        entry = agents.unavailable()["broke"]
        self.assertIn("exceeded your current quota", entry["cause"])
        self.assertTrue(entry["until"], "the warning said when it frees up")
        self.assertEqual(entry["model"], "m1")
        header = self.header()
        self.assertEqual((header["next"], header["holder"]), ("human", ""))
        self.assertIn("sin saldo o cuota", header["reason"])
        last = sessions.every()[0]["history"][-1]
        self.assertEqual(last["outcome"], "sin saldo o cuota")
        report = self.notes("crash")[0][2]
        self.assertIn("resultado: sin saldo o cuota", report)
        self.assertNotIn("resultado: cayó", report)
        self.assertIn("exceeded your current quota", report)
        self.assertEqual((len(sessions.every()), watcher.state["retried"]), (1, {}))
        self.assertTrue([a for a in self.notes("alert") if "no disponible" in a[2]])
        self.assertEqual(len(self.told()), 2, "the launch and the warning")
        self.assertIn(os.path.join(self.home, "agents-state.json"), [agents.state_path()])
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.config), "agents-state.json")))

        self.approve("broke:m1", item="A-2")
        watcher.tick()
        watcher.tick()
        self.assertEqual([r["item"] for r in sessions.every()], ["A-1"], "nothing is launched to it")
        self.assertEqual(len(self.notes("alert", "A-2")), 1, "the wait is told once")
        self.assertEqual(len(self.told()), 3)
        self.assertIn("is unavailable", self.cli(self.alpha, "dispatch", "A-2").stderr)
        self.assertEqual(self.header("A-2")["next"], "coder")

    def test_an_agent_comes_back_when_another_session_of_it_ends_well(self):
        self.approve("fake:m1")
        past = sessions.utcnow() - datetime.timedelta(minutes=5)
        agents.mark_unavailable("fake", "Insufficient balance", "", "m1", now=past)
        agents.update_unavailable("fake", checked=agents.stamp())
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual(sessions.every(), [])
        self.assertEqual(len(self.notes("alert")), 1)
        good = sessions.create("fake", "reviewer", repo="alpha", item="A-9", mode="headless")
        sessions.save({**good, "state": "finished", "ended": sessions.stamp()})
        watcher.tick()
        self.wait_children()
        self.assertNotIn("fake", agents.unavailable())
        self.assertEqual(len(sessions.every()), 2, "the turn that waited was launched")
        self.assertIn("volvió", self.notes("alert")[1][2])
        self.assertIn("fake is available", " ".join(self.told()))

    def test_a_probe_brings_an_agent_back_only_when_it_answers(self):
        flag, count = os.path.join(self.tmp.name, "flaky.flag"), os.path.join(self.tmp.name, "flaky.count")
        with open(flag, "w", encoding="utf-8"):
            pass
        self.approve("flaky:m1")
        long_ago = sessions.utcnow() - datetime.timedelta(hours=1)
        agents.mark_unavailable("flaky", "Insufficient balance", "", "m1", now=long_ago)

        def probes():
            try:
                with open(count, encoding="utf-8") as source:
                    return len(source.read().split())
            except FileNotFoundError:
                return 0

        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual(probes(), 1)
        self.assertIn("flaky", agents.unavailable())
        entry = agents.unavailable()["flaky"]
        self.assertIn("Insufficient balance", entry["cause"], "the quota cause is kept")
        self.assertEqual(entry["until"], "", "the warning named no release time")
        self.assertFalse(entry.get("probe_error"), "a quota warning is not a broken launch")
        watcher.tick()
        self.assertEqual(probes(), 1, "the next probe waits for the recheck interval")
        self.assertEqual(sessions.every(), [])
        self.assertEqual(len(self.notes("alert")), 1)
        os.remove(flag)
        agents.update_unavailable("flaky", checked=agents.stamp(long_ago))
        watcher.tick()
        self.wait_children()
        self.assertEqual(probes(), 3, "the probe, then the launched turn")
        self.assertNotIn("flaky", agents.unavailable())
        self.assertEqual(len(sessions.every()), 1)

    def test_a_launch_that_fails_for_another_reason_is_told_once_per_error(self):
        flag = os.path.join(self.tmp.name, "busted.flag")
        with open(flag, "w", encoding="utf-8"):
            pass
        self.approve("busted:m1")
        long_ago = sessions.utcnow() - datetime.timedelta(hours=1)
        agents.mark_unavailable("busted", "Insufficient balance", "", "m1", now=long_ago)
        watcher = elios.Elios()
        watcher.tick()
        entry = agents.unavailable()["busted"]
        self.assertIn("unknown configuration field commit_attribution", entry["probe_error"])
        self.assertEqual(entry["until"], "", "a broken launch names no release time")
        self.assertIn("no es saldo ni cuota", entry["cause"])
        broken = [line for line in self.told() if line.startswith("agent busted is broken")]
        self.assertEqual(len(broken), 1, "the broken launch is told once")
        self.assertIn("no es saldo ni cuota", broken[0])
        self.assertEqual(len(self.notes("alert")), 1, "the wait on A-1, not the broken launch")

        agents.update_unavailable("busted", checked=agents.stamp(long_ago))
        watcher.tick()
        told = [line for line in self.told() if line.startswith("agent busted is broken")]
        self.assertEqual(len(told), 1, "the same error is not told again")
        self.assertEqual(len(self.notes("alert")), 1)

        agents.update_unavailable("busted", checked=agents.stamp(long_ago), probe_error="otro error")
        watcher.tick()
        told = [line for line in self.told() if line.startswith("agent busted is broken")]
        self.assertEqual(len(told), 2, "a distinct error is told")
        self.assertEqual(len(self.notes("alert")), 2)
        self.assertIn("no es saldo ni cuota", " ".join(told))

        os.remove(flag)
        agents.update_unavailable("busted", checked=agents.stamp(long_ago))
        watcher.tick()
        self.wait_children()
        self.assertNotIn("busted", agents.unavailable(), "it answers and is available again")
        self.assertIn("busted is available", " ".join(self.told()))

    def test_the_probe_runs_inside_a_git_repo_so_an_agent_that_needs_one_answers(self):
        long_ago = sessions.utcnow() - datetime.timedelta(hours=1)
        agents.mark_unavailable("picky", "Insufficient balance", "", "m1", now=long_ago)
        watcher = elios.Elios()
        watcher.tick()
        self.assertNotIn("picky", agents.unavailable(), "the probe directory is a repo, so the agent starts")

    def test_the_release_time_of_a_warning_is_read_and_waited_for(self):
        now = datetime.datetime(2026, 12, 3, 12, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(agents.release_time("Claude AI usage limit reached|1796299200", now), "2026-12-03T12:00:00Z")
        self.assertEqual(agents.release_time("quota hit, try again in 2 hours", now), "2026-12-03T14:00:00Z")
        self.assertEqual(agents.release_time("resets 2026-12-04T01:30:00Z", now), "2026-12-04T01:30:00Z")
        self.assertEqual(agents.release_time("nothing here", now), "")
        local = now.astimezone()
        utc = datetime.timezone.utc
        self.assertEqual(
            agents.release_time("You've hit your usage limit. try again at Dec 10th, 2026 9:10 AM", now),
            agents.stamp(local.replace(year=2026, month=12, day=10, hour=9, minute=10, second=0, microsecond=0).astimezone(utc)),
            "the dated warning is read in the local time, like the clock-only one",
        )
        self.assertEqual(
            agents.release_time("try again at Dec 10th, 2026 9:10 PM", now),
            agents.stamp(local.replace(year=2026, month=12, day=10, hour=21, minute=10, second=0, microsecond=0).astimezone(utc)),
        )
        entry = {"since": "2026-12-03T10:00:00Z", "until": "2026-12-03T14:00:00Z", "checked": "2026-12-03T10:00:00Z"}
        self.assertFalse(agents.probe_due(entry, 30, now))
        self.assertTrue(agents.probe_due(entry, 30, now + datetime.timedelta(hours=3)))
        open_ended = {"since": "2026-12-03T10:00:00Z", "until": "", "checked": "2026-12-03T11:45:00Z"}
        self.assertFalse(agents.probe_due(open_ended, 30, now))
        self.assertTrue(agents.probe_due(open_ended, 30, now + datetime.timedelta(minutes=20)))

    def test_relative_release_time_sums_duration_units(self):
        now = datetime.datetime(2026, 12, 3, 12, 0, tzinfo=datetime.timezone.utc)
        cases = {
            "try again in 1 hour 30 minutes": "2026-12-03T13:30:00Z",
            "try again in 1 hour and 30 minutes": "2026-12-03T13:30:00Z",
            "try again in 1h30m": "2026-12-03T13:30:00Z",
            "retry in 2 days": "2026-12-05T12:00:00Z",
            "resets in 45 seconds": "2026-12-03T12:00:45Z",
            "available again in 1 day 2 hours 3 minutes 4 seconds": "2026-12-04T14:03:04Z",
            "try again in 2h 5min": "2026-12-03T14:05:00Z",
            "try again in unknown": "",
        }
        for warning, expected in cases.items():
            with self.subTest(warning=warning):
                self.assertEqual(agents.release_time(warning, now), expected)
        local = now.astimezone().replace(hour=23, minute=24, second=0, microsecond=0)
        if local <= now.astimezone():
            local += datetime.timedelta(days=1)
        self.assertEqual(agents.release_time("try again at 11:24 PM", now), agents.stamp(local.astimezone(datetime.timezone.utc)))

    def test_the_dated_release_time_is_local_and_stamped_in_utc(self):
        now = datetime.datetime(2026, 12, 3, 18, 0, tzinfo=datetime.timezone.utc)
        saved = os.environ.get("TZ")
        os.environ["TZ"] = "<-06>6"
        time.tzset()
        try:
            self.assertEqual(
                agents.release_time("try again at Dec 10th, 2026 9:10 AM.", now),
                "2026-12-10T15:10:00Z",
                "9:10 at -06:00 is 15:10 UTC, not 9:10 UTC",
            )
            self.assertEqual(
                agents.release_time("try again at Dec 10th, 2026 9:10 PM.", now),
                "2026-12-11T03:10:00Z",
            )
            self.assertEqual(agents.release_time("try again at 3:30 PM", now), "2026-12-03T21:30:00Z")
        finally:
            if saved is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = saved
            time.tzset()

    def test_every_agent_has_its_billing_warnings_and_ordinary_failures_are_not_billing(self):
        samples = {
            "claude": "5-hour limit reached ∙ resets 3pm",
            "codex": "You've hit your usage limit. Try again in 3 hours.",
            "gentle": "Error: Insufficient Balance",
            "opencode": "AI_APICallError: insufficient_quota",
            "antigravity": "Your credit balance is too low to access the API",
        }
        for agent, line in samples.items():
            found = agents.detect_billing(agent, f"working\n{line}\nbye")
            self.assertTrue(found, agent)
            self.assertEqual(found[0], line)
        self.assertIsNone(agents.detect_billing("claude", "Traceback: KeyError 'x'\nconnection reset"))

    def test_claude_stream_quota_is_unavailable_without_retry(self):
        event = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1796679600}}
        for status in ("allowed", "allowed_warning"):
            self.assertIsNone(agents.detect_billing("claude", json.dumps({**event, "rate_limit_info": {"status": status}})))
        script = "print(" + repr(json.dumps(event)) + "); raise SystemExit(1)"
        script = script.replace("{", "{{").replace("}", "}}")
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(f'\n[agents.claude]\nlaunch = [{json.dumps(sys.executable)}, "-I", "-c", {json.dumps(script)}]\n')
        self.approve("claude:m1")
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        watcher.tick()
        self.assertEqual(agents.unavailable()["claude"]["until"], "2026-12-07T21:40:00Z")
        self.assertEqual(watcher.state["retried"], {})
        self.assertEqual(len(sessions.every()), 1)

    def test_stale_waiting_is_removed_for_human_and_revoked_turns(self):
        self.opened(self.alpha, "A-2", "--new-worktree")
        self.approve(item="A-1")
        self.approve(item="A-2")
        agents.mark_unavailable("fake", "quota", "", "m1")
        agents.update_unavailable("fake", checked=agents.stamp())
        watcher = elios.Elios()
        watcher.tick()
        for item in ("A-1", "A-2"):
            header, history = store.read("alpha", item)
            store.write("alpha", item, {**header, **({"next": "human"} if item == "A-1" else {"approved": ""})}, history)
        watcher.tick()
        self.assertEqual(watcher.state["waiting"], {})

    def test_launch_cap_drains_waiting_in_order(self):
        for item in ("A-2", "A-3"):
            self.opened(self.alpha, item, "--new-worktree")
        for item in ("A-1", "A-2", "A-3"):
            self.approve("slow:m1", item=item)
        watcher = elios.Elios()
        watcher.tick()
        self.assertEqual({r["item"] for r in sessions.every()}, {"A-1", "A-2"})
        self.assertEqual(sum(sessions.running(r) for r in sessions.every()), 2)
        first = next(r for r in sessions.every() if r["item"] == "A-1")
        header, history = store.read("alpha", "A-1")
        store.write("alpha", "A-1", {**header, "next": "human", "holder": ""}, history)
        sessions.stop_group(first["pid"], grace=0.2)
        watcher.tick()
        self.assertEqual(len(sessions.every()), 3)
        self.assertEqual({r["item"] for r in sessions.every()}, {"A-1", "A-2", "A-3"})

    def test_alerts_failures_filters_neutral_launches_in_json(self):
        self.approve("crash:m1")
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        watcher.tick()
        result = json.loads(self.ok(self.alpha, "alerts", "--failures", "--json"))
        self.assertTrue(result["alerts"])
        self.assertTrue(all(row["text"].startswith("falló ") for row in result["alerts"]))

    def test_recovery_does_not_announce_revoked_turns(self):
        self.approve()
        agents.mark_unavailable("fake", "quota", "", "m1")
        agents.update_unavailable("fake", checked=agents.stamp())
        watcher = elios.Elios()
        watcher.tick()
        header, history = store.read("alpha", "A-1")
        store.write("alpha", "A-1", {**header, "approved": ""}, history)
        good = sessions.create("fake", "reviewer", repo="alpha", item="A-9", mode="headless")
        sessions.save({**good, "state": "finished", "ended": sessions.stamp(sessions.utcnow() + datetime.timedelta(seconds=1))})
        watcher.tick()
        self.assertFalse(any("relanz" in note[2] for note in self.notes("alert")))

    def test_a_tick_closes_the_session_and_captures_the_tokens_without_anyone_reading_it(self):
        fixture = os.path.join(HERE, "fixtures", "usage", "codex-first.jsonl")
        patched = mock.patch.dict(os.environ, {"FAKE_USAGE": fixture})
        patched.start()
        self.addCleanup(patched.stop)
        self.approve()
        watcher = elios.Elios()
        watcher.tick()
        self.wait_children()
        coder = sessions.every()[0]["id"]
        self.assertEqual(sessions.load(coder)["state"], "active")
        self.assertNotIn("## usage ·", store.read("alpha", "A-1")[1])
        watcher.tick()
        record = sessions.load(coder)
        self.assertEqual((record["state"], len(record["usage"])), ("finished", 1))
        self.assertIn("## usage ·", store.read("alpha", "A-1")[1])

    def test_install_writes_the_unit_with_the_path_and_enables_it(self):
        calls = []

        def systemctl(*args):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        config = os.path.join(self.tmp.name, "xdg")
        env = {"XDG_CONFIG_HOME": config, "PATH": "/opt/agents/bin:/usr/bin"}
        with mock.patch.dict(os.environ, env), mock.patch.object(elios, "systemctl", systemctl):
            lines = elios.install()
        unit = os.path.join(config, "systemd", "user", "pantheon-elios.service")
        with open(unit, encoding="utf-8") as source:
            text = source.read()
        self.assertIn('Environment="PATH=/opt/agents/bin:/usr/bin"', text)
        self.assertRegex(text, r"(?m)^ExecStart=/usr/bin/env python3 -I \S+pantheon\.py elios$")
        self.assertNotIn("@", text)
        self.assertEqual(calls, [("daemon-reload",), ("enable", "--now", "pantheon-elios")])
        self.assertEqual(lines[0], f"wrote {unit}")
        refuses = lambda *args: subprocess.CompletedProcess(args, 1, "", "no bus")
        with mock.patch.dict(os.environ, env), mock.patch.object(elios, "systemctl", refuses):
            with self.assertRaises(ValueError) as caught:
                elios.install()
        self.assertIn("no bus", str(caught.exception))
        self.assertIn(unit, str(caught.exception))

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
