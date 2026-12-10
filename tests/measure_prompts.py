"""Measure deterministic toy-plan payloads; estimates are not provider usage.

Run: python3 -I tests/measure_prompts.py [checkout root]
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.abspath(sys.argv[1]) if __name__ == "__main__" and len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "lib"), os.path.join(ROOT, "tests")]
from pantheon import board, cli, dispatch, store

spec = importlib.util.spec_from_file_location("toy_fixture", os.path.join(ROOT, "tests", "test_orchestrator.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
TOY = fixture.TOY
STAMP = "2026-01-01T00:00:00Z"


def size(text):
    return {"characters": len(text), "bytes": len(text.encode("utf-8")), "estimated_tokens": (len(text) + 3) // 4}


def measure():
    plan = board.new_plan("P", "toy", "Toy", 3, now=datetime.datetime(2026, 1, 1))
    plan.update(plan_version="1", approved_version="1")
    item = board.new_item("S-1", "toy", "Base", 3, now=datetime.datetime(2026, 1, 1), branch="pantheon/s-1", worktree="/worktree", plan="P", step="1", plan_version="1")
    history = "\n## note · human · " + STAMP + "\n\nImplement only the assigned toy step; run python3 -I tests/run.py.\n"
    records = {"P": (plan, history), "S-1": (item, history)}
    results = {}
    with mock.patch.object(store, "read", side_effect=lambda slug, name: records[name]), mock.patch.object(store, "read_plan", return_value=TOY), mock.patch.object(store, "home", return_value="/board"), mock.patch.object(store, "main_checkout", return_value="/worktree"), mock.patch.object(dispatch.permissions, "command", return_value="python3 -I /skill/pantheon.py"):
        for role in ("planner", "coder", "reviewer", "qa"):
            name = "P" if role == "planner" else "S-1"
            header = records[name][0]
            prompt = dispatch.prompt("toy", name, role, "s-000000", header, False)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.cmd_show(SimpleNamespace(item="toy/" + name, repo=None, brief=True))
            brief = output.getvalue()
            contract = cli.role_contract(role)
            results[role] = {"launch": size(prompt), "brief": size(brief), "contract": size(contract), "launch_plus_brief": size(prompt + brief)}
    return {"method": "UTF-8 bytes and Unicode characters; estimated tokens = ceil(characters/4); fixed paths/session/time; first turn, no commit yet; TOY imported unchanged", "provider_tokens": "NOT MEASURED", "cache_read_rate": None, "roles": results}


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=False, indent=2))
