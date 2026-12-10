"""`pantheon usage` and `[prices]`: grouping, cost per PASSED, cohorts and their partial cases.

Run: python3 -I tests/run.py test_usage_report.py
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from env import Env

from pantheon import board, prices, sessions, store, usage

FIELDS = ("input", "output", "cache_read", "cache_write")
USD = """[prices."claude:claude-sonnet-5-5"]
currency = "USD"
unit = "per_million_tokens"
input = 1.0
output = 2.0
cache_read = 0.5
cache_write = 1.0

[prices."claude:claude-opus-5-5"]
currency = "USD"
unit = "per_million_tokens"
input = 2.0
output = 4.0
cache_read = 1.0
cache_write = 2.0
"""


def entry(day, role="coder", agent="claude", model="claude-sonnet-5-5", attempt=1, source="transcript",
          coverage="complete", gaps=(), ttl=None, by_model=None, session="", **tokens):
    return {
        "schema": 1,
        "attempt": attempt,
        "turn": "2",
        "repo": "alpha",
        "item": "",
        "session": session,
        "role": role,
        "agent": agent,
        "model": model,
        "interval": {"start": f"{day}T10:00:00Z", "end": f"{day}T10:05:00Z"},
        "tokens": {field: tokens.get(field) for field in FIELDS},
        "thinking": tokens.get("thinking"),
        "requests": tokens.get("requests"),
        "cache_write_ttl": ttl or {},
        "by_model": by_model or {},
        "models": [model],
        "coverage": coverage,
        "gaps": list(gaps),
        "source": source,
    }


class UsageReport(Env):
    def configure(self, text):
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(text)

    def test_valid_prices_parse_with_ttl(self):
        self.configure(
            '[prices."claude:claude-sonnet-5-5"]\ncurrency = "USD"\ninput = 1\noutput = 2.5\n'
            'cache_write = 1\n[prices."claude:claude-sonnet-5-5".cache_write_ttl]\n"5m" = 2\n"1h" = 4\n'
        )
        parsed = prices.parse_prices()
        self.assertEqual(parsed["claude:claude-sonnet-5-5"]["currency"], "USD")
        self.assertEqual(parsed["claude:claude-sonnet-5-5"]["unit"], "per_million_tokens")
        self.assertEqual(parsed["claude:claude-sonnet-5-5"]["rates"]["input"], 1.0)
        self.assertEqual(parsed["claude:claude-sonnet-5-5"]["rates"]["cache_write_ttl"], {"5m": 2.0, "1h": 4.0})

    def test_prices_reject_an_invalid_entry(self):
        cases = {
            "currency": '[prices."a:m"]\ninput = 1\n',
            "three-letter currency": '[prices."a:m"]\ncurrency = "us"\ninput = 1\n',
            "unit": '[prices."a:m"]\ncurrency = "USD"\nunit = "per_token"\ninput = 1\n',
            "non-negative": '[prices."a:m"]\ncurrency = "USD"\noutput = -1\n',
            "non-negative": '[prices."a:m"]\ncurrency = "USD"\noutput = "cheap"\n',
            "unknown keys": '[prices."a:m"]\ncurrency = "USD"\ninptu = 1\n',
            "5m and 1h": '[prices."a:m"]\ncurrency = "USD"\n[prices."a:m".cache_write_ttl]\n"2h" = 1\n',
            "non-negative": '[prices."a:m"]\ncurrency = "USD"\n[prices."a:m".cache_write_ttl]\n"5m" = -2\n',
        }
        for message, text in cases.items():
            self.configure(text)
            with self.assertRaises(ValueError) as caught:
                prices.parse_prices()
            self.assertIn("prices.", str(caught.exception), text)
            self.assertIn(message, str(caught.exception), text)

    def test_ttl_rates_price_the_buckets_and_a_partial_breakdown_is_not_priced(self):
        self.configure(
            '[prices."claude:claude-sonnet-5-5"]\ncurrency = "USD"\ncache_write = 1\n'
            '[prices."claude:claude-sonnet-5-5".cache_write_ttl]\n"5m" = 2\n"1h" = 4\n'
        )
        parsed = prices.parse_prices()
        price = parsed["claude:claude-sonnet-5-5"]
        amount, missing, _ = prices.cost(
            {"tokens": {"cache_write": 2_000_000}, "cache_write_ttl": {"5m": 1_000_000, "1h": 1_000_000}},
            price,
        )
        self.assertEqual(amount, 6.0)
        self.assertEqual(missing, [])
        _, missing, _ = prices.cost(
            {"tokens": {"cache_write": 3_000_000}, "cache_write_ttl": {"5m": 1_000_000}},
            price,
        )
        self.assertEqual(missing, ["cache_write_ttl (reparto incompleto)"])


    def setUp(self):
        super().setUp()
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(USD)

    def item(self, name, plan="", verdict="", rounds=1, cast="claude:claude-sonnet-5-5", repo="alpha"):
        header = board.new_item(name, repo, f"Item {name}", 3, plan=plan, cast=cast)
        header["verdict"] = verdict
        header["round"] = str(rounds)
        header["next"] = "human" if verdict else "coder"
        store.write(repo, name, header, "")

    def filled(self, item_name, role, model, entries, agent="claude", repo="alpha"):
        record = sessions.create(agent, role, repo=repo, item=item_name, model=model, mode="headless", pid=99999999)
        for attempt in entries:
            attempt["session"] = record["id"]
            attempt["item"] = item_name
            attempt["role"] = role
            attempt["model"] = model
            attempt["repo"] = repo
        record["usage"] = entries
        sessions.save(record)

    def test_groups_by_day_role_and_model_and_keeps_every_attempt_of_an_item(self):
        self.item("A", plan="P", verdict="PASSED", rounds=2)
        self.item("B", plan="P", verdict="FAILED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-06", input=1_000_000, output=500_000, cache_read=0),
        ])
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-07", input=500_000, output=100_000, cache_read=0),
        ])
        self.filled("A", "reviewer", "claude-sonnet-5-5", [
            entry("2026-12-07", role="reviewer", input=200_000, output=50_000, cache_read=0),
        ])
        self.filled("A", "coder", "claude-opus-5-5", [
            entry("2026-12-07", input=300_000, output=100_000, cache_read=0),
        ])
        self.filled("B", "qa", "claude-sonnet-5-5", [
            entry("2026-12-07", role="qa", input=100_000, output=100_000, cache_read=0),
        ])
        model = usage.report(["alpha"], plan="P")
        self.assertEqual(model["usage_schema"], usage.USAGE_SCHEMA)
        self.assertEqual(model["days"], ["2026-12-06", "2026-12-07"])
        self.assertEqual(len(model["groups"]), 5)
        first_day = [group for group in model["groups"] if group["day"] == "2026-12-06"]
        self.assertEqual(first_day[0]["role"], "coder")
        self.assertEqual(first_day[0]["agent"], "claude")
        self.assertEqual(first_day[0]["model"], "claude-sonnet-5-5")
        self.assertEqual(first_day[0]["attempts"], 1)
        item_a = next(record for record in model["items"] if record["item"] == "alpha/A")
        self.assertEqual(item_a["attempts"], 4)
        self.assertEqual(item_a["days"], ["2026-12-06", "2026-12-07"])
        self.assertEqual(len(item_a["roles"]), 3)
        roles = {(role["role"], role["model"]): role for role in item_a["roles"]}
        self.assertEqual(roles[("coder", "claude-sonnet-5-5")]["attempts"], 2)
        self.assertEqual(roles[("coder", "claude-opus-5-5")]["attempts"], 1)
        self.assertEqual(roles[("reviewer", "claude-sonnet-5-5")]["attempts"], 1)
        self.assertAlmostEqual(item_a["cost"]["amount"], 4.0)
        self.assertTrue(item_a["cost"]["complete"])
        self.assertTrue(model["complete"], model["reasons"])

    def test_a_plan_report_leaves_out_other_plans_and_other_repos(self):
        self.item("A", plan="P", verdict="PASSED", rounds=1)
        self.item("C", plan="Q", verdict="PASSED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [entry("2026-12-07", input=1, output=0, cache_read=0)])
        other = sessions.create("claude", "coder", repo="beta", item="B", model="claude-sonnet-5-5", mode="headless", pid=99999999)
        other["usage"] = [dict(entry("2026-12-07", input=1, output=0, cache_read=0), session=other["id"], item="B", repo="beta")]
        sessions.save(other)
        model = usage.report(["alpha"], plan="P")
        self.assertEqual([group["item"] for group in model["groups"]], ["alpha/A"])
        self.assertEqual([record["item"] for record in model["items"]], ["alpha/A"])
        self.assertEqual([cohort["plan"] for cohort in model["cohorts"]], ["P"])

    def test_cohorts_are_kept_apart_per_repo_with_the_same_plan_name(self):
        self.item("A", plan="PLAN-TOKENS", verdict="PASSED", repo="alpha")
        self.item("B", plan="PLAN-TOKENS", verdict="FAILED", repo="beta")
        self.filled("A", "coder", "claude-sonnet-5-5", [entry("2026-12-07", input=1_000_000, output=0, cache_read=0)])
        self.filled("B", "qa", "claude-sonnet-5-5", [
            entry("2026-12-07", role="qa", input=0, output=1_000_000, cache_read=0),
        ], repo="beta")
        report = usage.report(["alpha", "beta"])
        cohorts = {(cohort["repo"], cohort["plan"]): cohort for cohort in report["cohorts"]}
        self.assertEqual(set(cohorts), {("alpha", "PLAN-TOKENS"), ("beta", "PLAN-TOKENS")})
        self.assertEqual(cohorts[("alpha", "PLAN-TOKENS")]["items"], {"attempted": 1, "passed": 1, "failed": 0, "abandoned": 0})
        self.assertEqual(cohorts[("beta", "PLAN-TOKENS")]["items"], {"attempted": 1, "passed": 0, "failed": 1, "abandoned": 0})
        self.assertAlmostEqual(cohorts[("alpha", "PLAN-TOKENS")]["spend"]["amount"], 1.0)
        self.assertAlmostEqual(cohorts[("beta", "PLAN-TOKENS")]["spend"]["amount"], 2.0)
        self.assertEqual(cohorts[("beta", "PLAN-TOKENS")]["cost_per_passed"]["reasons"], ["sin PASSED"])
        text = "\n".join(usage.render(report))
        self.assertIn("REPO", text)
        self.assertIn("beta", text)

    def test_an_item_without_plan_stays_out_of_cohorts(self):
        self.item("A", plan="", verdict="PASSED")
        self.filled("A", "coder", "claude-sonnet-5-5", [entry("2026-12-07", input=1_000_000, output=0, cache_read=0)])
        report = usage.report(["alpha"])
        self.assertEqual(report["cohorts"], [])
        record = next(item for item in report["items"] if item["item"] == "alpha/A")
        self.assertEqual(record["state"], "passed")
        self.assertEqual(record["attempts"], 1)
        self.assertEqual(len(report["groups"]), 1)

    def test_an_item_the_human_resumed_is_open_and_out_of_the_cohort(self):
        for name, verdict in (("A", "NEEDS_DECISION"), ("B", "FAILED")):
            header = board.new_item(name, "alpha", f"Item {name}", 3, plan="P")
            header["verdict"] = verdict
            header["next"] = "coder"
            store.write("alpha", name, header, "")
        for name in ("A", "B"):
            self.filled(name, "coder", "claude-sonnet-5-5", [
                entry("2026-12-07", input=1_000_000, output=0, cache_read=0),
            ])
        report = usage.report(["alpha"], plan="P")
        states = {record["item"]: record["state"] for record in report["items"]}
        self.assertEqual(states, {"alpha/A": "open", "alpha/B": "open"})
        self.assertEqual(report["cohorts"], [])

    def test_cohort_publishes_cost_per_passed_rates_and_failed_spend_apart(self):
        self.item("A", plan="P", verdict="PASSED", rounds=2)
        self.item("B", plan="P", verdict="FAILED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-06", attempt=1, input=1_000_000, output=500_000, cache_read=0),
            entry("2026-12-07", attempt=2, input=500_000, output=100_000, cache_read=0),
        ])
        self.filled("A", "reviewer", "claude-sonnet-5-5", [
            entry("2026-12-07", role="reviewer", input=200_000, output=50_000, cache_read=0),
        ])
        self.filled("B", "qa", "claude-sonnet-5-5", [
            entry("2026-12-07", role="qa", input=100_000, output=100_000, cache_read=0),
        ])
        cohort = usage.report(["alpha"], plan="P")["cohorts"][0]
        self.assertEqual(cohort["plan"], "P")
        self.assertEqual(cohort["items"], {"attempted": 2, "passed": 1, "failed": 1, "abandoned": 0})
        self.assertAlmostEqual(cohort["spend"]["amount"], 3.3)
        self.assertAlmostEqual(cohort["unsuccessful_spend"]["amount"], 0.3)
        self.assertAlmostEqual(cohort["cost_per_passed"]["amount"], 3.3)
        self.assertTrue(cohort["cost_per_passed"]["complete"])
        self.assertEqual(cohort["success"], {"numerator": 1, "denominator": 2, "rate": 0.5})
        self.assertEqual(cohort["rounds"]["total"], 3)
        self.assertEqual(cohort["rounds"]["mean"], 1.5)
        self.assertEqual(cohort["rounds"]["multi"], 1)
        self.assertEqual(cohort["rounds"]["multi_rate"], 0.5)
        self.assertEqual(cohort["retries"], {"numerator": 1, "denominator": 4, "rate": 0.25})
        self.assertEqual(cohort["coverage"], {"complete": 4})

    def test_a_later_cast_change_does_not_reprice_history(self):
        self.item("A", plan="P", verdict="PASSED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-07", input=1_000_000, output=500_000, cache_read=0),
        ])
        before = usage.report(["alpha"], plan="P")
        header, history = store.read("alpha", "A")
        header["cast"] = "claude:claude-haiku-5-5"
        store.write("alpha", "A", header, history)
        after = usage.report(["alpha"], plan="P")
        self.assertEqual(before["items"][0]["cost"], after["items"][0]["cost"])
        self.assertEqual(before["cohorts"], after["cohorts"])

    def test_missing_price_and_missing_usage_are_different_reasons(self):
        self.item("Unpriced", plan="P", verdict="PASSED", rounds=1)
        self.item("Unmeasured", plan="P", verdict="FAILED", rounds=1)
        self.filled("Unpriced", "coder", "claude-unknown-1", [
            entry("2026-12-07", model="claude-unknown-1", input=10, output=5, cache_read=0),
        ])
        self.filled("Unmeasured", "qa", "claude-sonnet-5-5", [
            entry("2026-12-07", role="qa", source="none", coverage="none", gaps=["sin JSON final ni transcripción con datos"]),
        ])
        model = usage.report(["alpha"], plan="P")
        self.assertFalse(model["complete"])
        unpriced = next(record for record in model["items"] if record["item"] == "alpha/Unpriced")
        unmeasured = next(record for record in model["items"] if record["item"] == "alpha/Unmeasured")
        self.assertIsNone(unpriced["cost"]["amount"])
        self.assertIn("sin precio: claude:claude-unknown-1", unpriced["cost"]["reasons"])
        self.assertIsNone(unmeasured["cost"]["amount"])
        self.assertIn("sin datos", unmeasured["cost"]["reasons"])
        text = "\n".join(usage.render(model))
        self.assertIn("sin precio", text)
        self.assertIn("sin datos", text)

    def test_a_partial_coverage_never_becomes_a_cost_per_passed(self):
        self.item("A", plan="P", verdict="PASSED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-07", coverage="incomplete", gaps=["sesión del harness compartida con s-other"],
                  input=1_000_000, output=0, cache_read=0),
        ])
        model = usage.report(["alpha"], plan="P")
        self.assertFalse(model["complete"])
        cohort = model["cohorts"][0]
        self.assertAlmostEqual(cohort["spend"]["amount"], 1.0)
        self.assertFalse(cohort["spend"]["complete"])
        self.assertIsNone(cohort["cost_per_passed"]["amount"])
        self.assertIn("gasto parcial", cohort["cost_per_passed"]["reasons"])
        self.assertIn("cobertura incomplete: 1 intento(s)", cohort["reasons"])
        text = "\n".join(usage.render(model))
        self.assertIn("(parcial)", text)

    def test_a_cohort_without_passed_has_no_division_by_zero(self):
        self.item("B", plan="P", verdict="FAILED", rounds=1)
        self.filled("B", "qa", "claude-sonnet-5-5", [
            entry("2026-12-07", role="qa", input=0, output=0, cache_read=0),
        ])
        cohort = usage.report(["alpha"], plan="P")["cohorts"][0]
        self.assertEqual(cohort["items"]["passed"], 0)
        self.assertEqual(cohort["success"], {"numerator": 0, "denominator": 1, "rate": 0.0})
        self.assertIsNone(cohort["cost_per_passed"]["amount"])
        self.assertEqual(cohort["cost_per_passed"]["reasons"], ["sin PASSED"])

    def test_json_and_text_share_the_same_model(self):
        self.item("A", plan="P", verdict="PASSED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry("2026-12-07", input=1_000_000, output=0, cache_read=0),
        ])
        expected = usage.report(["alpha"], plan="P")
        payload = json.loads(self.ok(self.alpha, "usage", "P", "--json"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["usage_schema"], usage.USAGE_SCHEMA)
        self.assertEqual(payload["groups"], expected["groups"])
        self.assertEqual(payload["cohorts"], expected["cohorts"])
        self.assertEqual(payload["items"], expected["items"])
        text = self.ok(self.alpha, "usage", "P")
        self.assertIn("schema 1", text)
        self.assertIn("COMPLETO" if expected["complete"] else "PARCIAL", text.upper())
        self.assertIn("alpha/A", text)
        self.assertIn("PASSED/INTENTADOS", text)

    def test_an_invalid_price_fails_the_command_before_reporting(self):
        with open(self.config, "w", encoding="utf-8") as target:
            target.write('[prices."claude:claude-sonnet-5-5"]\ncurrency = "USD"\ninput = -1\n')
        result = self.cli(self.alpha, "usage")
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: prices.", result.stderr)
        self.assertIn("non-negative", result.stderr)

    def test_by_model_splits_the_attempt_by_its_own_models(self):
        self.item("A", plan="P", verdict="PASSED", rounds=1)
        self.filled("A", "coder", "claude-sonnet-5-5", [
            entry(
                "2026-12-07", input=1_000_000, output=0, cache_read=0,
                by_model={
                    "claude-sonnet-5-5": {"input": 1_000_000, "output": 0, "cache_read": 0},
                    "claude-haiku-5-5": {"input": 0, "output": 1_000_000, "cache_read": 0},
                },
            ),
        ])
        model = usage.report(["alpha"], plan="P")
        models = {group["model"] for group in model["groups"]}
        self.assertEqual(models, {"claude-sonnet-5-5", "claude-haiku-5-5"})
        haiku = next(group for group in model["groups"] if group["model"] == "claude-haiku-5-5")
        self.assertEqual(haiku["cost"]["amount"], None)
        self.assertIn("sin precio: claude:claude-haiku-5-5", haiku["cost"]["reasons"])


    def test_report_matches_the_usage_lines_status_already_shows(self):
        from pantheon import dashboard

        self.item("A", plan="P", verdict="PASSED", rounds=1)
        attempt = entry("2026-12-07", input=120, output=80, cache_read=400, cache_write=None)
        record = sessions.create("claude", "coder", repo="alpha", item="A", model="claude-sonnet-5-5", mode="headless", pid=99999999)
        attempt.update(session=record["id"], item="A", role="coder", model="claude-sonnet-5-5")
        record["usage"] = [attempt]
        sessions.save(record)
        usage.write_line(record, attempt, 1, 0)
        _, history = store.read("alpha", "A")
        shown = dashboard.tokens_by_role(history)["coder"]
        item = next(record for record in usage.report(["alpha"], plan="P")["items"] if record["item"] == "alpha/A")
        self.assertEqual({field: item["tokens"][field] for field in FIELDS}, shown)


if __name__ == "__main__":
    unittest.main()
