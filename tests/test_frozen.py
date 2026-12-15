"""Tests for step 3 of PLAN-TOKENS: the configuration an approval froze.

Run: python3 -I ~/.agents/skills/pantheon/tests/run.py test_frozen.py
"""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_dispatch import FAKE, DispatchEnv

from pantheon import agents, contracts, dispatch, frozen, permissions, sessions, store

CAST = ["--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3"]
CODEX = ["codex", "exec", "--json"]


class Frozen(DispatchEnv):
    def test_role_prefix_is_frozen_identical_and_hashed(self):
        self.approve()
        entry = frozen.load("alpha", "A-1", self.header())["roles"]["coder"]
        prefix = entry["prefix"]
        self.assertEqual(entry["prefix_hash"], contracts.digest(prefix))
        first = dispatch.prompt("alpha", "A-1", "coder", "s-one", self.header(), False, prefix=prefix)
        second = dispatch.prompt("alpha", "A-2", "coder", "s-two", {"worktree": "/elsewhere"}, True, prefix=prefix)
        self.assertTrue(first.startswith(prefix))
        self.assertTrue(second.startswith(prefix))
        self.assertNotEqual(first[len(prefix):], second[len(prefix):])
        self.assertIn(contracts.role_contract("coder"), prefix)

    def test_tampered_prefix_hash_is_refused(self):
        self.approve()
        spec = frozen.load("alpha", "A-1", self.header())
        spec["roles"]["coder"]["prefix"] += "changed"
        self.replace_snapshot(spec)
        self.assertIn("invalid frozen role prefix or hash", self.cli(self.alpha, "dispatch", "A-1").stderr)

    def edit_config(self, old, new):
        with open(self.config, encoding="utf-8") as source:
            text = source.read()
        self.assertIn(old, text)
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(text.replace(old, new))

    def append_config(self, text):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(text)

    def approve(self, item="A-1", cwd=None):
        self.ok(cwd or self.alpha, "approve", item, *CAST)

    def header(self, item="A-1", slug="alpha"):
        return store.read(slug, item)[0]

    def snapshot_path(self, item="A-1", slug="alpha"):
        return frozen.path_for(slug, item, self.header(item, slug)["spec"])

    def replace_snapshot(self, spec):
        """Store `spec` as the approved snapshot with a matching hash, as a careless edit would."""
        ref = frozen.reference(spec)
        with open(frozen.path_for("alpha", "A-1", ref), "w", encoding="utf-8") as target:
            json.dump(spec, target)
        header, history = store.read("alpha", "A-1")
        header["spec"] = ref
        store.write("alpha", "A-1", header, history)

    def test_config_changes_after_approval_do_not_reach_launch_or_resume(self):
        self.append_config('[repos.alpha.agents.fake]\nprofile = "approved-profile"\n')
        self.env["FAKE_REVIEWER"] = "CHANGES_REQUESTED,APPROVED"
        self.approve()
        approved = frozen.load("alpha", "A-1", self.header())
        self.assertEqual(approved["roles"]["coder"]["profile"], "approved-profile")
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=0)
        self.edit_config(FAKE, "/nonexistent/fake_agent.py")
        self.edit_config('profile = "approved-profile"', 'profile = "other"')
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=1)
        self.ok(self.alpha, "dispatch", "A-1")
        self.settle(turn=2)
        records = self.records()
        self.assertEqual([line[0] for line in records[:3]], ["launch", "launch", "resume"])
        self.assertEqual(records[0][1], records[2][1])
        self.assertEqual(frozen.load("alpha", "A-1", self.header()), approved)

    def test_a_new_approval_uses_the_new_resolution_and_is_traced(self):
        self.approve()
        first = self.header()["spec"]
        self.approve()
        self.assertEqual(self.header()["spec"], first)
        self.assertIn("(unchanged)", store.read("alpha", "A-1")[1])
        self.append_config('[repos.alpha.agents.fake]\neffort = "high"\nprofile = "slim"\n')
        self.approve()
        second = self.header()["spec"]
        self.assertNotEqual(first, second)
        self.assertEqual(frozen.load("alpha", "A-1", self.header())["roles"]["coder"]["effort"], "high")
        self.assertIn(f"Spec: {second} (replaces {first}: coder: effort, profile)", store.read("alpha", "A-1")[1])
        self.assertTrue(os.path.exists(frozen.path_for("alpha", "A-1", first)))

    def test_an_item_without_a_snapshot_needs_a_new_approval(self):
        self.approve()
        header, history = store.read("alpha", "A-1")
        header["spec"] = ""
        store.write("alpha", "A-1", header, history)
        refused = self.cli(self.alpha, "dispatch", "A-1")
        self.assertIn("approved before the configuration was frozen", refused.stderr)
        self.assertEqual(self.cli(self.alpha, "dispatch", "A-1", "--dry-run").returncode, 1)
        self.assertFalse(os.path.exists(self.record))
        self.approve()
        self.assertIn("would run", self.ok(self.alpha, "dispatch", "A-1", "--dry-run"))

    def test_invalid_config_and_invalid_snapshots_fail_before_launching(self):
        self.append_config('[repos.alpha.agents.fake]\nlaunch = "not a list"\n')
        failed = self.cli(self.alpha, "approve", "A-1", *CAST)
        self.assertIn("launch is a list of strings", failed.stderr)
        self.assertFalse(self.header().get("approved"))
        self.edit_config('launch = "not a list"', 'effort = "low"')
        self.approve()
        path = self.snapshot_path()
        with open(path, encoding="utf-8") as source:
            original = source.read()
        for damaged, message in ((original.replace('"effort": "low"', '"effort": "high"'), "does not match its hash"), ("{ not json", "cannot be read")):
            with open(path, "w", encoding="utf-8") as target:
                target.write(damaged)
            self.assertIn(message, self.cli(self.alpha, "dispatch", "A-1").stderr)
            self.assertEqual(self.cli(self.alpha, "dispatch", "A-1", "--dry-run").returncode, 1)
        os.remove(path)
        self.assertIn("is missing", self.cli(self.alpha, "dispatch", "A-1").stderr)
        self.assertEqual(sessions.every(), [])
        self.assertFalse(os.path.exists(self.record))
        self.assertEqual(self.header().get("holder", ""), "")

    def test_a_widened_snapshot_with_a_valid_hash_is_still_refused(self):
        self.approve()
        spec = frozen.load("alpha", "A-1", self.header())
        spec["roles"]["reviewer"]["sandbox"] = "danger-full-access"
        self.replace_snapshot(spec)
        self.assertIn("is not the one of reviewer", self.cli(self.alpha, "dispatch", "A-1").stderr)
        spec["roles"]["reviewer"]["sandbox"] = "workspace-write"
        spec["roles"]["coder"]["writable_roots"] = ["/"]
        self.replace_snapshot(spec)
        self.assertIn("are not Pantheon's home", self.cli(self.alpha, "dispatch", "A-1").stderr)
        self.assertEqual(sessions.every(), [])

    def test_a_snapshot_that_disagrees_with_the_cast_is_refused(self):
        self.approve()
        header, history = store.read("alpha", "A-1")
        header["cast"] = "coder=fake2:m1 reviewer=fake2:m2 qa=fake2:m3"
        store.write("alpha", "A-1", header, history)
        self.assertIn("does not match the cast for coder", self.cli(self.alpha, "dispatch", "A-1").stderr)

    def test_no_secret_is_copied_into_the_snapshot(self):
        os.environ["FAKE_SECRET_TOKEN"] = "hunter2-very-secret"
        self.addCleanup(os.environ.pop, "FAKE_SECRET_TOKEN", None)
        self.env["FAKE_SECRET_TOKEN"] = "hunter2-very-secret"
        self.approve()
        with open(self.snapshot_path(), encoding="utf-8") as source:
            text = source.read()
        self.assertNotIn("hunter2", text)
        self.assertEqual(json.loads(text)["roles"]["coder"]["env"], {})
        self.append_config('[agents.leaky]\nlaunch = ["x", "--api-key=sk-abcdefghijklmnopqrstuvwxyz0123", "{prompt}"]\n')
        refused = self.cli(self.alpha, "approve", "A-1", "--cast", "coder=leaky", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.assertIn("looks like a secret", refused.stderr)

    def test_two_repos_freeze_their_own_configuration(self):
        self.append_config('[repos.alpha.agents.fake]\nprofile = "alpha-profile"\n[repos.beta.agents.fake]\nprofile = "beta-profile"\neffort = "low"\n')
        self.opened(self.beta, "B-1", "--new-worktree")
        self.approve()
        self.approve("B-1", self.beta)
        before = [self.ok(cwd, "dispatch", item, "--dry-run") for cwd, item in ((self.alpha, "A-1"), (self.beta, "B-1"))]
        self.edit_config('profile = "alpha-profile"', 'profile = "changed"')
        self.edit_config("[agents.fake]\n", '[agents.fake]\nprofile = "global"\n')
        alpha, beta = frozen.load("alpha", "A-1", self.header()), frozen.load("beta", "B-1", self.header("B-1", "beta"))
        self.assertEqual((alpha["roles"]["coder"]["profile"], alpha["roles"]["coder"]["effort"]), ("alpha-profile", ""))
        self.assertEqual((beta["roles"]["coder"]["profile"], beta["roles"]["coder"]["effort"]), ("beta-profile", "low"))
        self.assertEqual((alpha["repo"], beta["repo"]), ("alpha", "beta"))
        self.assertNotEqual(self.header()["spec"], self.header("B-1", "beta")["spec"])
        after = [self.ok(cwd, "dispatch", item, "--dry-run") for cwd, item in ((self.alpha, "A-1"), (self.beta, "B-1"))]
        uuid = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
        self.assertEqual([uuid.sub("<id>", text) for text in before], [uuid.sub("<id>", text) for text in after])
        self.assertIn(os.path.join("wt", "alpha", "A-1"), after[0])
        self.assertIn(os.path.join("wt", "beta", "B-1"), after[1])
        self.assertEqual(agents.definition("fake", "alpha")["profile"], "changed")
        self.assertEqual(agents.definition("fake", "beta")["profile"], "beta-profile")


    def test_an_escalation_keeps_the_frozen_entries_of_the_roles_that_do_not_change(self):
        self.append_config('[repos.alpha.agents.fake2]\nprofile = "before"\n')
        self.approve()
        approved = self.header()
        self.edit_config('profile = "before"', 'profile = "after"')
        cast = agents.parse_cast("coder=fake2:m9 reviewer=fake2:m2 qa=fake2:m3")
        ref, traced = frozen.refreeze("alpha", "A-1", approved, cast)
        with open(frozen.path_for("alpha", "A-1", ref), encoding="utf-8") as source:
            roles = json.load(source)["roles"]
        self.assertEqual((roles["reviewer"]["profile"], roles["qa"]["profile"]), ("before", "before"))
        self.assertEqual((roles["coder"]["agent"], roles["coder"]["profile"]), ("fake2", "after"))
        self.assertIn(f"(replaces {approved['spec']}: coder: agent, model", traced)
        stale = {**approved, "spec": ""}
        with self.assertRaisesRegex(ValueError, "approved before the configuration was frozen"):
            frozen.refreeze("alpha", "A-1", stale, cast)

    def test_the_session_records_the_approved_codex_home_and_usage_reads_it(self):
        from pantheon import usage

        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fcodex:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        self.ok(self.alpha, "dispatch", "A-1")
        approved = os.path.join(self.tmp.name, "codex-home")
        self.assertEqual([r["codex_home"] for r in sessions.every()], [approved])
        self.edit_config(approved, os.path.join(self.tmp.name, "elsewhere"))
        path = os.path.join(approved, "sessions", "2026", "rollout-abc123.jsonl")
        os.makedirs(os.path.dirname(path))
        open(path, "w").close()
        self.assertEqual(usage.transcript_files("codex", "abc123", sessions.every()[0]), [path])
        self.assertEqual(usage.transcript_files("codex", "abc123", {"agent": "fcodex", "repo": "alpha"}), [])

    def test_a_session_launched_with_the_default_codex_home_ignores_a_later_one(self):
        from pantheon import usage

        self.ok(self.alpha, "approve", "A-1", "--cast", "coder=fake:m1", "--cast", "reviewer=fake2:m2", "--cast", "qa=fake2:m3")
        later = os.path.join(self.tmp.name, "later-home")
        self.edit_config(os.path.join(self.tmp.name, "codex-home"), later)
        path = os.path.join(later, "sessions", "2026", "rollout-def456.jsonl")
        os.makedirs(os.path.dirname(path))
        open(path, "w").close()
        launched = {"agent": "fcodex", "repo": "alpha", "codex_home": ""}
        self.assertEqual(usage.transcript_files("codex", "def456", launched), [])
        self.assertEqual(usage.transcript_files("codex", "def456", {"agent": "fcodex", "repo": "alpha"}), [path])


class FrozenPermissions(DispatchEnv):
    def setUp(self):
        super().setUp()
        self.append('[agents.codex]\nenabled = true\n[agents.claude]\nenabled = true\n[permissions.alpha]\nallow = ["Bash(make test *)"]\n')

    def append(self, text):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(text)

    def resolve(self, coder="codex:m1", reviewer="codex:m2", qa="codex:m3"):
        return frozen.resolve("alpha", agents.parse_cast([f"coder={coder}", f"reviewer={reviewer}", f"qa={qa}"]))

    def argv(self, role, entry, kind):
        values = permissions.launch_values(role, "s-test0001", "alpha", entry[kind], entry)
        return agents.argv(entry[kind], "PROMPT", "T1", entry["model"], **values)

    def test_codex_launch_and_resume_use_the_role_sandbox(self):
        for role, entry in self.resolve()["roles"].items():
            sandbox = "danger-full-access" if role == "coder" else "workspace-write"
            self.assertEqual((entry["sandbox"], entry["writable_roots"]), (sandbox, [self.home]), role)
            launch, resume = self.argv(role, entry, "launch"), self.argv(role, entry, "resume")
            self.assertEqual(launch[launch.index("--sandbox") + 1], sandbox)
            self.assertEqual(launch[launch.index("--add-dir") + 1], self.home)
            self.assertIn(f'sandbox_mode="{sandbox}"', resume)
            self.assertIn(f"sandbox_workspace_write.writable_roots={json.dumps([self.home])}", resume)
            self.assertNotIn("--sandbox", resume)
            for argv in (launch, resume):
                self.assertEqual(sum("writable_roots" in part for part in argv) + argv.count("--add-dir"), 1)

    def test_widening_sandbox_by_template_override_is_refused(self):
        self.assertEqual(permissions.SANDBOX, {"coder": "danger-full-access"})
        overrides = (
            CODEX + ["--sandbox", "danger-full-access", "--add-dir", "{board}", "{prompt}"],
            CODEX + ["-c", 'sandbox_mode="danger-full-access"', "{prompt}"],
            ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "{prompt}"],
            ["codex", "exec", "--yolo", "{prompt}"],
        )
        for template in overrides:
            for local in (False, True):
                launch = f"launch = {json.dumps(template)}\n"
                body = f"[agents.codex]\nenabled = true\n[repos.alpha.agents.codex]\n{launch}" if local else f"[agents.codex]\nenabled = true\n{launch}"
                with open(self.config, "w", encoding="utf-8") as target:
                    target.write(body)
                with self.assertRaisesRegex(ValueError, "opens the sandbox"):
                    self.resolve()

    def test_effort_and_profile_reach_launch_and_resume_from_the_approval(self):
        template = CODEX + ["--profile", "{profile}", "-c", 'model_reasoning_effort="{effort}"', "--model", "{model}", "{prompt}"]
        self.append(f'[repos.alpha.agents.codex]\nlaunch = {json.dumps(template)}\neffort = "high"\nprofile = "coder-slim"\n')
        entry = self.resolve()["roles"]["coder"]
        self.edit = open(self.config, encoding="utf-8").read().replace("coder-slim", "other").replace('"high"', '"low"')
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(self.edit)
        for kind in ("launch", "resume"):
            argv = self.argv("coder", entry, kind)
            self.assertEqual(argv[argv.index("--profile") + 1], "coder-slim", kind)
            self.assertIn('model_reasoning_effort="high"', argv, kind)
            self.assertNotIn("other", argv)
        bare = agents.argv(template, "P", "T1", "m", effort="", profile="")
        self.assertNotIn("--profile", bare)
        self.assertFalse(any("model_reasoning_effort" in part for part in bare))
        self.assertEqual(bare[-3:], ["--model", "m", "P"])

    def test_a_frozen_entry_cannot_carry_a_wider_sandbox_or_root(self):
        entry = self.resolve()["roles"]["coder"]
        old_entry = {**entry, "sandbox": "workspace-write"}
        permissions.check_frozen("coder", old_entry, self.home)
        path = permissions.write_settings("s-test0003", "coder", "alpha", old_entry, "pantheon/a-1")
        with open(path, encoding="utf-8") as source:
            old_rules = json.load(source)["permissions"]
        self.assertIn("Bash(git push *)", old_rules["deny"])
        self.assertNotIn("Bash(git push origin pantheon/a-1)", old_rules["allow"])
        for key, value in (("sandbox", "read-only"), ("writable_roots", ["/"]), ("writable_roots", [])):
            with self.assertRaises(ValueError):
                permissions.check_frozen("coder", {**entry, key: value}, self.home)

    def test_reviewer_and_qa_gain_no_code_writes(self):
        spec = self.resolve(coder="claude:m1", reviewer="claude:m2", qa="claude:m3")
        rules = {role: permissions.profile(role, "alpha", entry["pantheon"], entry["allow"]) for role, entry in spec["roles"].items()}
        for role in ("reviewer", "qa"):
            allow = rules[role]["allow"]
            for tool in ("Edit", "Write", "Bash(git add)", "Bash(git commit)", "Bash(git add *)", "Bash(git commit *)"):
                self.assertNotIn(tool, allow, role)
            self.assertEqual(spec["roles"][role]["sandbox"], "workspace-write")
        self.assertIn("Edit", rules["coder"]["allow"])
        for command in permissions.CODER_GIT_DENIED:
            self.assertTrue(set(permissions.bash(command)) <= set(rules["coder"]["deny"]), command)
        self.assertIn("Bash(make test *)", rules["coder"]["allow"])

    def test_the_frozen_profile_ignores_a_later_permissions_change(self):
        entry = self.resolve(coder="claude:m1", reviewer="claude:m2", qa="claude:m3")["roles"]["coder"]
        with open(self.config, encoding="utf-8") as source:
            text = source.read().replace("make test", "make other")
        with open(self.config, "w", encoding="utf-8") as target:
            target.write(text)
        with open(permissions.write_settings("s-test0002", "coder", "alpha", entry), encoding="utf-8") as source:
            allow = json.load(source)["permissions"]["allow"]
        self.assertIn("Bash(make test *)", allow)
        self.assertNotIn("Bash(make other *)", allow)


if __name__ == "__main__":
    unittest.main()
