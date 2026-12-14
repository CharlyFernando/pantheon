"""Tests for PLAN-V02 step 6: the orchestrator's mandate and the visible delivery.

Run: python3 -I ~/.agents/skills/pantheon/tests/run.py
"""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from env import Env

from pantheon import board, dispatch, elios, orchestrator, plans, sessions, store

FAKE = os.path.join(HERE, "fake_agent.py")
NOTIFY = os.path.join(HERE, "fake_notify.py")
TOY = """# Toy

## Steps

1. **Base.** The first brick. Dificultad: baja. Depende de: nada.
2. **Middle.** Builds on the base. Dificultad: media. Depende de: 1.
3. **Top.** Uses both. Dificultad: alta. Depende de: 1, 2.
"""
RULE = "baja=fake:low media=fake:mid alta=fake:high checkers=fake:low,fake:check"
IDENTITY = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}
USAGE = {"type": "result", "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 1}}


class Rules(unittest.TestCase):
    def test_steps_keep_their_difficulty(self):
        steps = plans.parse_steps(TOY + "4. **Loose.** No level. Depende de: 3.\n5. Big. Difficulty: very high.\n")
        self.assertEqual(steps[1], ("Base", ()), "a step still compares as (title, needs)")
        self.assertEqual([steps[n].difficulty for n in steps], ["baja", "media", "alta", "", "muy-alta"])
        self.assertEqual(plans.format_difficulties(steps), "1=baja 2=media 3=alta 5=muy-alta")
        self.assertEqual(plans.read_difficulties("1=baja 3=muy-alta"), {1: "baja", 3: "muy-alta"})
        self.assertIn("Builds on the base", plans.step_text(TOY, 2))

    def test_the_rule_picks_the_coder_by_level_and_a_checker_that_is_not_the_coder(self):
        rule = orchestrator.parse_rule(RULE)
        flow = ("coder", "reviewer", "qa")
        self.assertEqual(orchestrator.cast_for(rule, flow, "baja", "baja")["reviewer"], ("fake", "check"))
        self.assertEqual(orchestrator.cast_for(rule, flow, "media", "media")["qa"], ("fake", "low"))
        climbed = orchestrator.cast_for(rule, flow, "baja", "media")
        self.assertEqual(climbed["coder"], ("fake", "mid"))
        self.assertEqual(climbed["reviewer"], ("fake", "check"), "the coder of every level it went through is excluded")
        self.assertEqual(orchestrator.level_above(rule, "alta"), None)
        self.assertEqual(orchestrator.parse_rule(orchestrator.format_rule(rule)), rule)
        for bad in ("baja=fake", "enorme=fake:x checkers=fake:y", "baja=fake:x", "checkers=fake:y"):
            with self.assertRaises(ValueError):
                orchestrator.parse_rule(bad)
        with self.assertRaisesRegex(ValueError, "every checker"):
            orchestrator.cast_for(orchestrator.parse_rule("baja=a:m1 checkers=b:m1"), flow, "baja", "baja")

    def test_operational_hand_overs_go_to_the_operator_and_the_human_keeps_decisions(self):
        header = board.new_item("X", "r", "t", 1, branch="b", worktree="/w")
        header, history = board.apply_post(header, "", "coder", None, "c", operator="orchestrator")
        review = {"model": "m2", "operator": "orchestrator"}
        limit, _ = board.apply_post(header, history, "reviewer", None, "r", verdict="CHANGES_REQUESTED", findings=["a"], **review)
        self.assertEqual((limit["next"], limit["reason"], limit["resume_role"]), ("orchestrator", "round limit reached", "coder"))
        decision, _ = board.apply_post(header, history, "reviewer", None, "r", verdict="NEEDS_DECISION", **review)
        self.assertEqual(decision["next"], "human")
        escalated, _ = board.apply_post(header, history, "reviewer", "human", "r", **review)
        self.assertEqual(escalated["next"], "human")
        helped, _ = board.apply_post(header, history, "reviewer", "orchestrator", "r", **review)
        self.assertEqual((helped["next"], helped["reason"], helped["resume_role"]), ("orchestrator", "escalated", "reviewer"))
        with self.assertRaises(ValueError):
            board.apply_post(header, history, "reviewer", "orchestrator", "r", model="m2")
        with self.assertRaises(ValueError):
            board.apply_post(limit, history, "orchestrator", "qa", "back")
        back, _ = board.apply_post(limit, history, "orchestrator", None, "back")
        self.assertEqual((back["next"], back.get("resume_role")), ("coder", None))

    def test_notes_between_turns_leave_out_keyed_and_approval_notes(self):
        header = board.new_item("X", "r", "t", 3)
        history = ""
        header, history = board.apply_note(header, history, "human", "old task")
        header, history = board.apply_post(header, history, "coder", None, "done")
        header, history = board.apply_note(header, history, "human", "Approved for dispatch. Cast: x")
        header, history = board.apply_note(header, history, "orchestrator", "falló algo", agent="fake", key="alert")
        header, history = board.apply_note(header, history, "elios", "informe", key="crash")
        header, history = board.apply_note(header, history, "orchestrator", "## Haz esto\nusa X", agent="fake", session_id="s-1")
        header, history = board.apply_note(header, history, "reviewer", "not an instruction")
        notes = board.notes_since(history, "coder")
        self.assertEqual(len(notes), 1)
        self.assertIn("usa X", notes[0])
        self.assertEqual(len(board.notes_since(history, "qa")), 2, "a role with no turn yet gets every instruction")
        self.assertTrue(board.has_description(header, history))
        self.assertFalse(board.has_description(header, "\n# X\n\n## note · human · 2026-01-01T00:00:00Z\n\nApproved for dispatch. x\n"))

    def test_resumed_role_receives_human_post_correction(self):
        history = "\n## turn 1 · coder@codex [s-a] → human · 2026-01-01T00:00:00Z\n\nDone\n"
        history += "\n## turn 2 · human → coder · 2026-01-01T00:01:00Z\n\nCorrect this instruction.\n"
        self.assertIn("Correct this instruction.", board.notes_since(history, "coder")[0])
        history += "\n## note · human · 2026-01-01T00:02:00Z\n\nKeep this correction too.\n"
        brief = board.brief_history(history)
        self.assertIn("Correct this instruction.", brief)
        self.assertIn("Keep this correction too.", brief)


class Mandate(Env):
    def setUp(self):
        super().setUp()
        self.notices = os.path.join(self.tmp.name, "notices.txt")
        self.record = os.path.join(self.tmp.name, "record.txt")
        self.usage = os.path.join(self.tmp.name, "usage.jsonl")
        with open(self.usage, "w", encoding="utf-8") as target:
            target.write(json.dumps(USAGE) + "\n")
        extra = {"FAKE_RECORD": self.record, "FAKE_USAGE": self.usage, **IDENTITY}
        self.env.update(extra)
        patched = mock.patch.dict(os.environ, extra)
        patched.start()
        self.addCleanup(patched.stop)
        quiet = mock.patch.object(elios, "log", lambda text: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        python = f'"{sys.executable}", "-I"'
        fake = f'[{python}, "{FAKE}"'
        command = json.dumps([sys.executable, "-I", NOTIFY, self.notices, "{title}", "{body}"])
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(
                f"""
[worktrees]
path = "{self.tmp.name}/wt/{{repo}}/{{item}}"

[agents.fake]
launch = {fake}, "launch", "{{session}}", "--model", "{{model}}", "{{prompt}}"]
resume = {fake}, "resume", "{{session}}", "--model", "{{model}}", "{{prompt}}"]

[agents.crash]
launch = [{python}, "-c", "raise SystemExit(1)", "{{model}}"]

[elios]
notify = {command}
"""
            )
        self.addCleanup(self.stop_agents)

    def stop_agents(self):
        for process in dispatch.children:
            process.kill()
            process.wait()
        dispatch.children.clear()
        for record in sessions.every():
            if record.get("pid"):
                sessions.stop_group(record["pid"], grace=0.2)

    def wait_children(self):
        for process in list(dispatch.children):
            process.wait(timeout=15)

    def mandate_plan(self, text=TOY, rule=RULE):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        path = os.path.join(self.tmp.name, "plan.md")
        with open(path, "w", encoding="utf-8") as target:
            target.write(text)
        self.ok(self.alpha, "plan", "P", "--role", "human", "--file", path)
        self.ok(self.alpha, "approve", "P", "--orchestrator", "fake:orch", "--cast-rule", rule)
        return self.join(self.alpha, "orchestrator", agent="fake", model="orch")

    def open_step(self, session, step, *extra):
        item = f"S-{step}"
        self.ok(self.alpha, "init", item, "--plan", "P", "--step", str(step), "--session", session, *extra)
        self.ok(self.alpha, "approve", item, "--session", session)
        return item

    def header(self, item):
        return store.read("alpha", item)[0]

    def alerts(self, item):
        return [text for _, _, text in board.keyed_notes(store.read("alpha", item)[1], "alert")]

    def runs(self):
        with open(self.record, encoding="utf-8") as source:
            return [line.split() for line in source]

    def extras(self):
        with open(self.record + ".extra", encoding="utf-8") as source:
            return [json.loads(line) for line in source]

    def ticks(self, watcher, count):
        for _ in range(count):
            watcher.tick()
            self.wait_children()
        watcher.tick()


class Approval(Mandate):
    def test_a_plan_is_approved_with_a_mandate_and_the_rule_must_cover_every_step(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        path = os.path.join(self.tmp.name, "plan.md")
        with open(path, "w", encoding="utf-8") as target:
            target.write(TOY.replace(" Dificultad: media.", ""))
        self.ok(self.alpha, "plan", "P", "--role", "human", "--file", path)
        missing = self.cli(self.alpha, "approve", "P", "--orchestrator", "fake:orch", "--cast-rule", RULE)
        self.assertIn("step 2 has no Dificultad", missing.stderr)
        with open(path, "w", encoding="utf-8") as target:
            target.write(TOY)
        self.ok(self.alpha, "plan", "P", "--role", "human", "--file", path)
        uncovered = self.cli(self.alpha, "approve", "P", "--orchestrator", "fake:orch", "--cast-rule", "baja=fake:low checkers=fake:check")
        self.assertIn("no coder for media", uncovered.stderr)
        self.assertIn("explicit model", self.cli(self.alpha, "approve", "P", "--orchestrator", "fake", "--cast-rule", RULE).stderr)
        self.assertFalse(board.plan_approved(self.header("P")))
        self.ok(self.alpha, "approve", "P", "--orchestrator", "fake:orch", "--cast-rule", RULE)
        header = self.header("P")
        self.assertTrue(board.plan_approved(header))
        self.assertEqual((header["orchestrator"], header["cast_rule"]), ("fake:orch", RULE))
        self.assertEqual(header["base"], store.git(self.alpha, "rev-parse", "HEAD"))
        self.assertEqual(header["difficulties"], "1=baja 2=media 3=alta")
        coder = self.join(self.alpha, "coder", agent="fake", model="x")
        refused = self.cli(self.alpha, "approve", "P", "--session", coder, "--orchestrator", "fake:orch", "--cast-rule", RULE)
        self.assertIn("the human's", refused.stderr)

    def test_approve_refuses_an_item_without_description(self):
        self.ok(self.alpha, "init", "A-1", "--new-worktree")
        cast = ("--cast", "coder=fake:m1", "--cast", "reviewer=fake:m2", "--cast", "qa=fake:m3")
        refused = self.cli(self.alpha, "approve", "A-1", *cast)
        self.assertIn("no description", refused.stderr)
        self.assertEqual(self.header("A-1").get("approved", ""), "")
        self.ok(self.alpha, "note", "A-1", "--role", "human", "-m", "Approved for dispatch. not a task")
        self.assertEqual(self.cli(self.alpha, "approve", "A-1", *cast).returncode, 1, "an approval note is no task")
        self.ok(self.alpha, "note", "A-1", "--role", "human", "-m", "La tarea: cambiar X.")
        self.ok(self.alpha, "approve", "A-1", *cast)

    def test_the_orchestrator_approves_with_the_rule_and_a_cast_outside_it_is_refused(self):
        session = self.mandate_plan()
        self.ok(self.alpha, "init", "S-1", "--plan", "P", "--step", "1", "--session", session)
        header, history = store.read("alpha", "S-1")
        self.assertEqual((header["title"], header["difficulty"], header["branch"]), ("Base", "baja", "pantheon/s-1"))
        self.assertEqual(header["worktree"], os.path.join(self.tmp.name, "wt", "alpha", "S-1"))
        self.assertIn("The first brick", history, "the step's text is its description")
        outside = self.cli(self.alpha, "approve", "S-1", "--session", session, "--cast", "coder=fake:high")
        self.assertIn("outside", outside.stderr)
        self.assertEqual(self.header("S-1").get("approved", ""), "")
        stranger = self.join(self.alpha, "orchestrator", agent="fake", model="other")
        self.assertIn("names fake:orch", self.cli(self.alpha, "approve", "S-1", "--session", stranger).stderr)
        self.assertIn("names fake:orch", self.cli(self.alpha, "init", "S-2", "--plan", "P", "--step", "2", "--session", stranger).stderr)
        self.ok(self.alpha, "approve", "S-1", "--session", session, "--cast", "coder=fake:low", "--cast", "qa=fake:check")
        self.assertEqual(self.header("S-1")["cast"], "coder=fake:low reviewer=fake:check qa=fake:check")
        self.assertEqual(len(self.alerts("S-1")), 2, "opening and approving each leave an alert")
        self.assertIn("decidí abrirlo como S-1", self.alerts("S-1")[0])
        for flag in (("--ignore-needs",), ("--branch", "x"), ("--worktree", "/tmp"), ("--base", "HEAD"), ("--flow", "coder")):
            refused = self.cli(self.alpha, "init", "S-2", "--plan", "P", "--step", "2", "--session", session, *flag)
            self.assertIn("only the human", refused.stderr)
        self.assertFalse(os.path.exists(store.item_path("alpha", "S-2")))
        self.assertIn("names fake:orch", self.cli(self.alpha, "note", "S-1", "--session", stranger, "-m", "x").stderr)
        self.assertRegex(self.alerts("S-1")[1], r"^falló el paso 1 de P sin aprobar porque .*; decidí aprobarlo con el reparto de la regla .*; sigo$")
        self.assertIn("orchestrator", self.ok(self.alpha, "alerts", "S-1"))
        coder = self.join(self.alpha, "coder", agent="fake", model="x")
        self.assertEqual(self.cli(self.alpha, "init", "S-2", "--session", coder).returncode, 1)


class Steps(Mandate):
    def test_a_branch_collision_is_refused_without_leaving_anything(self):
        session = self.mandate_plan()
        subprocess.run(("git", "branch", "pantheon/s-1"), cwd=self.alpha, check=True)
        refused = self.cli(self.alpha, "init", "S-1", "--plan", "P", "--step", "1", "--session", session)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("already exists", refused.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "wt", "alpha", "S-1")))
        self.assertFalse(os.path.exists(store.item_path("alpha", "S-1")))
        self.assertEqual(len(store.git(self.alpha, "worktree", "list").splitlines()), 1)
        self.assertTrue(any("abrir el paso 1 como S-1" in text for text in self.alerts("P")), "the orchestrator hears about it")

    def test_a_merge_conflict_between_dependencies_is_refused_without_leaving_anything(self):
        session = self.mandate_plan()
        opened = [self.open_step(session, 1), "S-2"]
        self.ok(self.alpha, "init", "S-2", "--plan", "P", "--step", "2", "--ignore-needs")
        for step, item in enumerate(opened, start=1):
            worktree = self.header(item)["worktree"]
            with open(os.path.join(worktree, "same.txt"), "w", encoding="utf-8") as target:
                target.write(f"step {step}\n")
            subprocess.run(("git", "add", "same.txt"), cwd=worktree, check=True)
            subprocess.run(("git", "commit", "-q", "-m", f"step {step}"), cwd=worktree, check=True)
            with store.locked("alpha"):
                header, history = store.read("alpha", item)
                header.update(next="human", verdict="PASSED", reason="")
                store.write("alpha", item, header, history)
        refused = self.cli(self.alpha, "init", "S-3", "--plan", "P", "--step", "3", "--session", session)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("merging", refused.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "wt", "alpha", "S-3")))
        self.assertIsNone(store.git(self.alpha, "rev-parse", "--verify", "--quiet", "refs/heads/pantheon/s-3"))
        self.assertFalse(os.path.exists(store.item_path("alpha", "S-3")))
        self.assertEqual(len(store.git(self.alpha, "worktree", "list").splitlines()), 3)

    def test_a_toy_plan_runs_from_approval_to_three_passed_steps_without_the_human(self):
        session = self.mandate_plan()
        watcher = elios.Elios()
        for _ in range(30):
            inbox = self.cli(self.alpha, "inbox", "--session", session, "--timeout", "0.2", "--interval", "0.05")
            for line in inbox.stdout.splitlines():
                if line.startswith("steps ready to open: "):
                    for step in line.split(": ", 1)[1].split(", "):
                        self.open_step(session, int(step))
            watcher.tick()
            self.wait_children()
            if all(os.path.exists(store.item_path("alpha", f"S-{n}")) and plans.finished(self.header(f"S-{n}")) for n in (1, 2, 3)):
                break
        watcher.tick()
        for step in (1, 2, 3):
            header = self.header(f"S-{step}")
            self.assertEqual((header["next"], header["verdict"]), ("human", "PASSED"), step)
        models = {"S-1": "low", "S-2": "mid", "S-3": "high"}
        checkers = {"S-1": "check", "S-2": "low", "S-3": "low"}
        worktrees = {self.header(item)["worktree"]: item for item in models}
        for _, _, model, role, cwd in self.runs():
            item = worktrees[cwd]
            self.assertEqual(model, models[item] if role == "coder" else checkers[item], (item, role))
            if role != "coder":
                self.assertNotEqual(model, models[item])
        third = self.header("S-3")["worktree"]
        for dependency in ("S-1", "S-2"):
            commit = self.header(dependency)["commit"]
            check = subprocess.run(("git", "merge-base", "--is-ancestor", commit, "HEAD"), cwd=third)
            self.assertEqual(check.returncode, 0, f"the commit of {dependency} is in the worktree of S-3")
        for item in models:
            history = store.read("alpha", item)[1]
            self.assertNotRegex(history, r"(?m)^## (?:turn \d+|note) · human", "no human command in between")
        status = self.ok(self.alpha, "status", "P")
        self.assertIn("orchestrator: fake:orch", status)
        self.assertRegex(status, r"(?m)^3 +alta +S-3 +done +human +fake:high +fake:low +fake:low +1/3 +PASSED +\d+ +45$")
        self.assertRegex(status, r"(?m)^S-1 +coder +10 +5 +2 +1$")
        listing = self.ok(self.alpha, "list")
        self.assertNotIn("alpha/S-1", listing)
        self.assertIn("3 finished item(s) hidden", listing)
        self.assertIn("alpha/S-1", self.ok(self.alpha, "list", "--all"))
        self.ok(self.alpha, "post", "S-1", "--role", "human", "--mr", "12", "-m", "Delivered as PR 12.")
        self.ok(self.alpha, "note", "S-2", "--role", "human", "--key", "delivery", "-m", "merged by hand")
        everything = self.ok(self.alpha, "list", "--all")
        self.assertRegex(everything, r"alpha/S-1 .* !12 ")
        self.assertRegex(everything, r"alpha/S-2 .* delivery ")
        tested = self.ok(self.alpha, "batch", "P", "--session", session, "--run", "git log --oneline | wc -l")
        self.assertIn("Tanda OK", tested)
        batch = board.keyed_notes(store.read("alpha", "P")[1], "batch")
        self.assertEqual(len(batch), 1)
        self.assertIn("$ git log --oneline | wc -l", batch[0][2])
        self.assertIn("exit 0", batch[0][2])


class Actions(Mandate):
    def test_a_second_crash_goes_to_the_orchestrator_whose_note_reaches_the_next_launch_one_level_up(self):
        session = self.mandate_plan(rule="baja=crash:low media=fake:mid alta=fake:high checkers=fake:mid,fake:check")
        item = self.open_step(session, 1)
        watcher = elios.Elios()
        self.ticks(watcher, 3)
        header = self.header(item)
        self.assertEqual((header["next"], header["resume_role"]), ("orchestrator", "coder"))
        self.assertIn("cayó dos veces", header["reason"])
        self.assertTrue(any("pasar el turno al orquestador" in text for text in self.alerts(item)))
        self.assertIn(item, self.ok(self.alpha, "inbox", "--session", session, "--timeout", "1"))
        self.ok(self.alpha, "note", item, "--session", session, "-m", "Usa la función nueva de la base.")
        self.ok(self.alpha, "escalate", item, "--session", session)
        header = self.header(item)
        self.assertEqual((header["level"], header["next"]), ("media", "coder"))
        self.assertEqual(header["cast"], "coder=fake:mid reviewer=fake:check qa=fake:check")
        self.assertRegex(self.alerts(item)[-1], r"^falló el coder de baja porque .*; decidí subir al coder a media: .*; sigo$")
        self.ticks(watcher, 4)
        header = self.header(item)
        self.assertEqual((header["next"], header["verdict"]), ("human", "PASSED"))
        coders = {"low", "mid"}
        for _, _, model, role, _ in self.runs():
            if role != "coder":
                self.assertNotIn(model, coders, "no checker repeats a model of the coder")
        prompt = next(extra["prompt"] for extra in self.extras() if extra["role"] == "coder")
        self.assertNotIn("Usa la función nueva de la base.", prompt)
        self.assertIn("Usa la función nueva de la base.", self.ok(self.alpha, "show", item, "--brief"))
        self.assertNotIn("falló", prompt, "alert and crash notes stay out of the prompt")
        self.assertNotIn("Informe de caída", prompt)

    def test_the_top_level_of_the_rule_goes_to_the_human(self):
        session = self.mandate_plan(rule="baja=crash:low media=fake:mid alta=fake:mid checkers=fake:check")
        item = self.open_step(session, 1)
        with store.locked("alpha"):
            header, history = store.read("alpha", item)
            header.update(next="orchestrator", resume_role="coder", reason="falló", level="alta")
            store.write("alpha", item, header, history)
        refused = self.cli(self.alpha, "escalate", item, "--session", session)
        self.assertIn("top level", refused.stderr)
        self.assertEqual(self.header(item)["next"], "human")
        self.assertIn("pasar el turno al humano", self.alerts(item)[-1])

    def test_one_extra_round_per_step_and_the_second_goes_to_the_human(self):
        patched = mock.patch.dict(os.environ, {"FAKE_REVIEWER": "CHANGES_REQUESTED"})
        patched.start()
        self.addCleanup(patched.stop)
        session = self.mandate_plan()
        item = self.open_step(session, 1, "--max-rounds", "1")
        watcher = elios.Elios()
        self.ticks(watcher, 2)
        header = self.header(item)
        self.assertEqual((header["next"], header["reason"]), ("orchestrator", "round limit reached"))
        self.ok(self.alpha, "extra-round", item, "--session", session)
        header = self.header(item)
        self.assertEqual((header["next"], header["max_rounds"], header["extra_round"]), ("coder", "2", "1"))
        self.assertIn("decidí dar una ronda extra", self.alerts(item)[-1])
        self.ticks(watcher, 2)
        self.assertEqual(self.header(item)["next"], "orchestrator")
        refused = self.cli(self.alpha, "extra-round", item, "--session", session)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("only one extra round", refused.stderr)
        self.assertEqual(self.header(item)["next"], "human")
        self.assertRegex(self.alerts(item)[-1], r"^falló una segunda ronda extra porque solo hay una por paso; decidí rechazarla y pasar el turno al humano; sigo$")

    def test_relaunch_and_giving_a_turn_back_follow_the_mandate_and_leave_alerts(self):
        session = self.mandate_plan()
        item = self.open_step(session, 1)
        with store.locked("alpha"):
            header, history = store.read("alpha", item)
            header.update(next="orchestrator", resume_role="coder", reason="se colgó")
            store.write("alpha", item, header, history)
        approval = self.header(item)["approval"]
        self.ok(self.alpha, "relaunch", item, "--session", session)
        header = self.header(item)
        self.assertEqual((header["next"], header.get("resume_role", "")), ("coder", ""))
        self.assertNotEqual(header["approval"], approval, "a new attempt for Elios")
        self.assertRegex(self.alerts(item)[-1], r"^falló el turno de coder porque se colgó; decidí relanzar a coder con fake:low; sigo$")
        with store.locked("alpha"):
            header, history = store.read("alpha", item)
            header.update(next="orchestrator", resume_role="coder", reason="escalated")
            store.write("alpha", item, header, history)
        wrong = self.cli(self.alpha, "post", item, "--session", session, "--next", "qa", "-m", "go")
        self.assertIn("back to coder", wrong.stderr)
        self.ok(self.alpha, "post", item, "--session", session, "-m", "Vuelve a intentarlo con la base nueva.")
        self.assertEqual(self.header(item)["next"], "coder")
        self.assertIn("decidí devolver el turno a coder", self.alerts(item)[-1])
        coder = self.join(self.alpha, "coder", agent="fake", model="x")
        self.assertIn("orchestrator's mandate", self.cli(self.alpha, "relaunch", item, "--session", coder).stderr)


if __name__ == "__main__":
    unittest.main()
