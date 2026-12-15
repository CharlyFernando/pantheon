"""Design role and bundled skills."""

import os
import unittest
from unittest.mock import patch
from pathlib import Path

from pantheon import board, contracts, permissions

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("better-interface", "better-ui", "better-typography", "better-colors", "better-layout", "better-motion", "better-accessibility", "better-writing", "variant", "build-design", "state-machine", "interface-review", "break", "viewport-audit")


class Apolo(unittest.TestCase):
    def test_designer_flow_and_permissions(self):
        self.assertEqual(board.parse_flow("designer,reviewer"), ("designer", "reviewer"))
        self.assertEqual(permissions.profile("designer"), permissions.profile("coder"))
        self.assertEqual(permissions.TOOLS["designer"], permissions.TOOLS["coder"])
        self.assertIn("Apolo", contracts.prefix("designer"))
        self.assertIn("design/<ITEM>/", contracts.prefix("coder"))

    def test_designer_inherits_coder_policy(self):
        with patch.dict(permissions.SANDBOX, {"coder": "read-only"}):
            self.assertEqual(permissions.sandbox("designer"), "read-only")
        profile = permissions.profile("designer", branch="pantheon/apolo")
        self.assertEqual(profile, permissions.profile("coder", branch="pantheon/apolo"))
        self.assertIn("Bash(git push origin pantheon/apolo)", profile["allow"])
        self.assertNotIn("Bash(git push *)", profile["deny"])
        self.assertEqual(permissions.launch_values("designer", "s-test")["tools"], permissions.launch_values("coder", "s-test")["tools"])
        self.assertEqual(permissions.launch_values("designer", "s-test")["autocompact"], permissions.launch_values("coder", "s-test")["autocompact"])

    def test_review_output_destinations(self):
        self.assertIn("/tmp/pantheon-qa/<ID de sesión>/", contracts.prefix("qa"))
        self.assertIn("usa la nota", contracts.prefix("reviewer"))

    def test_skills_are_present_and_not_executable(self):
        for skill in SKILLS:
            self.assertTrue((ROOT / "apolo" / "skills" / skill / "SKILL.md").is_file())
        for path in (ROOT / "apolo" / "skills").rglob("*"):
            if path.is_file():
                self.assertFalse(os.stat(path).st_mode & 0o111, str(path))
