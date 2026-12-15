import contextlib
import io
import json
import os
import subprocess
from unittest.mock import patch

from env import Env
from pantheon import bench, cli, store


class BenchTests(Env):
    def setUp(self):
        super().setUp()
        with open(self.config, "a", encoding="utf-8") as config:
            config.write(f'\n[worktrees]\npath = "{self.tmp.name}/worktrees/{{item}}"\n')
        self.original = os.getcwd()
        os.chdir(self.alpha)
        self.addCleanup(os.chdir, self.original)
        self.commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        self.cases = [
            {"id": "FAULT", "role": "reviewer", "commit": self.commit, "base": self.commit, "spec": "A real task", "expect": "fail", "keywords": ["known bug"]},
            {"id": "CONTROL", "role": "qa", "commit": self.commit, "base": self.commit, "spec": "A control task", "expect": "pass", "keywords": []},
        ]

    def test_run_creates_checker_worktree_and_cast(self):
        with patch.object(bench, "cases", return_value=self.cases), contextlib.redirect_stdout(io.StringIO()):
            result = cli.main(["bench", "run", "--cast", "reviewer=claude:example", "--case", "FAULT"])
        self.assertEqual(result, 0)
        header, history = store.read("alpha", "BENCH-FAULT-1")
        self.assertEqual(header["flow"], "reviewer")
        self.assertEqual(header["next"], "reviewer")
        self.assertEqual(header["commit"], self.commit)
        self.assertIn("reviewer=claude:example", header["cast"])
        self.assertIn("A real task", history)
        self.assertEqual(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=header["worktree"], text=True).strip(), self.commit)
        reviewer = self.join(self.alpha, "reviewer", "BENCH-FAULT-1", model="example")
        self.ok(self.alpha, "post", "BENCH-FAULT-1", "--session", reviewer, "--verdict", "CHANGES_REQUESTED", "--finding", "known-bug", "-m", "## Fallos\n- `known-bug`: known bug\n## Observaciones\nNinguna")
        header, _ = store.read("alpha", "BENCH-FAULT-1")
        self.assertEqual(header["next"], "human")
        self.assertNotIn("closed", header)
        with patch.object(bench, "cases", return_value=self.cases), patch.object(cli.dispatch, "running_attempt", return_value=True), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["bench", "report", "--json"]), 0)
        self.assertNotIn("closed", store.read("alpha", "BENCH-FAULT-1")[0])
        with patch.object(bench, "cases", return_value=self.cases), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["bench", "report", "--json"]), 0)
        self.assertEqual(store.read("alpha", "BENCH-FAULT-1")[0]["closed"], "done")

    def test_report_verdicts_keywords_control_and_json(self):
        for number, (case, verdict, text) in enumerate(((self.cases[0], "CHANGES_REQUESTED", "known bug"), (self.cases[0], "APPROVED", "no findings"), (self.cases[1], "PASSED", "all good")), 1):
            name = f"BENCH-{case['id']}-{number}"
            header = {"item": name, "repo": "alpha", "kind": "change", "flow": case["role"], "cast": f"{case['role']}=claude:example", "next": "human", "verdict": verdict, "commit": self.commit, "bench_case": case["id"]}
            history = f"\n## turn 1 · {case['role']}@claude → human\n\n- verdict: {verdict}\n\n{text}\n"
            store.repo_dir("alpha", store.common_dir())
            store.write("alpha", name, header, history)
        out = io.StringIO()
        with patch.object(bench, "cases", return_value=self.cases), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["bench", "report", "--json"]), 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["schema"], 1)
        rows = {row["item"]: row for row in result["results"]}
        self.assertTrue(rows["alpha/BENCH-FAULT-1"]["match"])
        self.assertEqual(rows["alpha/BENCH-FAULT-1"]["keyword_status"], "a confirmar")
        self.assertFalse(rows["alpha/BENCH-FAULT-2"]["match"])
        self.assertTrue(rows["alpha/BENCH-CONTROL-3"]["match"])
        self.assertEqual(store.read("alpha", "BENCH-FAULT-1")[0]["closed"], "done")

    def test_qa_control_can_pass(self):
        with patch.object(bench, "cases", return_value=self.cases), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["bench", "run", "--cast", "qa=claude:example"]), 0)
        qa = self.join(self.alpha, "qa", "BENCH-CONTROL-1", model="example")
        self.ok(self.alpha, "post", "BENCH-CONTROL-1", "--session", qa, "--verdict", "PASSED", "-m", "## Fallos\nNinguno\n## Observaciones\nProbado")
        header, _ = store.read("alpha", "BENCH-CONTROL-1")
        self.assertEqual((header["next"], header["verdict"]), ("human", "PASSED"))
        self.assertNotIn("closed", header)
