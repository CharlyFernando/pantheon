"""Claude role argv and versioned contracts without calling a provider."""

from env import Env
from pantheon import agents, contracts, frozen, permissions


class Lightweight(Env):
    def test_builtin_launch_and_resume_use_the_role_tools(self):
        spec = agents.definition("claude", "alpha")
        for role in ("coder", "reviewer", "qa", "planner"):
            for mode in ("launch", "resume"):
                with self.subTest(role=role, mode=mode):
                    template = spec[mode]
                    agents.check_template(template)
                    values = permissions.launch_values(role, "s-lite", "alpha", template)
                    argv = agents.argv(template, "PROMPT", "SESSION", "MODEL", **values)
                    self.assertIn("--strict-mcp-config", argv)
                    self.assertIn("--disable-slash-commands", argv)
                    tools = "Bash,Read,Edit,Write,Grep,Glob" if role == "coder" else "Bash,Read,Write"
                    self.assertIn(f"--tools={tools}", argv)
                    self.assertEqual(argv[-1], "PROMPT")
                    if role == "coder":
                        self.assertEqual(argv[argv.index("--autocompact") + 1], "120000")
                    else:
                        self.assertNotIn("--autocompact", argv)

    def test_repo_template_without_placeholders_keeps_its_argv(self):
        with open(self.config, "a", encoding="utf-8") as target:
            target.write('[repos.alpha.agents.claude]\nlaunch = ["fake", "--session-id", "{session}", "{prompt}"]\n')
        spec = agents.definition("claude", "alpha")
        for mode, flag in (("launch", "--session-id"), ("resume", "--resume")):
            template = spec[mode]
            values = permissions.launch_values("coder", "s-lite", "alpha", template)
            self.assertEqual(agents.argv(template, "PROMPT", "SESSION", "MODEL", **values),
                             ["fake", flag, "SESSION", "PROMPT"])

    def test_empty_role_placeholders_drop_their_flags(self):
        template = ["fake", "--verbose", "--tools={tools}", "--autocompact", "{autocompact}", "{prompt}"]
        agents.check_template(template)
        self.assertEqual(agents.argv(template, "PROMPT", "SESSION", "MODEL"), ["fake", "--verbose", "PROMPT"])

    def test_contract_prefix_has_the_new_version_and_instructions(self):
        self.assertTrue(contracts.prefix("coder").startswith("# Pantheon · contrato headless v3\n"))
        self.assertIn("Si un check sigue fallando o no lo corriste, dilo en la nota: qué falla y por qué lo dejas así.", contracts.prefix("coder"))
        self.assertIn("Prueba al menos un caso que no esté en los tests del coder.", contracts.prefix("qa"))

    def test_approved_templates_receive_the_role_values(self):
        for role in ("coder", "reviewer", "qa", "planner"):
            entry = frozen.role_spec("alpha", role, "claude", "MODEL")
            self.assertEqual(entry["prefix_version"], 3)
            for mode in ("launch", "resume"):
                template = entry[mode]
                live = permissions.launch_values(role, "s-lite", "alpha", template)
                approved = permissions.launch_values(role, "s-lite", "alpha", template, entry)
                self.assertEqual(agents.argv(template, "PROMPT", "SESSION", "MODEL", **approved),
                                 agents.argv(template, "PROMPT", "SESSION", "MODEL", **live))
