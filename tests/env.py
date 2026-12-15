"""The shared test environment: a temporary home and config, and real git repos."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))

from pantheon import store

os.environ.pop("PANTHEON_SESSION", None)

SCRIPT = os.path.join(ROOT, "pantheon.py")


def description(text):
    """A complete post fixture for tests concerned with other turn rules."""
    return f"## Qué hice\n{text}\n## Por qué\nFixture\n## Cómo lo probé\nTests\n## Fallos\nfix same {text}\n## Observaciones\nTests\n"


def git(cwd, *args):
    subprocess.run(("git", *args), cwd=cwd, check=True, capture_output=True)


def make_repo(parent, name, remote=None):
    path = os.path.join(parent, name)
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start")
    if remote:
        git(path, "remote", "add", "origin", remote)
    return path


class Env(unittest.TestCase):
    """A temporary Pantheon home, config and real git repos, driven through the command line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.config = os.path.join(self.tmp.name, "config.toml")
        with open(self.config, "w", encoding="utf-8") as target:
            target.write('[forges]\n"code.example.org" = "gitlab"\n[forge]\nauto_pr = false\n')
        self.env = {**os.environ, "PANTHEON_HOME": self.home, "PANTHEON_CONFIG": self.config}
        os.environ.update(PANTHEON_HOME=self.home, PANTHEON_CONFIG=self.config)
        self.addCleanup(self.restore_environment)
        self.alpha = make_repo(self.tmp.name, "alpha", "git@code.example.org:team/alpha.git")
        self.beta = make_repo(self.tmp.name, "beta", "https://github.com/me/beta.git")
        self.outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(self.outside)

    def restore_environment(self):
        os.environ.pop("PANTHEON_HOME", None)
        os.environ.pop("PANTHEON_CONFIG", None)
        self.tmp.cleanup()

    def cli(self, cwd, *args, timeout=20):
        return subprocess.run(
            (sys.executable, "-I", SCRIPT, *args), cwd=cwd, capture_output=True, text=True, env=self.env, timeout=timeout
        )

    def ok(self, cwd, *args):
        result = self.cli(cwd, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def opened(self, cwd, item, *args):
        """Open an item with its task note, which `approve` asks for."""
        out = self.ok(cwd, "init", item, *args)
        self.ok(cwd, "note", item, "--role", "human", "-m", f"Tarea de {item}: hacer el cambio de prueba.")
        return out

    def join(self, cwd, role, item=None, agent="claude", model=None):
        """Start a session and return its id; the model defaults to one per agent."""
        extra = (item,) if item else ()
        extra += ("--model", model or f"{agent}-model")
        out = self.ok(cwd, "join", *extra, "--role", role, "--agent", agent)
        return out.split()[1]
