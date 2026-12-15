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
    {tools}    the Claude tools for the role (permissions.py)
    {autocompact} 120000 for the coder, empty for other roles
    {sandbox}, {board}, {writable}
               the Codex sandbox of the role, the board directory it may
               write to, and the `-c` override that grants it

`[repos.<repo>.agents.<name>]` overrides the same keys for one repo. `effort`
and `profile` (strings in the agent's table) fill `{effort}` and `{profile}`:
an argv item that holds one of them is dropped, with the flag before it, when
the value is empty (`"-c", "model_reasoning_effort=\"{effort}\""`,
`"--profile", "{profile}"`). A template that does not name them ignores them.
Both are frozen with the approval (frozen.py).

Built-in Claude launches and resumes use --strict-mcp-config and
--disable-slash-commands, with --tools=Bash,Read,Edit,Write,Grep,Glob for the
coder and --tools=Bash,Read,Write for reviewer, QA and planner. Only the coder
gets --autocompact 120000. To remove this lightweight profile for a repo,
set `launch = [...]` in `[repos.<repo>.agents.claude]` without these options
and placeholders; resume is derived from that template.

`resume` is derived from `launch` when omitted; `[]` says the agent cannot
resume. `codex_home` sets CODEX_HOME for that agent.

An argv item that is exactly one placeholder with an empty value (the model
of a cast that names none, `{board}` of a coder) is dropped, with the flag
before it. `headless = false` marks an agent that only a
human joins from its own interface; `enabled = false` keeps an agent out of
any cast.

No template carries an attribution override: the rule against agent
signatures is applied by `authorship.py` when publishing. Codex 0.175 rejects
`commit_attribution` as a `-c` field, so its templates add none. The settings
generated for Claude (permissions.py) carry the empty attribution that keeps
it from signing commits and PRs.

The cast of an item maps each role of its flow to `agent` or `agent:model`,
stored in the header as `cast: coder=claude:claude-opus-5-5 reviewer=gentle`.
"""

import datetime
import json
import os
import re
import shlex
import string

from . import board, store

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


SANDBOX_OVERRIDE = 'sandbox_mode="{sandbox}"'

BUILTIN = {
    "claude": {
        "launch": ["claude", "-p", "--session-id", "{session}", "--settings", "{settings}", "--model", "{model}", "--output-format", "stream-json", "--verbose", "--strict-mcp-config", "--disable-slash-commands", "--tools={tools}", "--autocompact", "{autocompact}", "{prompt}"],
    },
    "gentle": {
        "launch": ["gentle-shell", "--", "-p", "--session-id", "{session}", "--model", "{model}", "{prompt}"],
        "resume": ["gentle-shell", "--", "-p", "--session-id", "{session}", "--model", "{model}", "{prompt}"],
    },
    "opencode": {
        "launch": ["opencode", "run", "--session", "{session}", "--model", "{model}", "{prompt}"],
        "resume": ["opencode", "run", "--session", "{session}", "--model", "{model}", "{prompt}"],
    },
    "codex": {
        "enabled": False,
        "launch": [
            "codex", "exec", "--json", "--sandbox", "{sandbox}", "--add-dir", "{board}",
            "--model", "{model}", "{prompt}",
        ],
        "resume": [
            "codex", "exec", "resume", "--json", "-c", SANDBOX_OVERRIDE, "-c", "{writable}",
            "--model", "{model}", "{session}", "{prompt}",
        ],
    },
    "antigravity": {"headless": False},
}
PLACEHOLDERS = ("prompt", "session", "model", "skill", "settings", "sandbox", "board", "writable", "effort", "profile", "tools", "autocompact")
OPTIONAL = ("effort", "profile", "tools", "autocompact")


def validate_config(repo=None):
    """ValueError when `[agents]` or `[repos.<repo>.agents]` cannot be read as agent definitions."""
    config = store.load_config()
    tables = [("agents", config.get("agents", {}))]
    if repo:
        local = config.get("repos", {})
        if not isinstance(local, dict) or not isinstance(local.get(repo, {}), dict):
            raise ValueError(f"[repos.{repo}] is a table")
        tables.append((f"repos.{repo}.agents", local.get(repo, {}).get("agents", {})))
    for name, table in tables:
        if not isinstance(table, dict) or not all(isinstance(entry, dict) for entry in table.values()):
            raise ValueError(f"[{name}] is a table of agents, each a table")
        for agent, entry in table.items():
            for key in ("launch", "resume"):
                value = entry.get(key)
                if value is not None and not (isinstance(value, list) and all(isinstance(part, str) for part in value)):
                    raise ValueError(f"[{name}.{agent}] {key} is a list of strings")
            for key in ("effort", "profile", "model", "codex_home"):
                if key in entry and not isinstance(entry[key], str):
                    raise ValueError(f"[{name}.{agent}] {key} is a string")


def definitions(repo=None):
    """Every agent: built-in defaults updated by `[agents.<name>]`, then by `[repos.<repo>.agents.<name>]`."""
    config = store.load_config()
    configured = config.get("agents", {})
    local = config.get("repos", {}).get(repo, {}).get("agents", {}) if repo else {}
    merged = {}
    for name in dict.fromkeys(list(BUILTIN) + list(configured) + list(local)):
        spec = {**{"enabled": True, "headless": True, "model": "", "launch": [], "resume": None}, **BUILTIN.get(name, {})}
        spec.update(configured.get(name, {}))
        override = local.get(name, {})
        spec.update(override)
        if "launch" in override and "resume" not in override:
            spec["resume"] = None
        for mode in ("launch", "resume"):
            template = spec.get(mode)
            if isinstance(template, list) and all(isinstance(part, str) for part in template) and any(os.path.basename(part) == "claude" for part in template):
                template = list(template)
                if "--output-format" in template:
                    at = template.index("--output-format")
                    template[at + 1:at + 2] = ["stream-json"]
                else:
                    at = template.index("{prompt}") if "{prompt}" in template else len(template)
                    template[at:at] = ["--output-format", "stream-json"]
                if "--verbose" not in template:
                    template.insert(template.index("--output-format") + 2, "--verbose")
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


def definition(name, repo=None):
    agents = definitions(repo)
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
    defaults = store.load_config().get("defaults", {}).get("cast", {})
    return parse_cast(f"{role}={agent}" for role, agent in defaults.items())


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
        if role in cast and flow[0] in board.PRODUCERS and board.same_model(cast[role][1], producer):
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
        if any(f"{{{name}}}" in part and not values[name] for name in OPTIONAL):
            if not part.startswith("-") and filled and filled[-1].startswith("-"):
                filled.pop()
            continue
        filled.append(part.format(**values))
    return filled


def describe(command):
    """The command line for a log, with the prompt shortened."""
    return " ".join(shlex.quote(p if len(p) < 80 else p[:77] + "...") for p in command)


STAMP = "%Y-%m-%dT%H:%M:%SZ"
EXCERPT = 240
BILLING_GENERIC = (
    r"insufficient[_ ](?:quota|funds|balance|credits?)",
    r"exceeded your current quota",
    r"credit balance is too low",
    r"out of (?:credits|quota)",
    r"billing (?:details|hard limit|account|issue|is not active)",
    r"(?:usage|quota|rate) limit (?:reached|exceeded|hit)",
    r"hit your (?:usage )?limit",
)
BILLING_PATTERNS = {
    "claude": (
        r"claude (?:ai )?usage limit reached",
        r"\d+-hour limit reached",
        r"you(?:'ve| have) reached your (?:usage|plan) limit",
    ),
    "codex": (r"you(?:'ve| have) hit your usage limit", r"usage_limit_reached"),
    "gentle": (r"insufficient balance", r"quota exceeded"),
    "opencode": (r"insufficient[_ ]quota", r"insufficient balance", r"credit balance"),
}


class StateError(ValueError):
    """`agents-state.json` exists and cannot be read."""


def stamp(moment=None):
    return (moment or datetime.datetime.now(datetime.timezone.utc)).strftime(STAMP)


def parse_stamp(value):
    try:
        return datetime.datetime.strptime(value, STAMP).replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def state_path():
    """`<home>/agents-state.json`: the agents that ran out of balance or quota, never the user's config.

    Each entry holds `since`, `cause`, `until` (when the warning said the
    agent frees up, or ""), `model`, `checked` and `probe_error` (the last
    lines its last probe wrote, when it failed for a reason that is not
    balance or quota, else ""). Elios marks an agent after an attempt ended
    with a billing, balance, quota or usage-limit warning in its log; clears
    it when it answers a probe, when `until` passes, or when
    another session of the agent ends well. `dispatch` launches nothing to a
    marked agent. The wordings are the documented ones of each tool, not
    captured from a real account: one that is missing here shows up as a plain
    failure and costs one retry.
    """
    return os.path.join(store.home(), "agents-state.json")


def unavailable():
    """{agent: entry} of the agents marked unavailable; StateError when the file cannot be read."""
    try:
        with open(state_path(), encoding="utf-8") as source:
            state = json.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise StateError(f"cannot read {state_path()}: {e}") from e
    if not isinstance(state, dict) or not all(isinstance(entry, dict) for entry in state.values()):
        raise StateError(f"cannot read {state_path()}: not a table of agents")
    return state


def save_unavailable(state):
    os.makedirs(store.home(), exist_ok=True)
    store.write_text(state_path(), json.dumps(state, indent=2, sort_keys=True) + "\n")


def mark_unavailable(agent, cause, until="", model="", now=None):
    state = unavailable()
    when = stamp(now)
    state[agent] = {"since": when, "cause": cause, "until": until, "model": model, "checked": when}
    save_unavailable(state)
    return state[agent]


def update_unavailable(agent, **changes):
    state = unavailable()
    if agent in state:
        state[agent].update(changes)
        save_unavailable(state)


def clear_unavailable(agent):
    state = unavailable()
    if state.pop(agent, None) is None:
        return False
    save_unavailable(state)
    return True


def probe_due(entry, recheck_minutes, now=None):
    """Whether an unavailable agent is worth probing: its release time passed, or the recheck interval did."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    until = parse_stamp(entry.get("until"))
    if until is not None:
        return now >= until
    checked = parse_stamp(entry.get("checked")) or parse_stamp(entry.get("since"))
    return checked is None or (now - checked).total_seconds() >= float(recheck_minutes) * 60


MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def clock_hour(hour, minute, meridiem):
    """The 24-hour clock of `hour`, `minute` and an am/pm `meridiem`, or None when it is not one."""
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    return None if hour > 23 or minute > 59 else hour


def release_time(text, now=None):
    """The moment a warning says the agent frees up, as a stamp, or ""."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    epoch = re.search(r"limit reached\|(\d{10})\b", text)
    if epoch:
        return stamp(datetime.datetime.fromtimestamp(int(epoch.group(1)), datetime.timezone.utc))
    iso = re.search(r"\b(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:Z|\+00:00)", text)
    if iso:
        return iso.group(1) + "Z"
    unit = r"\d+ ?(?:days?|hours?|h|minutes?|min|m|seconds?)(?![a-z])"
    relative = re.search(r"(?:try again|retry|resets?|available again) in (" + unit + r"(?:(?:\s+and\s+|\s*)" + unit + r")*)", text, re.I)
    if relative:
        seconds = 0
        for amount, name in re.findall(r"(\d+) ?(days?|hours?|h|minutes?|min|m|seconds?)(?![a-z])", relative.group(1), re.I):
            seconds += int(amount) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[name[0].lower()]
        return stamp(now + datetime.timedelta(seconds=seconds))
    dated = re.search(
        r"(?:try again|retry|resets?|available again)(?: at)?\s+(" + "|".join(MONTHS) + r")[a-z]*\.?\s+"
        r"(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}),?\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\b",
        text,
        re.I,
    )
    if dated:
        minute = int(dated.group(5) or 0)
        hour = clock_hour(int(dated.group(4)), minute, (dated.group(6) or "").lower())
        if hour is not None:
            try:
                local = now.astimezone().replace(
                    year=int(dated.group(3)),
                    month=MONTHS.index(dated.group(1).lower()[:3]) + 1,
                    day=int(dated.group(2)),
                    hour=hour,
                    minute=minute,
                    second=0,
                    microsecond=0,
                )
            except ValueError:
                return ""
            return stamp(local.astimezone(datetime.timezone.utc))
    clock = re.search(r"(?:try again|retry|resets?|available again)(?: at)? (\d{1,2})(?::(\d{2}))?\s*([ap]m)?\b", text, re.I)
    if clock:
        minute = int(clock.group(2) or 0)
        hour = clock_hour(int(clock.group(1)), minute, (clock.group(3) or "").lower())
        if hour is not None:
            local = now.astimezone().replace(hour=hour, minute=minute, second=0, microsecond=0)
            if local <= now.astimezone():
                local += datetime.timedelta(days=1)
            return stamp(local.astimezone(datetime.timezone.utc))
    return ""


def detect_billing(agent, text, now=None):
    """(cause, until) when `text` carries a billing or quota warning of `agent`, else None."""
    patterns = BILLING_PATTERNS.get(agent, ()) + BILLING_GENERIC
    for line in text.splitlines():
        if agent == "claude":
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if isinstance(event, dict) and event.get("type") == "rate_limit_event":
                info = event.get("rate_limit_info")
                if isinstance(info, dict) and info.get("status") == "rejected":
                    try:
                        until = stamp(datetime.datetime.fromtimestamp(info["resetsAt"], datetime.timezone.utc))
                    except (KeyError, TypeError, ValueError, OverflowError, OSError):
                        until = ""
                    return line.strip()[:EXCERPT], until
                continue
        if any(re.search(pattern, line, re.I) for pattern in patterns):
            return line.strip()[:EXCERPT], release_time(line, now) or release_time(text, now)
    return None


def failure_excerpt(text, lines=3):
    """The last `lines` non-empty lines an attempt wrote, as one excerpt, or ""."""
    kept = [line.strip()[:EXCERPT] for line in text.splitlines() if line.strip()]
    return " | ".join(kept[-lines:])


def read_log(path, offset=0):
    """What an attempt wrote to its log from `offset`, or ""."""
    try:
        with open(path, "rb") as source:
            source.seek(offset or 0)
            return source.read().decode("utf-8", errors="replace")
    except (OSError, TypeError):
        return ""
