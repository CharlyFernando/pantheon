"""How to launch each agent without an interface, and the cast of an item.

An agent is defined by built-in defaults merged with `[agents.<name>]` of the
config. `launch` starts a new conversation and `resume` continues one; both
are argv lists whose items may hold these placeholders:

    {prompt}   the instructions for this turn
    {session}  the agent's own conversation id (a UUID Pantheon chooses, or the
               one a Codex first turn reports with --json)
    {model}    the model of the role, from the cast
    {skill}    the Pantheon skill directory
    {settings} the Claude settings file generated for the role (permissions.py)
    {sandbox}, {board}, {writable}
               the Codex sandbox of the role, the board directory it may
               write to, and the `-c` override that grants it

`resume` is derived from `launch` when omitted; `[]` says the agent cannot
resume. `codex_home` sets CODEX_HOME for that agent.

An argv item that is exactly one placeholder with an empty value (the model
of a cast that names none, `{board}` of a coder) is dropped, with the flag
before it. `headless = false` marks an agent that only a
human joins from its own interface; `enabled = false` keeps an agent out of
any cast.

`CODEX_NO_ATTRIBUTION` keeps Codex from signing a commit. The settings
generated for Claude (permissions.py) carry the empty attribution that keeps
it from signing commits and PRs.

The cast of an item maps each role of its flow to `agent` or `agent:model`,
stored in the header as `cast: coder=claude:claude-opus-5-5 reviewer=gentle`.
"""

import json
import os
import shlex
import string

from . import board, store

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


CODEX_NO_ATTRIBUTION = 'commit_attribution=""'
SANDBOX_OVERRIDE = 'sandbox_mode="{sandbox}"'

BUILTIN = {
    "claude": {
        "launch": ["claude", "-p", "--session-id", "{session}", "--settings", "{settings}", "--model", "{model}", "--output-format", "json", "{prompt}"],
    },
    "gentle": {
        "launch": ["gentle-shell", "--", "-p", "--session-id", "{session}", "--model", "{model}", "--skill", "{skill}", "{prompt}"],
        "resume": ["gentle-shell", "--", "-p", "--session-id", "{session}", "--model", "{model}", "--skill", "{skill}", "{prompt}"],
    },
    "opencode": {
        "launch": ["opencode", "run", "--session", "{session}", "--model", "{model}", "{prompt}"],
        "resume": ["opencode", "run", "--session", "{session}", "--model", "{model}", "{prompt}"],
    },
    "codex": {
        "enabled": False,
        "launch": [
            "codex", "exec", "--json", "-c", CODEX_NO_ATTRIBUTION, "--sandbox", "{sandbox}", "--add-dir", "{board}",
            "--model", "{model}", "{prompt}",
        ],
        "resume": [
            "codex", "exec", "resume", "--json", "-c", CODEX_NO_ATTRIBUTION, "-c", SANDBOX_OVERRIDE, "-c", "{writable}",
            "--model", "{model}", "{session}", "{prompt}",
        ],
    },
    "antigravity": {"headless": False},
}
PLACEHOLDERS = ("prompt", "session", "model", "skill", "settings", "sandbox", "board", "writable")


def definitions():
    """Every agent: built-in defaults updated by the config."""
    configured = store.load_config().get("agents", {})
    merged = {}
    for name in dict.fromkeys(list(BUILTIN) + list(configured)):
        spec = {**{"enabled": True, "headless": True, "model": "", "launch": [], "resume": None}, **BUILTIN.get(name, {})}
        spec.update(configured.get(name, {}))
        for mode in ("launch", "resume"):
            template = spec.get(mode)
            if isinstance(template, list) and all(isinstance(part, str) for part in template) and any(os.path.basename(part) == "claude" for part in template):
                template = list(template)
                if "--output-format" in template:
                    at = template.index("--output-format")
                    template[at + 1:at + 2] = ["json"]
                else:
                    at = template.index("{prompt}") if "{prompt}" in template else len(template)
                    template[at:at] = ["--output-format", "json"]
                spec[mode] = template
        if spec["resume"] is None:
            spec["resume"] = derive_resume(spec["launch"])
        merged[name] = spec
    return merged


def derive_resume(launch):
    """The command that continues a conversation, from the one that starts it, or [] when none can.

    `--session-id` becomes `--resume`; a command that never names the
    conversation (Codex) continues it with `exec resume {session}`.
    """
    if not launch:
        return []
    if any("{session}" in part for part in launch):
        return ["--resume" if part == "--session-id" else part for part in launch]
    if "exec" in launch:
        at = launch.index("exec") + 1
        return launch[:at] + ["resume", "{session}"] + codex_resume_options(launch[at:])
    return []


def codex_resume_options(options):
    """`options` of `codex exec` as `codex exec resume` takes them.

    `resume` has no --sandbox or --add-dir: they become `-c` overrides.
    """
    converted = []
    skip = False
    for index, part in enumerate(options):
        if skip:
            skip = False
            continue
        value = options[index + 1] if index + 1 < len(options) else ""
        if part == "--sandbox" and value:
            converted += ["-c", SANDBOX_OVERRIDE if value == "{sandbox}" else f'sandbox_mode="{value}"']
            skip = True
        elif part == "--add-dir" and value:
            roots = "{writable}" if value == "{board}" else f"sandbox_workspace_write.writable_roots={json.dumps([value])}"
            converted += ["-c", roots]
            skip = True
        else:
            converted.append(part)
    return converted


def definition(name):
    agents = definitions()
    if name not in agents:
        raise ValueError(f"unknown agent {name!r}; agents are {', '.join(agents)}")
    return agents[name]


def parse_cast(value):
    """{role: (agent, model)} from a header value or a list of `role=agent[:model]`."""
    tokens = value.split() if isinstance(value, str) else list(value or [])
    cast = {}
    for token in tokens:
        role, sep, who = token.partition("=")
        if not sep or not who:
            raise ValueError(f"cast entries are role=agent[:model], not {token!r}")
        agent, _, model = who.partition(":")
        cast[role.strip()] = (agent.strip(), model.strip())
    return cast


def format_cast(cast):
    return " ".join(f"{role}={agent}:{model}" if model else f"{role}={agent}" for role, (agent, model) in cast.items())


def default_cast():
    return {role: (agent, "") for role, agent in store.load_config().get("defaults", {}).get("cast", {}).items()}


def complete_cast(flow, given):
    """The cast for every role of `flow`: `given`, then the config defaults, then each agent's model.

    Refuses an unknown or disabled agent, a role outside the flow, a role
    with no agent, and a reviewer or QA running the coder's model.
    """
    defaults = default_cast()
    stray = [r for r in given if r not in flow]
    if stray:
        raise ValueError(f"the flow is {','.join(flow)}; it has no {', '.join(stray)}")
    cast = {}
    for role in flow:
        agent, model = given.get(role) or defaults.get(role) or ("", "")
        if not agent:
            raise ValueError(f"no agent for {role}: add --cast {role}=<agent>[:model]")
        spec = definition(agent)
        if not spec.get("enabled", True):
            raise ValueError(f"agent {agent} is disabled in the config")
        cast[role] = (agent, model or spec.get("model", ""))
    aliases = store.load_config().get("models", {}).get("aliases", {})
    for role, (agent, model) in cast.items():
        if role in board.CHECKERS:
            cast[role] = (agent, board.exact_model(model, aliases))
    producer = cast.get(flow[0], ("", ""))[1]
    for role in board.CHECKERS:
        if role in cast and board.same_model(cast[role][1], producer):
            raise ValueError(f"{role} and {flow[0]} both run {producer}; a {role} runs another model")
    return cast


def check_template(template, name="the command"):
    """ValueError when `template` is empty or uses a placeholder Pantheon does not fill."""
    if not template or not all(isinstance(part, str) for part in template):
        raise ValueError(f"{name} is a non-empty list of strings")
    for part in template:
        try:
            fields = [field for _, field, _, _ in string.Formatter().parse(part) if field is not None]
        except ValueError as e:
            raise ValueError(f"{name}: {part!r} is not a valid template: {e}") from e
        for field in fields:
            if field not in PLACEHOLDERS:
                raise ValueError(f"{name}: unknown placeholder {{{field}}}; they are {', '.join(PLACEHOLDERS)}")


def argv(template, prompt, session, model, skill=SKILL_DIR, **extra):
    """The command line of `template` with its placeholders filled.

    An item that is exactly one placeholder whose value is empty is dropped,
    with the flag before it.
    """
    values = {name: "" for name in PLACEHOLDERS}
    values.update(prompt=prompt, session=session, model=model, skill=skill, **extra)
    filled = []
    for part in template:
        bare = part[1:-1] if part.startswith("{") and part.endswith("}") else None
        if bare in values and not values[bare]:
            if filled and filled[-1].startswith("-"):
                filled.pop()
            continue
        filled.append(part.format(**values))
    return filled


def describe(command):
    """The command line for a log, with the prompt shortened."""
    return " ".join(shlex.quote(p if len(p) < 80 else p[:77] + "...") for p in command)
