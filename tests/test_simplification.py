"""Step 7: bounded docs and deterministic payload estimates, no model calls."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import measure_prompts
from pantheon import cli, dashboard


class Simplification(unittest.TestCase):
    def test_measurement_is_repeatable_and_reports_estimates_not_usage(self):
        first = measure_prompts.measure()
        self.assertEqual(first, measure_prompts.measure())
        self.assertEqual(first["provider_tokens"], "NOT MEASURED")
        with open(os.path.join(HERE, "fixtures", "prompt-before.json"), encoding="utf-8") as source:
            before = json.load(source)
        for role, payloads in first["roles"].items():
            for name, value in payloads.items():
                self.assertEqual(value["estimated_tokens"], (value["characters"] + 3) // 4)
            design_allowance = {"coder": 200, "reviewer": 250, "qa": 300}.get(role, 0)
            self.assertLess(payloads["contract"]["characters"], before["roles"][role]["contract"]["characters"] + design_allowance)
            self.assertGreaterEqual(payloads["launch"]["bytes"], payloads["launch"]["characters"])
            self.assertEqual(payloads["launch_plus_brief"]["characters"], payloads["launch"]["characters"] + payloads["brief"]["characters"])
        self.assertIsNone(first["cache_read_rate"])

    def test_interactive_skill_is_less_than_half_the_baseline(self):
        with open(os.path.join(HERE, "..", "SKILL.md"), encoding="utf-8") as source:
            self.assertLess(len(source.read().split()), 2386 / 2)

    def test_launched_contracts_have_one_finish_path_and_keep_role_limits(self):
        for role in ("planner", "coder", "reviewer", "qa", "orchestrator"):
            contract = cli.role_contract(role)
            self.assertIn("Publica y termina", contract)
            self.assertNotIn("en segundo plano", contract)
            self.assertIn("sin atribución a agentes", contract)
            self.assertIn("--next human", contract)
        self.assertIn("No edites ni ejecutes", cli.role_contract("reviewer"))
        self.assertIn("comandos y resultados reales", cli.role_contract("qa"))

    def test_shared_table_formatter_retains_padding_and_empty_rows(self):
        self.assertEqual(dashboard.table(("A", "BB"), [("long", "x")]), ["A     BB", "long  x"])
        self.assertEqual(dashboard.table(("A", "BB"), []), ["A  BB"])
