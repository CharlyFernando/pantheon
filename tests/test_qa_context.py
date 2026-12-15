"""Context pointers for review and QA."""

import contextlib
import io
import os

from env import Env, git
from pantheon import permissions, qa_context


class ContextTest(Env):
    def test_section_reports_omitted_lines(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            qa_context.section("section", (str(i) for i in range(45)))
        self.assertIn("… 15 más", output.getvalue())
        self.assertEqual(len(output.getvalue().strip().splitlines()), 32)

    def test_context_finds_existing_guard_and_limits_sections(self):
        old = os.path.join(self.alpha, "old.py")
        with open(old, "w", encoding="utf-8") as target:
            target.write('def old_turn(item):\n    if item.pending_commit:\n        return\n    item.update_turn()\n')
        with open(os.path.join(self.alpha, "a.py"), "w", encoding="utf-8") as target:
            target.write("x.get(1); os.path.join('x', 'y'); item.holder_extra = 1\n" * 60)
        with open(os.path.join(self.alpha, "new.py"), "w", encoding="utf-8") as target:
            target.write("def new_turn(item):\n    item.context_only()\n")
        with open(os.path.join(self.alpha, "unrelated.py"), "w", encoding="utf-8") as target:
            target.write("item.context_only()\n")
        with open(os.path.join(self.alpha, "z.py"), "w", encoding="utf-8") as target:
            target.write("def gone():\n    return None\n")
        with open(os.path.join(self.alpha, "noise.py"), "w", encoding="utf-8") as target:
            target.write("clock = 1\nblock = 2\nitem.noise_token()\nitem.update_turn()\nstate_lock = True\n")
        with open(os.path.join(self.alpha, "noise_tests.py"), "w", encoding="utf-8") as target:
            target.write("item.test_only_marker()\n")
        git(self.alpha, "add", "old.py", "a.py", "new.py", "unrelated.py", "z.py", "noise.py", "noise_tests.py")
        git(self.alpha, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "guard")
        with open(self.config, "a", encoding="utf-8") as target:
            target.write(f'[worktrees]\npath = "{self.tmp.name}/{{repo}}-worktrees/{{item}}"\n')
        self.opened(self.alpha, "CTX", "--new-worktree")
        from pantheon import store
        header, _ = store.read("alpha", "CTX")
        path = header["worktree"]
        with open(os.path.join(path, "new.py"), "w", encoding="utf-8") as target:
            target.write('def new_turn(item):\n    item.context_only()\n    x.get(1)\n    os.path.join("x", "y")\n    item.update_turn()\n    print("noise_token")\n')
        with open(os.path.join(path, "test_new.py"), "w", encoding="utf-8") as target:
            target.write("def test_only_marker():\n    pass\n")
        os.unlink(os.path.join(path, "z.py"))
        git(path, "add", "new.py", "z.py", "test_new.py")
        git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "new turn")
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[permissions.alpha]\nallow = ["Bash(make test *)"]\n')
        output = self.ok(path, "qa", "context", "alpha/CTX")
        related = output.split("Caminos parecidos y guardas\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("old.py:2", related.splitlines())
        self.assertIn("old.py:4", related.splitlines())
        self.assertNotIn("a.py:", related)
        self.assertNotIn("new.py:", related)
        self.assertNotIn("unrelated.py:", related)
        self.assertNotIn("noise_tests.py:", related)
        self.assertIn("noise.py:4", related.splitlines())
        self.assertNotIn("noise.py:1", related.splitlines())
        self.assertNotIn("noise.py:2", related.splitlines())
        self.assertNotIn("noise.py:3", related.splitlines())
        self.assertIn("noise.py:5", related.splitlines())
        self.assertIn("z.py:0: gone", output)
        self.assertTrue(all(line.count(":") == 1 for line in related.splitlines()))
        self.assertIn("new.py", output)
        self.assertIn("new_turn", output)
        self.assertIn("make test", output)
        self.assertIn("guard", output)
        for section in output.strip().split("\n\n"):
            self.assertLessEqual(len(section.splitlines()), 32)
        for role in ("reviewer", "qa"):
            self.assertIn("Bash(pantheon qa context *)", permissions.profile(role, "alpha", "pantheon")["allow"])
