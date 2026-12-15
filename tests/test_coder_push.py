"""Tests for the coder's branch push permissions."""

import fnmatch
import unittest

from pantheon import contracts, permissions


class CoderPush(unittest.TestCase):
    def test_frozen_sandboxes(self):
        entry = {"sandbox": "danger-full-access", "writable_roots": ["/tmp/pantheon"],
                 "allow": [], "pantheon": "pantheon"}
        permissions.check_frozen("coder", entry, "/tmp/pantheon")
        for role in ("reviewer", "qa", "planner"):
            self.assertEqual(permissions.sandbox(role), "workspace-write")
            with self.assertRaises(ValueError):
                permissions.check_frozen(role, entry, "/tmp/pantheon")

    def test_contract_version(self):
        self.assertTrue(contracts.prefix("coder").startswith("# Pantheon · contrato headless v4\n"))

    def test_only_item_branch_push_is_allowed(self):
        rules = permissions.profile("coder", pantheon="pantheon", extra=[], branch="pantheon/item")
        for command, expected in (("git push origin pantheon/item", True),
                                  ("git push -u origin pantheon/item", True),
                                  ("git push origin other", False),
                                  ("git push --force origin pantheon/item", False),
                                  ("git push -f origin pantheon/item", False),
                                  ("git push --tags origin pantheon/item", False),
                                  ("git push --delete origin pantheon/item", False),
                                  ("git push origin +pantheon/item", False)):
            allows = any(fnmatch.fnmatchcase(command, rule[5:-1]) for rule in rules["allow"] if rule.startswith("Bash("))
            denies = any(fnmatch.fnmatchcase(command, rule[5:-1]) for rule in rules["deny"] if rule.startswith("Bash("))
            self.assertEqual(allows and not denies, expected, command)
            if any(flag in command for flag in ("--force", "-f ", "--tags", "--delete", " +")):
                self.assertTrue(denies, command)
