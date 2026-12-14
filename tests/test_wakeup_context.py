"""Wakeup and headless context for a plan step."""

import contextlib
import io
import unittest
from unittest import mock

from pantheon import board, cli, dispatch, store
from test_orchestrator import TOY


class WakeupContext(unittest.TestCase):
    def setUp(self):
        self.plan = board.new_plan("P", "toy", "Plan", 3)
        self.plan.update(plan_version="1", approved_version="1")
        self.item = board.new_item("S", "toy", "Step", 3, plan="P", step="1", plan_version="1")
        self.history = "\n## note · human · 2026-01-01T00:00:00Z\n\nTask instruction\n"

    def wake(self, header, history, plan=TOY):
        output = io.StringIO()
        with mock.patch.object(store, "read", return_value=(self.plan, "")), mock.patch.object(store, "read_plan", return_value=plan), contextlib.redirect_stdout(output):
            cli.print_item("toy", header, history, "coder")
        return output.getvalue()

    def test_step_and_plan_context_and_updated_plan(self):
        result = self.wake(self.item, self.history)
        self.assertIn("first brick", result)
        self.assertNotIn("Builds on the base", result)
        self.assertIn("show toy/S", result)
        self.assertIn("Builds on the base", self.wake(self.plan, self.history))
        self.assertIn("changed brick", self.wake(self.item, self.history, TOY.replace("first brick", "changed brick")))

    def test_delta_includes_prior_instruction_and_latest_turn_once(self):
        history = self.history + "\n## turn 1 · coder · 2026-01-01T00:00:01Z\n\nOld coder\n"
        history += "\n## note · human · 2026-01-01T00:00:02Z\n\nNew decision\n"
        history += "\n## turn 2 · reviewer · 2026-01-01T00:00:03Z\n\nFinding F1\n"
        history += "\n## note · orchestrator · 2026-01-01T00:00:04Z\n\nNew instruction\n"
        result = self.wake(self.item, history)
        for text in ("New decision", "Finding F1", "New instruction"):
            self.assertEqual(result.count(text), 1)
        self.assertNotIn("Old coder", result)
        self.assertEqual(self.wake(self.item, self.history).count("Task instruction"), 1)

    def test_prompt_omits_plan_and_notes_available_in_brief(self):
        records = {"P": (self.plan, ""), "S": (self.item, self.history)}
        with mock.patch.object(store, "read", side_effect=lambda slug, name: records[name]), mock.patch.object(store, "read_plan", return_value=TOY):
            prompt = dispatch.prompt("toy", "S", "coder", "s-test", self.item, False)
            self.assertNotIn("first brick", prompt)
            self.assertNotIn("Task instruction", prompt)
            self.assertIn("show toy/S --brief", prompt)
            self.assertIn("Task instruction", board.brief_history(self.history))
            self.assertIn("first brick", cli.plan_context("toy", self.item, brief=True))
