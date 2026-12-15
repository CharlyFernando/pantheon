"""Regressions for PLAN-V02 step 1, using isolated boards and real Git tips."""

import contextlib
import io
import os
from unittest import mock

from env import Env, description, git
from pantheon import agents, board, cli, plans, sessions, store


class Integrity(Env):
    def tip(self):
        return store.git(self.alpha, "rev-parse", "HEAD")

    def start(self, flow=None):
        self.ok(self.alpha, "init", "X", *(("--flow", flow) if flow else ()))
        return self.join(self.alpha, "coder", "X", model="coder-v1")

    def coder_post(self, coder, *extra):
        return self.ok(self.alpha, "post", "X", "--session", coder, "--commit", self.tip(), "-m", description("done"), *extra)

    def test_p01_coder_commit_is_required_real_and_branch_tip(self):
        coder = self.start()
        for extra in ((), ("--commit", "not-a-commit")):
            with self.subTest(extra=extra):
                result = self.cli(self.alpha, "post", "X", "--session", coder, "-m", description("done"), *extra)
                self.assertEqual(result.returncode, 1, result.stdout)
        old = self.tip()
        git(self.alpha, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "next")
        result = self.cli(self.alpha, "post", "X", "--session", coder, "--commit", old, "-m", description("old"))
        self.assertEqual(result.returncode, 1)
        self.coder_post(coder)

    def test_p02_checker_requires_verdict_unless_escalating(self):
        coder = self.start()
        self.coder_post(coder)
        reviewer = self.join(self.alpha, "reviewer", "X", model="review-v1")
        result = self.cli(self.alpha, "post", "X", "--session", reviewer, "-m", description("oops"))
        self.assertEqual(result.returncode, 1)
        self.ok(self.alpha, "post", "X", "--session", reviewer, "--next", "human", "-m", description("question"))

    def test_p03_verdicts_bind_sha_and_reject_moved_tip(self):
        coder = self.start()
        self.coder_post(coder)
        reviewer = self.join(self.alpha, "reviewer", "X", model="review-v1")
        self.ok(self.alpha, "post", "X", "--session", reviewer, "--verdict", "APPROVED", "-m", description("ok"))
        header, history = store.read("alpha", "X")
        self.assertEqual(header.get("reviewer_commit"), self.tip())
        self.assertIn(f"- commit: {self.tip()}", board.last_post(history))
        git(self.alpha, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "unreviewed")
        qa = self.join(self.alpha, "qa", "X", model="qa-v1")
        result = self.cli(self.alpha, "post", "X", "--session", qa, "--verdict", "PASSED", "-m", description("ok"))
        self.assertEqual(result.returncode, 1)
        self.ok(self.alpha, "post", "X", "--role", "human", "--next", "coder", "-m", description("new tip"))
        self.coder_post(coder)
        header, _ = store.read("alpha", "X")
        self.assertFalse(header.get("reviewer_commit"))
        self.assertFalse(header.get("verdict"))

    def test_p04_all_coder_and_helper_models_are_excluded(self):
        coder = self.start()
        self.coder_post(coder)
        self.ok(self.alpha, "post", "X", "--role", "human", "--next", "coder", "-m", description("again"))
        second = self.join(self.alpha, "coder", "X", agent="gentle", model="coder-v2")
        self.coder_post(second, "--helper", "gentle:helper-v1")
        for model in ("coder-v1", "coder-v2", "helper-v1", "opus"):
            checker = self.join(self.alpha, "reviewer", model=model)
            result = self.cli(self.alpha, "claim", "X", "--session", checker)
            self.assertEqual(result.returncode, 1, model)
        checker = sessions.create("claude", "reviewer", model="")
        self.assertEqual(self.cli(self.alpha, "claim", "X", "--session", checker["id"]).returncode, 1)
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('\n[models.aliases]\nopus = "claude-opus-exact"\n')
        allowed = self.join(self.alpha, "reviewer", model="opus")
        self.ok(self.alpha, "claim", "X", "--session", allowed)
        self.ok(self.alpha, "post", "X", "--session", allowed, "--verdict", "APPROVED", "-m", description("ok"))
        _, history = store.read("alpha", "X")
        self.assertIn("- helper: gentle:helper-v1", history)

    def test_p05_multiline_header_is_rejected(self):
        for field in ("--title", "--branch", "--mr", "--worktree"):
            result = self.cli(self.alpha, "init", "BAD", field, "first\nsecond")
            self.assertEqual(result.returncode, 1, field)
            self.assertFalse(os.path.exists(store.item_path("alpha", "BAD")))
        with self.assertRaises(ValueError):
            store.render({"title": "one\ntwo"}, "")

    def test_p06_invalid_init_leaves_no_branch_or_worktree(self):
        path = os.path.join(self.tmp.name, "new-X")
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(f'\n[worktrees]\npath = "{path}"\n')
        result = self.cli(self.alpha, "init", "X", "--new-worktree", "--flow", "qa,reviewer")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(os.path.exists(path))
        self.assertIsNone(store.git(self.alpha, "rev-parse", "--verify", "refs/heads/pantheon/x"))

    def test_p07_empty_plan_has_no_step(self):
        header = board.new_plan("P", "alpha", "", 3)
        header.update(plan_version="1", approved_version="1", steps="")
        store.write("alpha", "P", header, "")
        result = self.cli(self.alpha, "init", "X", "--plan", "P", "--step", "1")
        self.assertEqual(result.returncode, 1)

    def test_p08_bad_dependency_is_not_silently_discarded(self):
        with self.assertRaises(ValueError):
            plans.parse_steps("## Steps\n1. Task. Depende de: uno\n")
        self.assertEqual(plans.parse_steps("1. Task. Depende de: nada")[1][1], ())

    def test_p09_inbox_offers_turn_zero(self):
        self.ok(self.alpha, "init", "X")
        result = self.cli(self.alpha, "inbox", "--role", "coder", "--timeout", ".05", "--interval", ".01")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("alpha/X", result.stdout)

    def test_p10_repeated_qa_failure_survives_reviewer_approval(self):
        coder = self.start()
        reviewer = self.join(self.alpha, "reviewer", model="review-v1")
        qa = self.join(self.alpha, "qa", model="qa-v1")
        for _ in range(2):
            self.coder_post(coder)
            self.ok(self.alpha, "post", "X", "--session", reviewer, "--verdict", "APPROVED", "-m", description("ok"))
            self.ok(self.alpha, "post", "X", "--session", qa, "--verdict", "FAILED", "--findings", "same", "-m", description("broken"))
        header, _ = store.read("alpha", "X")
        self.assertEqual(header["next"], "human")
        self.assertIn("repeats", header["reason"])

    def test_p11_plan_text_never_changes_while_old_approval_survives(self):
        store.repo_dir("alpha", store.git(self.alpha, "rev-parse", "--git-common-dir"))
        header = board.new_plan("P", "alpha", "", 3)
        header.update(plan_version="1", approved_version="1", steps="1")
        store.write("alpha", "P", header, "")
        store.write_text(store.plan_path("alpha", "P"), "old text")
        path = os.path.join(self.tmp.name, "new-plan.md")
        with open(path, "w", encoding="utf-8") as target:
            target.write("## Steps\n1. New text. Depende de: nada\n")
        with mock.patch.object(store, "write", side_effect=OSError("injected")):
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    cli.main(["plan", "alpha/P", "--role", "human", "--file", path])
                except OSError:
                    pass
        current, _ = store.read("alpha", "P")
        self.assertFalse(board.plan_approved(current) and store.read_plan("alpha", "P") != "old text")

    def test_p12_missing_file_is_friendly_error(self):
        self.ok(self.alpha, "init", "X")
        result = self.cli(self.alpha, "post", "X", "--role", "human", "--file", "/nonexistent/p2-1.md")
        self.assertEqual(result.returncode, 1)
        self.assertIn("error:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_p13_dead_pid_heartbeat_is_not_alive(self):
        record = sessions.create("claude", "coder", pid=999999999)
        result = self.cli(self.alpha, "heartbeat", record["id"])
        self.assertNotIn(" alive", result.stdout)

    def test_p14_list_warns_about_unreadable_item(self):
        self.ok(self.alpha, "init", "X")
        with open(store.item_path("alpha", "BROKEN"), "w", encoding="utf-8") as target:
            target.write("not a header")
        result = self.cli(self.alpha, "list")
        self.assertEqual(result.returncode, 0)
        self.assertIn("BROKEN", result.stderr)
        self.assertIn("warning:", result.stderr)
        self.assertIn("alpha/X", result.stdout)

    def test_p15_legacy_item_read_does_not_rewrite(self):
        self.ok(self.alpha, "init", "X")
        path = store.item_path("alpha", "X")
        legacy = "---\nitem: X\nrepo: alpha\nnext: coder\nturn: 0\n---\n\n# Old item\n"
        with open(path, "w", encoding="utf-8") as target:
            target.write(legacy)
        self.ok(self.alpha, "show", "X")
        self.ok(self.alpha, "list")
        with open(path, encoding="utf-8") as source:
            self.assertEqual(source.read(), legacy)

    def test_plan_posts_reject_code_commits(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        planner = self.join(self.alpha, "planner", "P", model="planner-v1")
        result = self.cli(self.alpha, "post", "P", "--session", planner, "--commit", self.tip(), "-m", description("plan"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("plan post carries no commit", result.stderr)

    def test_qa_without_reviewer_requires_verdict_and_can_pass(self):
        coder = self.start("coder,qa")
        self.coder_post(coder)
        qa = self.join(self.alpha, "qa", "X", model="qa-v1")
        result = self.cli(self.alpha, "post", "X", "--session", qa, "-m", description("ok"))
        self.assertEqual(result.returncode, 1)
        self.ok(self.alpha, "post", "X", "--session", qa, "--verdict", "PASSED", "-m", description("ok"))
        header, _ = store.read("alpha", "X")
        self.assertEqual(header["next"], "human")
        self.assertEqual(header["qa_commit"], self.tip())
        self.assertEqual(header["qa_verdict"], "PASSED")

    def test_qa_with_reviewer_rejects_missing_or_stale_review(self):
        coder = self.start()
        self.coder_post(coder)
        self.ok(self.alpha, "post", "X", "--role", "human", "--next", "qa", "-m", description("skip review"))
        qa = self.join(self.alpha, "qa", "X", model="qa-v1")
        header, history = store.read("alpha", "X")
        for review in ({}, {"reviewer_commit": "old", "reviewer_verdict": "APPROVED"}):
            with self.subTest(review=review):
                store.write("alpha", "X", {**header, **review}, history)
                result = self.cli(self.alpha, "post", "X", "--session", qa, "--verdict", "PASSED", "-m", description("ok"))
                self.assertEqual(result.returncode, 1)
                self.assertIn("PASSED requires APPROVED review", result.stderr)

    def test_legacy_coder_aliases_allow_checker_discovery_and_claim(self):
        self.ok(self.alpha, "init", "X")
        path = store.item_path("alpha", "X")
        for alias in ("opus", "sonnet", "haiku"):
            for role in ("reviewer", "qa"):
                with self.subTest(alias=alias, role=role):
                    legacy = f"---\nitem: X\nrepo: alpha\nnext: {role}\nturn: 1\ncoder_model: {alias}\n---\n\n# Old item\n"
                    with open(path, "w", encoding="utf-8") as target:
                        target.write(legacy)
                    checker = self.join(self.alpha, role, model="checker-v1")
                    header, history = store.read("alpha", "X")
                    self.assertTrue(cli.available(header, role, -1, sessions.load(checker), history))
                    out = self.ok(self.alpha, "inbox", "--session", checker, "--timeout", ".05", "--interval", ".01")
                    self.assertIn("alpha/X", out)
                    with open(path, encoding="utf-8") as source:
                        self.assertEqual(source.read(), legacy)
                    self.ok(self.alpha, "claim", "X", "--session", checker)

    def test_coder_aliases_in_history_and_cast_do_not_require_mapping(self):
        for alias in ("opus", "sonnet", "haiku"):
            with self.subTest(alias=alias):
                history = f"## turn 1 · coder → reviewer\n\n- model: {alias}\n\ndone\n"
                board.check_model({"item": "X"}, history, "reviewer", "checker-v1")
                cast = agents.complete_cast(
                    ["coder", "reviewer", "qa"],
                    {"coder": ("claude", alias), "reviewer": ("claude", "review-v1"), "qa": ("claude", "qa-v1")},
                )
                self.assertEqual(cast["coder"][1], alias)
                with self.assertRaises(ValueError):
                    agents.complete_cast(["coder", "qa"], {"coder": ("claude", "coder-v1"), "qa": ("claude", alias)})

    def test_successful_checks_share_current_sha(self):
        coder = self.start()
        self.coder_post(coder)
        for role, verdict, model in (("reviewer", "APPROVED", "review-v1"), ("qa", "PASSED", "qa-v1")):
            checker = self.join(self.alpha, role, "X", model=model)
            self.ok(self.alpha, "post", "X", "--session", checker, "--commit", self.tip(), "--verdict", verdict, "-m", description("ok"))
        header, history = store.read("alpha", "X")
        self.assertEqual(header["reviewer_commit"], self.tip())
        self.assertEqual(header["qa_commit"], self.tip())
        self.assertEqual(header["commit"], self.tip())
        self.assertEqual(header["verdict"], "PASSED")
        self.assertEqual(board.last_post(history).count(f"- commit: {self.tip()}"), 1)

    def test_configured_alias_cannot_evade_coder_model_exclusion(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('\n[models.aliases]\nsonnet = "coder-v1"\n')
        coder = self.start()
        self.coder_post(coder)
        checker = self.join(self.alpha, "reviewer", model="sonnet")
        self.assertEqual(self.cli(self.alpha, "claim", "X", "--session", checker).returncode, 1)
        header, history = store.read("alpha", "X")
        self.assertFalse(cli.available(header, "reviewer", -1, sessions.load(checker), history))

    def test_helpers_are_coder_only_and_not_header_fields(self):
        coder = self.start()
        self.coder_post(coder, "--helper", "gentle:helper-one", "--helper", "opencode:helper-two")
        header, history = store.read("alpha", "X")
        self.assertNotIn("helper", header)
        self.assertNotIn("author_models", header)
        self.assertIn("- helper: opencode:helper-two", history)
        reviewer = self.join(self.alpha, "reviewer", "X", model="review-v1")
        result = self.cli(self.alpha, "post", "X", "--session", reviewer, "--verdict", "APPROVED", "--helper", "gentle:other", "-m", description("ok"))
        self.assertEqual(result.returncode, 1)

    def test_plan_write_failure_leaves_unapproved_draft(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        header, history = store.read("alpha", "P")
        header.update(plan_version="1", approved_version="1", steps="1")
        store.write("alpha", "P", header, history)
        store.write_text(store.plan_path("alpha", "P"), "old text")
        path = os.path.join(self.tmp.name, "new-plan.md")
        with open(path, "w", encoding="utf-8") as target:
            target.write("1. New. Needs: none")
        real_write = store.write_text
        def fail_plan(path, text):
            if path.endswith(".plan"):
                raise OSError("injected plan replacement failure")
            return real_write(path, text)
        with mock.patch.object(store, "write_text", side_effect=fail_plan), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["plan", "alpha/P", "--role", "human", "--file", path]), 1)
        self.assertFalse(board.plan_approved(store.read("alpha", "P")[0]))
        self.assertEqual(store.read_plan("alpha", "P"), "old text")

    def test_missing_file_errors_apply_to_plan_and_note(self):
        self.ok(self.alpha, "init", "P", "--kind", "plan")
        for command in ("plan", "note"):
            result = self.cli(self.alpha, command, "P", "--role", "human", "--file", "/nonexistent/p2-1.md")
            self.assertEqual(result.returncode, 1)
            self.assertIn("error:", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
