"""Permissions generated for each role and frozen at approval.

The coder contract permits editing, committing and pushing its item branch.
Claude receives per-session rules; Codex coder uses danger-full-access, so its
command and file restrictions are contractual, not technical guards. It can
run other commands and write outside the worktree, including Pantheon's board.
Other Codex roles retain workspace-write. Permissions guard against mistakes,
not a malicious agent; all agents run as the same user.

Repositories can add check commands in the configuration:

    [permissions.<repo>]
    allow = ["Bash(make test *)"]

Claude settings are written to <home>/agents/<session>.json and removed when
the session closes. Approval freezes role values in frozen.py; later config
changes do not alter an approved launch.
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
PANTHEON_COMMANDS["designer"] = PANTHEON_COMMANDS["coder"]
TOOLS = {
    "coder": "Bash,Read,Edit,Write,Grep,Glob",
    "reviewer": "Bash,Read,Write",
    "qa": "Bash,Read,Write",
    "planner": "Bash,Read,Write",
}
TOOLS["designer"] = TOOLS["coder"]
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
SHELL_READ = ("tail", "head", "grep", "wc", "sort", "cat", "ls", "echo")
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
ALLOWED_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
OPENS_SANDBOX = re.compile(r"danger-full-access|dangerously-bypass|--yolo|sandbox_mode\s*=\s*.?(?:danger|none)")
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


def profile(role, repo=None, pantheon=None, extra=None, branch=None):
    """{"allow": [...], "deny": [...]} in Claude Code rule syntax for `role`.

    `extra` are the frozen command rules of the repo; None reads the config.
    """
    role = "coder" if role == "designer" else role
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
    for prefix in (NEVER if role != "coder" or not branch else ("gh", "glab")):
        deny += bash(prefix)
    deny += [f"Bash(git -C * {subcommand}*)" for subcommand in ("push", "add", "commit")]
    for pattern in SECRET_FILES:
        deny.append(file_rule("Read", pattern))
    if role == "coder":
        if branch:
            allow += [f"Bash(git push origin {branch})", f"Bash(git push -u origin {branch})"]
        deny += [f"Bash(git push *{flag}*)" for flag in ("--force", "--tags", "--delete")]
        deny += ["Bash(git push -f)", "Bash(git push * -f)", "Bash(git push *-f *)", "Bash(git push * +*)"]
        allow += list(WRITE_TOOLS)
        for prefix in CODER_GIT:
            allow += bash(prefix)
        for prefix in CODER_GIT_DENIED:
            deny += bash(prefix)
        protected = [*SECRET_FILES, *(f"{store.home()}/{directory}/**" for directory in ("boards", "sessions", "agents"))]
        protected.append(f"{agents.SKILL_DIR}/**")
        deny += [file_rule(tool, pattern) for tool in WRITE_TOOLS for pattern in protected]
    allow += list(extra_rules(repo) if extra is None else extra)
    return {"allow": allow, "deny": deny}


def settings_path(session_id):
    return os.path.join(store.home(), "agents", f"{store.check_name('session', session_id)}.json")


def write_settings(session_id, role, repo=None, frozen=None, branch=None):
    """Write the Claude settings of the session; return their path."""
    path = settings_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    notes = os.path.join(store.home(), "notes")
    os.makedirs(notes, exist_ok=True)
    if frozen and role in ("coder", "designer") and frozen["sandbox"] != sandbox(role):
        branch = None
    rules = profile(role, repo, frozen["pantheon"], frozen["allow"], branch) if frozen else profile(role, repo, branch=branch)
    settings = {"attribution": NO_ATTRIBUTION, "permissions": rules}
    settings["permissions"]["allow"].append(file_rule("Edit", f"{notes}/{session_id}.md"))
    if role == "qa":
        directory = f"/tmp/pantheon-qa/{session_id}"
        pantheon = frozen["pantheon"] if frozen else command()
        settings["permissions"]["allow"] += [
            file_rule("Write", f"{directory}/**"),
            file_rule("Edit", f"{directory}/**"),
            f"Bash(python3 -I {directory}/*)",
            f"Bash(PANTHEON_HOME={directory}/home {pantheon} *)",
            f"Bash(PANTHEON_HOME={directory}/home python3 -I pantheon.py *)",
        ]
    store.write_text(path, json.dumps(settings, indent=2) + "\n")
    return path


def remove_settings(session_id):
    try:
        os.remove(settings_path(session_id))
    except FileNotFoundError:
        pass


def sandbox(role):
    return SANDBOX.get("coder" if role == "designer" else role, DEFAULT_SANDBOX)


def board_dir(role):
    """Pantheon's home, the one explicit root a sandboxed role writes to.

    `post` writes the board and its lock, and every command refreshes the
    session record under `<home>/sessions`.
    """
    return store.home()


def writable_roots(role, roots=None):
    """The `-c` override that adds the roots to a sandbox, or "" when none is needed."""
    roots = [board_dir(role)] if roots is None else list(roots)
    return f"sandbox_workspace_write.writable_roots={json.dumps(roots)}" if roots else ""


def check_frozen(role, entry, home):
    """ValueError when a frozen role entry asks for more than the policy gives `role`."""
    if entry["sandbox"] not in ALLOWED_SANDBOXES:
        raise ValueError(f"sandbox {entry['sandbox']!r} is not one of {', '.join(ALLOWED_SANDBOXES)}")
    if entry["sandbox"] != sandbox(role) and not (role in ("coder", "designer") and entry["sandbox"] == DEFAULT_SANDBOX):
        raise ValueError(f"sandbox {entry['sandbox']!r} is not the one of {role} ({sandbox(role)})")
    if entry["writable_roots"] != [home] or not home or not os.path.isabs(home):
        raise ValueError(f"writable roots {entry['writable_roots']!r} are not Pantheon's home")
    if not isinstance(entry["allow"], list) or not all(isinstance(rule, str) for rule in entry["allow"]):
        raise ValueError("allow is a list of rules")
    for rule in entry["allow"]:
        if ENV_WILDCARD.search(rule):
            raise ValueError(f"{rule!r}: a * inside an environment variable value is unsafe")
    profile(role, None, entry["pantheon"], extra=entry["allow"])


def launch_values(role, session_id, repo=None, template=(), frozen=None, branch=None):
    """The permission placeholders of a template for this role and session.

    `frozen` is the approved entry of the role; without it the live policy is used.
    """
    if frozen:
        roots = frozen["writable_roots"]
        values = {
            "sandbox": frozen["sandbox"], "board": roots[0], "writable": writable_roots(role, roots), "settings": "",
            "effort": frozen["effort"], "profile": frozen["profile"],
        }
    else:
        values = {"sandbox": sandbox(role), "board": board_dir(role), "writable": writable_roots(role), "settings": ""}
    policy_role = "coder" if role == "designer" else role
    values.update(tools=TOOLS.get(policy_role, ""), autocompact="120000" if policy_role == "coder" else "")
    if any("{settings}" in part for part in template):
        values["settings"] = write_settings(session_id, role, repo, frozen, branch)
    return values
