"""Descriptions, brief context and recorded token measurements."""

import fnmatch
import json
import os
import unittest
from pathlib import Path

from env import Env, description
from pantheon import agents, board, dispatch, permissions, sessions, store, usage

FIXTURES = Path(__file__).parent / "fixtures" / "usage"


class Descriptions(Env):
    def setUp(self):
        super().setUp()
        self.ok(self.alpha, "init", "X")

    def test_post_rejects_each_missing_section_without_moving_turn(self):
        coder = self.join(self.alpha, "coder", "X")
        for section in ("Qué hice", "Por qué", "Cómo lo probé"):
            text = description("done").replace("## " + section, "plain")
            result = self.cli(self.alpha, "post", "X", "--session", coder, "--next", "human", "-m", text)
            self.assertEqual(result.returncode, 1)
            self.assertIn(section, result.stderr)
            self.assertEqual(store.read("alpha", "X")[0]["turn"], "0")

    def test_checker_sections_and_finding_keys(self):
        for role in ("reviewer", "qa"):
            for section in ("Fallos", "Observaciones"):
                with self.assertRaisesRegex(ValueError, section):
                    board.check_description(role, description("done").replace("## " + section, "plain"))
            with self.assertRaisesRegex(ValueError, "missing-key"):
                board.check_description(role, description("done"), ["missing-key"])
            board.check_description(role, "## Fallos\nmissing-key: broken\n## Observaciones\nnone", ["missing-key"])
        with self.assertRaisesRegex(ValueError, "wrong-section"):
            board.check_description("reviewer", "## Fallos ##\nnone\n## Observaciones ##\nwrong-section", ["wrong-section"])
        board.check_description("human", "free text")

    def test_brief_keeps_task_latest_roles_and_stat(self):
        self.ok(self.alpha, "note", "X", "--role", "human", "-m", "TASK DESCRIPTION")
        sha = store.git(self.alpha, "rev-parse", "HEAD")
        for text in ("old description", "new description"):
            coder = self.join(self.alpha, "coder", "X")
            self.ok(self.alpha, "post", "X", "--session", coder, "--commit", sha, "--next", "human", "-m", description(text))
            self.ok(self.alpha, "post", "X", "--role", "human", "--next", "coder", "-m", "human description")
        result = self.ok(self.alpha, "show", "X", "--brief")
        self.assertIn("TASK DESCRIPTION", result)
        self.assertIn("new description", result)
        self.assertNotIn("old description", result)
        self.assertIn("human description", result)
        self.assertIn(sha[:7], result)
        self.assertIn("old description", self.ok(self.alpha, "show", "X"))

    def test_configured_claude_commands_keep_json_and_note_write_permissions(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[agents.claude]\nlaunch = ["claude", "-p", "--session-id", "{session}", "{prompt}"]\n')
        for mode in ("launch", "resume"):
            template = agents.definition("claude")[mode]
            self.assertEqual(template[template.index("--output-format") + 1], "stream-json")
            self.assertIn("--verbose", template)
        for role in ("coder", "reviewer", "qa", "planner"):
            path = permissions.write_settings("s-note", role, "alpha")
            settings = json.loads(Path(path).read_text())
            self.assertIn(f"Edit(/{self.home}/notes/s-note.md)", settings["permissions"]["allow"])

    def test_builtin_claude_launch_streams_json_with_verbose(self):
        for mode in ("launch", "resume"):
            template = agents.definition("claude")[mode]
            self.assertIn("-p", template)
            self.assertIn("--output-format", template)
            self.assertIn("stream-json", template)
            self.assertIn("--verbose", template)

    def test_absolute_file_rules_use_double_slash(self):
        for role in permissions.PANTHEON_COMMANDS:
            with self.subTest(role=role):
                path = permissions.write_settings("s-note", role, "alpha")
                rules = json.loads(Path(path).read_text())["permissions"]
                self.assertIn(f"Edit(/{self.home}/notes/s-note.md)", rules["allow"])
                self.assertIn("Read(**/.env)", rules["deny"])
                if role == "coder":
                    for directory in ("boards", "sessions", "agents"):
                        self.assertIn(f"Edit(/{self.home}/{directory}/**)", rules["deny"])
                    self.assertIn(f"Edit(/{agents.SKILL_DIR}/**)", rules["deny"])
                    self.assertIn("Edit(**/.env)", rules["deny"])
                for rule in rules["allow"] + rules["deny"]:
                    tool, _, pattern = rule.partition("(")
                    if tool in ("Read", "Edit", "Write") and pattern.startswith("/"):
                        self.assertTrue(pattern.startswith("//"), rule)
                        self.assertFalse(pattern.startswith("///"), rule)

    def test_note_file_allow_is_not_shadowed_by_a_file_deny(self):
        for role in permissions.PANTHEON_COMMANDS:
            with self.subTest(role=role):
                path = permissions.write_settings("s-note", role, "alpha")
                rules = json.loads(Path(path).read_text())["permissions"]
                note = f"{self.home}/notes/s-note.md"
                self.assertIn(f"Edit(/{note})", rules["allow"])
                for allow in rules["allow"]:
                    if not allow.startswith("Edit("):
                        continue
                    for deny in rules["deny"]:
                        if deny.startswith("Edit("):
                            self.assertFalse(fnmatch.fnmatchcase(allow[5:-1], deny[5:-1]), (role, allow, deny))
        coder = permissions.profile("coder", "alpha")
        for protected in (f"{self.home}/boards/item.md", f"{self.home}/sessions/s-note.json",
                          f"{self.home}/agents/s-note.json", f"{agents.SKILL_DIR}/pantheon.py", f"{self.alpha}/.env"):
            for tool in ("Edit", "Write"):
                self.assertTrue(any(fnmatch.fnmatchcase("/" + protected, rule[len(tool) + 1:-1])
                                    for rule in coder["deny"] if rule.startswith(f"{tool}(")), (tool, protected))

    def test_git_reads_with_C_are_allowed_without_allowing_mutations(self):
        for role in permissions.PANTHEON_COMMANDS:
            rules = permissions.profile(role, "alpha")
            allowed = [rule[5:-1] for rule in rules["allow"] if rule.startswith("Bash(")]
            denied = [rule[5:-1] for rule in rules["deny"] if rule.startswith("Bash(")]
            for command in ("git -C /tmp/repo show --stat HEAD", "git -C /tmp/repo diff",
                            "git -C /tmp/repo status --short", "git -C /tmp/repo branch --show-current"):
                self.assertTrue(any(fnmatch.fnmatchcase(command, pattern) for pattern in allowed), (role, command))
                self.assertFalse(any(fnmatch.fnmatchcase(command, pattern) for pattern in denied), (role, command))
            for command in ("git -C /tmp/repo push", "git -C /tmp/repo add file.py", "git -C /tmp/repo commit -m fix"):
                self.assertFalse(any(fnmatch.fnmatchcase(command, pattern) for pattern in allowed), (role, command))

    def test_git_C_mutations_with_read_words_are_denied(self):
        commands = (
            'git -C /tmp/repo commit -m "fix show output"',
            "git -C /tmp/repo push origin show",
            "git -C /tmp/repo add status",
            "git -C /tmp/repo add -A show",
            "git -C /tmp/repo add . diff",
            "git -C /tmp/repo commit -am 'fix log output'",
        )
        for role in permissions.PANTHEON_COMMANDS:
            rules = permissions.profile(role, "alpha")
            allowed = [rule[5:-1] for rule in rules["allow"] if rule.startswith("Bash(")]
            denied = [rule[5:-1] for rule in rules["deny"] if rule.startswith("Bash(")]
            for command in commands:
                with self.subTest(role=role, command=command):
                    permitted = any(fnmatch.fnmatchcase(command, pattern) for pattern in allowed)
                    blocked = any(fnmatch.fnmatchcase(command, pattern) for pattern in denied)
                    self.assertFalse(permitted and not blocked)

    def test_prompt_uses_brief_and_a_note_outside_worktree(self):
        prompt = dispatch.prompt("alpha", "X", "coder", "s-test", {"worktree": self.alpha}, False)
        self.assertIn("show alpha/X --brief", prompt)
        self.assertIn(os.path.join(self.home, "notes", "s-test.md"), prompt)
        for role in ("coder", "reviewer", "qa", "planner"):
            contract = self.ok(self.alpha, "role", role)
            self.assertIn("Publica y termina", contract)
            self.assertNotIn("Con interfaz", contract)
            self.assertIn("no ejecutes join, wait ni inbox", contract)


class Measurements(Env):
    def setUp(self):
        super().setUp()
        self.ok(self.alpha, "init", "X")
        self.record = sessions.create("codex", "coder", repo="alpha", item="X", mode="headless")

    def capture(self, fixture, number, turn="0"):
        self.record = usage.capture({**self.record, "log": str(FIXTURES / fixture), "attempt": number, "launched_turn": turn})
        return self.record["usage"][-1]["tokens"]

    def test_recorded_codex_rounds_retry_and_crash_are_not_double_counted(self):
        first = self.capture("codex-first.jsonl", 1)
        second = self.capture("codex-resume.jsonl", 2, "2")
        crash = self.capture("codex-crash.jsonl", 3, "4")
        retry = self.capture("codex-retry.jsonl", 4, "4")
        raw = self.record["usage"][-1]["raw"]
        for field in usage.FIELDS:
            self.assertIsNone(crash[field])
            if raw[field] is not None:
                self.assertEqual(first[field] + second[field] + retry[field], raw[field])
        self.capture("codex-retry.jsonl", 4, "4")
        self.assertEqual(len(self.record["usage"]), 4)
        header, history = store.read("alpha", "X")
        self.assertEqual(header["turn"], "0")
        self.assertEqual(history.count("## usage ·"), 4)
        self.assertIn("sin datos", history)

    def test_recorded_claude_usage_is_per_attempt(self):
        first = self.capture("claude-result.json", 1)
        second = self.capture("claude-result.json", 2)
        self.assertEqual(first, second)
        self.assertTrue(all(value is not None for value in first.values()))

    def test_settle_captures_a_crash_and_links_success_to_its_post(self):
        for number, fixture in ((1, "codex-crash.jsonl"), (2, "codex-first.jsonl")):
            if number == 2:
                header, history = store.read("alpha", "X")
                header, history = board.apply_post(header, history, "coder", "human", description("done"), session_id=self.record["id"])
                store.write("alpha", "X", header, history)
            self.record = sessions.settle({**self.record, "state": "active", "pid": 99999999, "attempt": number, "launched_turn": "0", "log": str(FIXTURES / fixture)})
            self.assertEqual(self.record["state"], "died" if number == 1 else "finished")
        header, history = store.read("alpha", "X")
        self.assertIn("intento 1 · post sin post", history)
        self.assertIn("intento 2 · post 1", history)
        self.assertEqual(header["turn"], "1")
        sessions.settle(self.record)
        self.assertEqual(len(sessions.load(self.record["id"])["usage"]), 2)

    def test_only_the_current_log_slice_counts(self):
        log = Path(self.tmp.name) / "combined.log"
        content = (FIXTURES / "codex-first.jsonl").read_bytes()
        log.write_bytes(content + b'not JSON\n{"type":"turn.failed"}\n')
        self.assertEqual(usage.measurement(str(log), len(content)), (None, False))
        log.write_text('{"type":"turn.completed","usage":{"input_tokens":null,"output_tokens":false}}\n')
        self.assertEqual(usage.measurement(str(log)), (None, False))
