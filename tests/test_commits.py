"""Tests for the commit Pantheon makes when the coder's sandbox keeps `.git` read-only.

A coder under Codex `workspace-write` cannot write the index of a linked
worktree, so it posts the paths and the message (`--stage`,
`--commit-message`) and Elios commits outside that sandbox. Fake agents and
real git repositories only: no provider is launched.

Run: python3 -I ~/.agents/skills/pantheon/tests/run.py
"""

import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from env import description, Env

from pantheon import board, dispatch, elios, store

FAKE = os.path.join(HERE, "fake_agent.py")
NOTIFY = os.path.join(HERE, "fake_notify.py")
CAST = ("--cast", "coder=fake:m1", "--cast", "reviewer=fake:m2", "--cast", "qa=fake:m3")
SHA = re.compile(r"^[0-9a-f]{40,64}$")
GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@t")


def git(cwd, *args):
    return subprocess.run((*GIT, *args), cwd=cwd, check=True, capture_output=True, text=True)


class Rules(unittest.TestCase):
    """The turn rules of a pending commit, with no files."""

    def change(self):
        header, history = board.new_item("X", "r", "t", 3, branch="b", worktree="/w"), ""
        return header, history

    def test_a_coder_that_asks_for_the_commit_leaves_it_pending_in_the_header(self):
        header, history = board.apply_post(
            *self.change(), "coder", None, description("work"),
            stage=["a.py", "b.py"], commit_message="fix: a", model="m1",
        )
        self.assertEqual(header["pending_commit"], json.dumps(["a.py", "b.py"]))
        self.assertEqual(header["pending_message"], "fix: a")
        self.assertEqual((header["next"], header.get("commit", "")), ("reviewer", ""))
        self.assertIn("pending commit: a.py, b.py", history)

    def test_only_a_coder_asks_for_the_commit_and_never_beside_the_sha(self):
        with self.assertRaises(ValueError):
            board.apply_post(*self.change(), "human", None, "x", stage=["a.py"], commit_message="m")
        with self.assertRaises(ValueError):
            board.apply_post(*self.change(), "coder", None, description("work"), commit="abc", stage=["a.py"], commit_message="m")
        plan = board.new_plan("P", "r", "t", 3)
        with self.assertRaises(ValueError):
            board.apply_post(plan, "", "planner", None, "x", stage=["a.py"], commit_message="m")

    def test_a_new_pending_commit_clears_the_previous_review(self):
        header, history = board.apply_post(*self.change(), "coder", None, description("work"), commit="c1", model="m1")
        header, history = board.apply_post(
            header, history, "reviewer", None, description("review"), verdict="CHANGES_REQUESTED", findings=["fix"], model="m2",
        )
        self.assertEqual(header["reviewer_commit"], "c1")
        header, history = board.apply_post(
            header, history, "coder", None, description("fix"), stage=["a.py"], commit_message="fix: a", model="m1",
        )
        self.assertEqual(header["pending_commit"], json.dumps(["a.py"]))
        self.assertNotIn("reviewer_commit", header)
        self.assertNotIn("reviewer_verdict", header)
        self.assertEqual(header["next"], "reviewer")

    def test_a_coder_post_with_a_commit_drops_an_older_pending_request(self):
        header, history = board.apply_post(
            *self.change(), "coder", None, description("work"), stage=["a.py"], commit_message="m", model="m1",
        )
        header, history = board.apply_post(
            header, history, "reviewer", None, description("review"), verdict="CHANGES_REQUESTED",
            findings=["fix"], model="m2",
        )
        header, history = board.apply_post(
            header, history, "coder", None, description("work"), commit="c1", model="m1",
        )
        self.assertEqual((header["commit"], header["next"]), ("c1", "reviewer"))
        self.assertNotIn("pending_commit", header)
        self.assertNotIn("pending_message", header)


class Files(Env):
    """The request from the command line, against a real worktree."""

    def setUp(self):
        super().setUp()
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(f'\n[worktrees]\npath = "{self.tmp.name}/wt/{{repo}}/{{item}}"\n')
        self.opened(self.alpha, "A-1", "--new-worktree")
        self.session = self.join(self.alpha, "coder", "A-1")
        self.worktree = store.read("alpha", "A-1")[0]["worktree"]

    def write(self, name, text="change\n"):
        path = os.path.join(self.worktree, name)
        with open(path, "w", encoding="utf-8") as target:
            target.write(text)
        return path

    def post(self, *args):
        return self.cli(self.alpha, "post", "A-1", "--session", self.session, "-m", description("work"), *args)

    def header(self):
        return store.read("alpha", "A-1")[0]

    def test_a_valid_request_waits_in_the_header_and_commits_nothing_at_post_time(self):
        self.write("a.py")
        before = store.git(self.worktree, "rev-parse", "HEAD")
        self.ok(self.alpha, "post", "A-1", "--session", self.session, "-m", description("work"),
                "--stage", "a.py", "--commit-message", "fix: a")
        header, history = self.header(), store.read("alpha", "A-1")[1]
        self.assertEqual(header["pending_commit"], json.dumps(["a.py"]))
        self.assertEqual(header["pending_message"], "fix: a")
        self.assertEqual((header["next"], header["commit"]), ("reviewer", ""))
        self.assertEqual(store.git(self.worktree, "rev-parse", f"refs/heads/{header['branch']}"), before)
        self.assertIn("pending commit: a.py", history)

    def test_paths_that_are_not_a_named_changed_file_inside_the_worktree_are_refused(self):
        self.write("clean.py")
        git(self.worktree, "add", "clean.py")
        git(self.worktree, "commit", "-q", "-m", "clean")
        self.write("changed.py")
        os.mkdir(os.path.join(self.worktree, "sub"))
        self.write("sub/changed.py")
        for path, expected in (
            ("/etc/passwd", "relative"),
            ("../outside.txt", "leaves the worktree"),
            (".", "name the file itself"),
            ("*.py", "name the file itself"),
            ("sub", "name the file itself"),
            ("clean.py", "nothing changed there"),
            ("missing.py", "no such file"),
        ):
            result = self.post("--stage", path, "--commit-message", "fix: a")
            self.assertNotEqual(result.returncode, 0, f"{path} was accepted")
            self.assertIn(expected, result.stderr)
        header = self.header()
        self.assertEqual((header["next"], header.get("pending_commit", "")), ("coder", ""))

    def test_a_message_that_signs_for_an_agent_is_refused(self):
        self.write("a.py")
        result = self.post("--stage", "a.py", "--commit-message", "Co-Authored-By: Claude <noreply@anthropic.com>")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("credits an agent", result.stderr)
        self.assertNotIn("pending_commit", self.header())

    def test_the_request_needs_its_message_and_cannot_mix_with_a_sha(self):
        self.write("a.py")
        for args, expected in (
            (("--stage", "a.py"), "go together"),
            (("--commit-message", "fix: a"), "go together"),
            (("--commit", "abc", "--stage", "a.py", "--commit-message", "fix: a"), "not both"),
        ):
            result = self.post(*args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn(expected, result.stderr)

    def test_a_coder_that_can_commit_keeps_posting_the_sha(self):
        self.write("a.py")
        git(self.worktree, "add", "a.py")
        git(self.worktree, "commit", "-q", "-m", "fix: a")
        commit = git(self.worktree, "rev-parse", "HEAD").stdout.strip()
        self.ok(self.alpha, "post", "A-1", "--session", self.session, "-m", description("work"), "--commit", commit)
        header = self.header()
        self.assertEqual((header["commit"], header["next"]), (commit, "reviewer"))
        self.assertNotIn("pending_commit", header)


class Watch(Env):
    """Elios makes the commit outside the sandbox and only then launches the checker."""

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
        command = json.dumps([sys.executable, "-I", NOTIFY, self.notices, "{title}", "{body}"])
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(
                f"""
[worktrees]
path = "{self.tmp.name}/wt/{{repo}}/{{item}}"

[agents.fake]
launch = [{python}, "{FAKE}", "launch", "{{session}}", "--model", "{{model}}", "{{prompt}}"]
resume = [{python}, "{FAKE}", "resume", "{{session}}", "--model", "{{model}}", "{{prompt}}"]

[elios]
notify = {command}
"""
            )
        self.opened(self.alpha, "A-1", "--new-worktree")
        self.addCleanup(self.stop_agents)

    def stop_agents(self):
        for process in dispatch.children:
            process.kill()
            process.wait()
        dispatch.children.clear()

    def wait_children(self):
        for process in list(dispatch.children):
            process.wait(timeout=20)

    def header(self):
        return store.read("alpha", "A-1")[0]

    def worktree(self):
        return self.header()["worktree"]

    def roles(self):
        try:
            with open(self.record, encoding="utf-8") as source:
                return [line.split()[3] for line in source]
        except FileNotFoundError:
            return []

    def approve(self):
        self.ok(self.alpha, "approve", "A-1", *CAST)

    def stage(self, name, text="change\n"):
        path = os.path.join(self.worktree(), name)
        with open(path, "w", encoding="utf-8") as target:
            target.write(text)
        return path

    def test_the_commit_exists_before_the_reviewer_runs_and_the_reviewer_sees_that_sha(self):
        self.approve()
        with mock.patch.dict(os.environ, {"FAKE_STAGE": "note.txt"}):
            watcher = elios.Elios()
            watcher.tick()
            self.wait_children()
            header = self.header()
            self.assertEqual((header["next"], header["commit"]), ("reviewer", ""))
            self.assertEqual(header["pending_commit"], json.dumps(["note.txt"]))
            self.assertEqual(self.roles(), ["coder"], "a checker ran before its commit existed")
            self.assertEqual(elios.preview(), [])
            with self.assertRaises(dispatch.Refused):
                dispatch.plan("alpha", "A-1")
            watcher.tick()
            self.wait_children()
        header = self.header()
        self.assertRegex(header["commit"], SHA)
        self.assertNotIn("pending_commit", header)
        self.assertNotIn("pending_message", header)
        self.assertEqual(header["reviewer_commit"], header["commit"], "the reviewer judged another commit")
        self.assertEqual(store.git(self.worktree(), "rev-parse", f"refs/heads/{header['branch']}"), header["commit"])
        self.assertEqual(store.git(self.worktree(), "show", "--name-only", "--format=", header["commit"]).strip(), "note.txt")
        self.assertEqual(self.roles(), ["coder", "reviewer"])

    def test_conflict_returns_to_coder_before_checker_without_spending_a_round(self):
        self.approve()
        self.stage("conflict.txt", "item\n")
        git(self.worktree(), "add", "conflict.txt")
        git(self.worktree(), "commit", "-q", "-m", "item")
        sha = store.git(self.worktree(), "rev-parse", "HEAD")
        with open(os.path.join(self.alpha, "conflict.txt"), "w", encoding="utf-8") as target:
            target.write("base\n")
        git(self.alpha, "add", "conflict.txt")
        git(self.alpha, "commit", "-q", "-m", "base")
        session = self.join(self.alpha, "coder", "A-1")
        self.ok(self.alpha, "post", "A-1", "--session", session, "--commit", sha, "-m", description("done"))
        watcher = elios.Elios()
        with mock.patch.object(dispatch, "run") as launch:
            watcher.launch("alpha", "A-1", self.header(), [])
        launch.assert_not_called()
        header, history = store.read("alpha", "A-1")
        self.assertEqual((header["next"], header["round"]), ("coder", "1"))
        brief = board.brief_history(history)
        self.assertIn("conflict.txt", brief)
        self.assertIn("rebase", brief)

    def test_merge_check_error_alerts_once_without_launching(self):
        self.approve()
        header = self.header()
        header.update(next="reviewer", commit=store.git(self.worktree(), "rev-parse", "HEAD"))
        watcher = elios.Elios()
        with mock.patch.object(watcher, "check_merge", side_effect=ValueError("bad base")), \
             mock.patch.object(watcher, "alert") as alert, \
             mock.patch.object(dispatch, "run") as launch:
            watcher.launch("alpha", "A-1", header, [])
            watcher.launch("alpha", "A-1", header, [])
        launch.assert_not_called()
        alert.assert_called_once()
        self.assertIn("bad base", str(alert.call_args))
        self.assertEqual(watcher.state["tried"]["alpha/A-1"], elios.attempt_of(header))

    def test_old_git_warns_once_and_allows_checker(self):
        self.approve()
        header = self.header()
        header.update(next="reviewer", commit=store.git(self.worktree(), "rev-parse", "HEAD"))
        original = subprocess.run

        def run(command, **kwargs):
            if command[1] == "merge-tree":
                return subprocess.CompletedProcess(command, 129, b"", b"error: unknown option `write-tree'")
            return original(command, **kwargs)

        watcher = elios.Elios()
        with mock.patch.object(elios.subprocess, "run", side_effect=run):
            self.assertTrue(watcher.check_merge("alpha", "A-1", header))
            self.assertTrue(watcher.check_merge("alpha", "A-1", header))
        history = store.read("alpha", "A-1")[1]
        self.assertEqual(len(list(board.keyed_notes(history, "merge-check-unavailable"))), 1)

    def test_a_deleted_file_can_be_staged_and_the_commit_removes_it(self):
        path = self.stage("old.txt", "before\n")
        git(self.worktree(), "add", "old.txt")
        git(self.worktree(), "commit", "-q", "-m", "before")
        session = self.join(self.alpha, "coder", "A-1")
        os.remove(path)
        self.ok(self.alpha, "post", "A-1", "--session", session, "-m", description("remove"),
                "--stage", "old.txt", "--commit-message", "chore: drop old.txt")
        self.assertEqual(self.header()["pending_commit"], json.dumps(["old.txt"]))
        elios.Elios().tick()
        header = self.header()
        self.assertRegex(header["commit"], SHA)
        self.assertEqual(
            store.git(self.worktree(), "show", "--name-status", "--format=", header["commit"]).split(),
            ["D", "old.txt"],
        )
        self.assertEqual(store.git(self.worktree(), "ls-files", "--", "old.txt"), "")
        self.assertFalse(os.path.exists(path))

    def test_only_the_named_paths_enter_the_commit(self):
        self.approve()
        self.stage("other.txt")
        git(self.worktree(), "add", "other.txt")
        with mock.patch.dict(os.environ, {"FAKE_STAGE": "note.txt"}):
            watcher = elios.Elios()
            watcher.tick()
            self.wait_children()
            watcher.tick()
            self.wait_children()
        header = self.header()
        self.assertEqual(store.git(self.worktree(), "show", "--name-only", "--format=", header["commit"]).strip(), "note.txt")
        self.assertEqual(store.git(self.worktree(), "diff", "--cached", "--name-only", "--", "other.txt").strip(), "other.txt")

    def test_a_commit_that_fails_alerts_and_hands_the_turn_to_the_human_without_a_retry(self):
        self.stage("note.txt", "before\n")
        git(self.worktree(), "add", "note.txt")
        git(self.worktree(), "commit", "-q", "-m", "before")
        self.approve()
        with mock.patch.dict(os.environ, {"FAKE_STAGE": "note.txt"}):
            watcher = elios.Elios()
            watcher.tick()
            self.wait_children()
            self.assertEqual(self.header()["next"], "reviewer")
            git(self.worktree(), "checkout", "--", "note.txt")
            watcher.tick()
            self.wait_children()
            header = self.header()
            self.assertEqual(header["next"], "human")
            self.assertIn("nothing changed there", header["reason"])
            self.assertNotIn("pending_commit", header)
            notes = [text for _, _, text in board.keyed_notes(store.read("alpha", "A-1")[1], "alert")]
            self.assertTrue(any("el commit que pidió el coder" in text for text in notes), notes)
            self.assertEqual(self.roles(), ["coder"])
            watcher.tick()
            self.wait_children()
            self.assertEqual(self.header()["next"], "human")


if __name__ == "__main__":
    unittest.main()
