"""What each role may do, generated for every launch.

One table gives the permissions of a role; the agent that plays it, whatever
its model, gets exactly those. They protect against mistakes, not against a
malicious agent: every agent runs as the same system user.

- everyone: the Pantheon commands of their role, read-only git and reading;
- the coder also edits, runs `git add` and `git commit`;
- nobody pushes, runs `gh` or `glab`, or reads `.env` files.

A repo adds the commands of its own checks in the config:

    [permissions.<repo>]
    allow = ["Bash(make test *)"]

Claude gets them as a settings file at `<home>/agents/<session>.json`, passed
with the `{settings}` placeholder and deleted when the session closes. Codex
gets a sandbox per role: the coder `danger-full-access` (`workspace-write`
cannot write `.git`), the others `workspace-write` plus Pantheon's home.
"""

import json
import os
import re
import shlex

from . import agents, store

COMMON = ("show", "role", "post", "note", "list", "heartbeat")
PANTHEON_COMMANDS = {
    "coder": COMMON,
    "reviewer": COMMON,
    "qa": COMMON,
    "planner": COMMON + ("plan",),
    "orchestrator": COMMON
    + ("ready", "sessions", "inbox", "alerts", "status", "init", "approve", "relaunch", "extra-round", "escalate", "batch"),
}
GIT_READ = (
    "git status",
    "git diff",
    "git log",
    "git show",
    "git rev-parse",
    "git ls-files",
    "git blame",
    "git branch --show-current",
    "git branch --list",
    "git worktree list",
)
SHELL_READ = ("ls", "wc")
READ_TOOLS = ("Read", "Grep", "Glob")
CODER_GIT = ("git add", "git commit")
CODER_GIT_DENIED = (
    "git add .",
    "git add -A",
    "git add --all",
    "git add -u",
    "git add --update",
    "git commit -a",
    "git commit -am",
    "git commit --all",
)
NEVER = ("git push", "gh", "glab")
SECRET_FILES = ("**/.env", "**/.env.*")
SANDBOX = {"coder": "danger-full-access"}
DEFAULT_SANDBOX = "workspace-write"
NO_ATTRIBUTION = {"commit": "", "pr": "", "sessionUrl": False}
ENV_WILDCARD = re.compile(r"\b[A-Za-z_]\w*=\S*\*")


def command():
    """The stable command that runs Pantheon, from `[pantheon] command` or the installed skill."""
    configured = store.load_config().get("pantheon", {}).get("command")
    if configured:
        if not isinstance(configured, str) or not configured.strip():
            raise ValueError("[pantheon] command is a string")
        return configured.strip()
    installed = os.path.expanduser("~/.agents/skills/pantheon/pantheon.py")
    script = installed if os.path.isfile(installed) else os.path.join(agents.SKILL_DIR, "pantheon.py")
    return f"python3 -I {shlex.quote(script)}"


def extra_rules(repo):
    allow = store.load_config().get("permissions", {}).get(repo or "", {}).get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(rule, str) for rule in allow):
        raise ValueError(f"[permissions.{repo}] allow is a list of rules")
    for rule in allow:
        if ENV_WILDCARD.search(rule):
            raise ValueError(f"[permissions.{repo}] {rule!r}: a * inside an environment variable value is unsafe")
    return allow


def bash(prefix):
    return [f"Bash({prefix})", f"Bash({prefix} *)"]


WRITE_TOOLS = ("Edit", "Write")


def file_rule(tool, pattern):
    """A Claude file rule, with absolute paths rooted at the filesystem."""
    if os.path.isabs(pattern):
        pattern = "//" + pattern.lstrip("/")
    return f"{tool}({pattern})"


def profile(role, repo=None, pantheon=None):
    """{"allow": [...], "deny": [...]} in Claude Code rule syntax for `role`."""
    if role not in PANTHEON_COMMANDS:
        raise ValueError(f"no permissions for the role {role!r}; they exist for {', '.join(PANTHEON_COMMANDS)}")
    pantheon = pantheon or command()
    allow = []
    for name in PANTHEON_COMMANDS[role]:
        allow += bash(f"{pantheon} {name}")
    for prefix in GIT_READ:
        allow += bash(prefix)
        allow += bash(prefix.replace("git ", "git -C * ", 1))
    for prefix in SHELL_READ:
        allow += bash(prefix)
    allow += READ_TOOLS
    deny = []
    for prefix in NEVER:
        deny += bash(prefix)
    deny += [f"Bash(git -C * {subcommand}*)" for subcommand in ("push", "add", "commit")]
    for pattern in SECRET_FILES:
        deny.append(file_rule("Read", pattern))
    if role == "coder":
        allow += list(WRITE_TOOLS)
        for prefix in CODER_GIT:
            allow += bash(prefix)
        for prefix in CODER_GIT_DENIED:
            deny += bash(prefix)
        protected = [*SECRET_FILES, *(f"{store.home()}/{directory}/**" for directory in ("boards", "sessions", "agents"))]
        protected.append(f"{agents.SKILL_DIR}/**")
        deny += [file_rule(tool, pattern) for tool in WRITE_TOOLS for pattern in protected]
    allow += extra_rules(repo)
    return {"allow": allow, "deny": deny}


def settings_path(session_id):
    return os.path.join(store.home(), "agents", f"{store.check_name('session', session_id)}.json")


def write_settings(session_id, role, repo=None):
    """Write the Claude settings of the session; return their path."""
    path = settings_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    notes = os.path.join(store.home(), "notes")
    os.makedirs(notes, exist_ok=True)
    settings = {"attribution": NO_ATTRIBUTION, "permissions": profile(role, repo)}
    settings["permissions"]["allow"].append(file_rule("Edit", f"{notes}/{session_id}.md"))
    store.write_text(path, json.dumps(settings, indent=2) + "\n")
    return path


def remove_settings(session_id):
    try:
        os.remove(settings_path(session_id))
    except FileNotFoundError:
        pass


def sandbox(role):
    return SANDBOX.get(role, DEFAULT_SANDBOX)


def board_dir(role):
    """The directory a sandboxed role must still write to, empty when the sandbox is open.

    It is Pantheon's home: `post` writes the board and its lock, and every
    command refreshes the session record under `<home>/sessions`.
    """
    return "" if sandbox(role) == "danger-full-access" else store.home()


def writable_roots(role):
    """The `-c` override that adds the boards to a sandbox, or "" when none is needed."""
    board = board_dir(role)
    return f"sandbox_workspace_write.writable_roots={json.dumps([board])}" if board else ""


def launch_values(role, session_id, repo=None, template=()):
    """The permission placeholders of a template for this role and session."""
    values = {"sandbox": sandbox(role), "board": board_dir(role), "writable": writable_roots(role), "settings": ""}
    if any("{settings}" in part for part in template):
        values["settings"] = write_settings(session_id, role, repo)
    return values
