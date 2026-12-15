"""The turn rules of an item, with no file access.

An item follows a flow: the roles that act on it in order, after which the
turn goes to the human. A change defaults to `coder,reviewer,qa` and a plan
to `planner,reviewer`. A flow may also consist of one checker. Otherwise its first role produces the work; a review
that asks for changes (`CHANGES_REQUESTED`, `FAILED`) gives the turn back to
it, `NEEDS_DECISION` gives it to the human, and anything else moves it to the
next role of the flow. An agent may always escalate to the human instead;
the human may hand the turn to anyone.

Only the role named in `next` may post, except the human, who may always
post. A review that asks for changes hands the turn to the human instead when
the round limit is reached or when it repeats the previous findings. A plan is
approved only by the human; approving it records `approved_version` and leaves
the turn with the human. The reviewer and the QA of an item run a model other
than the one its coder ran.

In an item whose plan has an orchestrator, the operational hand-overs (the
round limit, repeated findings, an agent that escalates to it) go to the
`orchestrator` instead of the human, and `resume_role` keeps the role the
turn came from; the orchestrator gives it back to that role or to the human.
`NEEDS_DECISION` and an agent's escalation to the human stay the human's.
"""

import datetime
import json
import re

ROLES = ("human", "orchestrator", "planner", "coder", "designer", "reviewer", "qa")
FLOW_ROLES = ("planner", "coder", "designer", "reviewer", "qa")
BUILDERS = ("coder", "designer")
PRODUCERS = ("planner", *BUILDERS)
CHECKERS = ("reviewer", "qa")
PLAN_WRITERS = ("planner", "coder", "human")
DEFAULT_FLOWS = {"change": ("coder", "reviewer", "qa"), "plan": ("planner", "reviewer")}
ROLE_VERDICTS = {
    "reviewer": ("APPROVED", "CHANGES_REQUESTED", "NEEDS_DECISION"),
    "qa": ("PASSED", "FAILED", "NEEDS_DECISION"),
    "human": ("APPROVED", "CHANGES_REQUESTED", "NEEDS_DECISION", "PASSED", "FAILED"),
}
VERDICTS = ROLE_VERDICTS["human"]
SENDS_BACK = ("CHANGES_REQUESTED", "FAILED")


def now_stamp(now=None):
    moment = now or datetime.datetime.now(datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_flow(value, kind="change"):
    """The flow as a tuple of roles, validated; "" or None gives the kind's default."""
    if not value:
        return DEFAULT_FLOWS[kind]
    flow = tuple(r.strip() for r in value.split(",") if r.strip())
    unknown = [r for r in flow if r not in FLOW_ROLES]
    if unknown:
        raise ValueError(f"flows use {', '.join(FLOW_ROLES)}, not {', '.join(unknown)}")
    if len(set(flow)) != len(flow):
        raise ValueError("a flow names each role once")
    if not flow or (flow[0] not in PRODUCERS and not (len(flow) == 1 and flow[0] in CHECKERS)):
        raise ValueError(f"a flow starts with {' or '.join(PRODUCERS)}, or contains one checker")
    if any(r in PRODUCERS for r in flow[1:]):
        raise ValueError("a flow has one producer, first")
    return flow


def flow_of(header):
    return parse_flow(header.get("flow"), header.get("kind", "change"))


def new_item(item, repo, title, max_rounds, now=None, flow=None, kind="change", **fields):
    """The header of an item at turn 0, with the first role of its flow to act."""
    roles = parse_flow(flow, kind)
    stamp = now_stamp(now)
    header = {
        "item": item,
        "repo": repo,
        "kind": kind,
        "title": title or "",
        "flow": ",".join(roles),
        "turn": "0",
        "next": roles[0],
        "round": "1",
        "max_rounds": str(max_rounds),
        "verdict": "",
        "findings": "",
        "reason": "",
        "created": stamp,
        "updated": stamp,
    }
    header.update({k: "" if v is None else str(v) for k, v in fields.items()})
    return header


def new_plan(item, repo, title, max_rounds, now=None, flow=None):
    header = new_item(item, repo, title, max_rounds, now, flow=flow, kind="plan")
    header.update({"plan_version": "0", "approved_version": ""})
    return header


def plan_approved(header):
    version = header.get("plan_version", "0")
    return version != "0" and header.get("approved_version") == version


def findings_of(value):
    return sorted({f.strip() for f in (value or "").split(",") if f.strip()})


def same_model(a, b):
    """Whether two model names are the same model, ignoring provider prefix and thinking level."""

    def bare(name):
        return (name or "").strip().lower().rsplit("/", 1)[-1].split(":", 1)[0]

    return bool(bare(a)) and bare(a) == bare(b)


def exact_model(name, aliases=None):
    """Resolve ambiguous family aliases only through an explicit exact mapping."""
    name = (name or "").strip()
    if not name:
        raise ValueError("a checker needs an explicit model")
    bare = name.lower().rsplit("/", 1)[-1].split(":", 1)[0]
    if bare in ("opus", "sonnet", "haiku"):
        resolved = (aliases or {}).get(bare, "")
        if not resolved or resolved.lower().rsplit("/", 1)[-1].split(":", 1)[0] in ("opus", "sonnet", "haiku"):
            raise ValueError(f"model alias {name!r} needs an exact [models.aliases] mapping")
        return resolved
    return name


def posts(history):
    """Yield role and generated metadata from turn records, excluding notes and prose."""
    for section in re.split(r"(?m)^## ", history):
        title, _, body = section.partition("\n")
        match = re.match(r"turn \d+ · (\w+)(?:@| |$)", title)
        if not match:
            continue
        metadata = {}
        for line in body.lstrip("\n").splitlines():
            if not line.startswith("- "):
                break
            key, sep, value = line[2:].partition(": ")
            if sep:
                metadata.setdefault(key, []).append(value)
        yield match.group(1), metadata


def coder_models(header, history):
    models = [header.get("coder_model", "")]
    for role, metadata in posts(history):
        if role in BUILDERS:
            models.extend(metadata.get("model", []))
            models.extend(value.partition(":")[2] for value in metadata.get("helper", []))
    return [model for model in models if model]


def check_model(header, history, role, model, aliases=None):
    if role not in CHECKERS:
        return
    model = exact_model(model, aliases)
    for producer in coder_models(header, history):
        if same_model(model, producer):
            raise PermissionError(f"the coder of {header.get('item')} ran {producer}; a {role} runs another model")


def previous_rejection(history, role):
    previous = []
    for author, metadata in posts(history):
        if author == role and any(value in SENDS_BACK for value in metadata.get("verdict", [])):
            previous = findings_of(",".join(metadata.get("findings", [])))
    return previous


def flow_next(header, role, verdict):
    """The role the flow hands the turn to after `role` posts `verdict`."""
    flow = flow_of(header)
    if verdict == "NEEDS_DECISION":
        return "human"
    if verdict in SENDS_BACK:
        return flow[0] if flow[0] in PRODUCERS else "human"
    if role in flow:
        index = flow.index(role)
        return flow[index + 1] if index + 1 < len(flow) else "human"
    return "human"


def next_role(header, role, wanted, verdict, findings, history="", operator="human"):
    """The role that posts next, and why the human (or the `operator`) takes over when it does.

    The human goes where it says; with a verdict and no --next it follows the
    flow, and with neither the turn stays where it was (an answer in place).
    An agent follows the flow, or escalates with `wanted` = human or the
    operator. The orchestrator gives a turn back to the role it came from or
    hands it to the human.
    """
    computed = flow_next(header, role, verdict)
    if role == "human":
        if wanted:
            return wanted, ""
        return (computed if verdict else header.get("next") or computed), ""
    if role == "orchestrator":
        back = header.get("resume_role") or flow_of(header)[0]
        if wanted and wanted not in (back, "human"):
            raise ValueError(f"the orchestrator gives this turn back to {back} or hands it to the human, not {wanted}")
        return wanted or back, ""
    escalations = ("human", operator)
    if wanted and wanted != computed and wanted not in escalations:
        raise ValueError(f"the flow hands the turn to {computed}, not {wanted}; only the human redirects")
    if wanted in escalations and computed != wanted:
        return wanted, "escalated"
    if verdict not in SENDS_BACK:
        return computed, ""
    if int(header.get("round", "1")) >= int(header.get("max_rounds", "3")):
        return operator, "round limit reached"
    previous = previous_rejection(history, role)
    if findings and previous == findings:
        return operator, "the review repeats the previous findings"
    return computed, ""


def check_open(header):
    if header.get("closed"):
        raise ValueError(f"{header.get('item', 'item')} is closed: {header['closed']}")


def check_claim(header, role, session_id, live_holder, model=None, history="", aliases=None):
    """Refuse a session acting on an item that is not its turn, that another live session holds,
    or whose coder ran the same model.

    `live_holder` is the id of the live session holding the item, or "".
    """
    check_open(header)
    if role == "human":
        return
    if header.get("next") != role:
        raise PermissionError(f"it is {header.get('next')}'s turn, not {role}'s")
    if live_holder and live_holder != session_id:
        raise PermissionError(f"{header.get('item')} is held by session {live_holder}")
    check_model(header, history, role, model, aliases)


def signature(role, agent=None, session_id=None):
    """How a post names its author: `coder@claude [s-1a2b3c]`, or the bare role."""
    name = f"{role}@{agent}" if agent else role
    return f"{name} [{session_id}]" if session_id else name


def check_verdict(role, verdict):
    if not verdict:
        return
    allowed = ROLE_VERDICTS.get(role, ())
    if verdict not in allowed:
        if not allowed:
            raise ValueError(f"a {role} posts no verdict; escalate with --next human")
        raise ValueError(f"a {role} posts {', '.join(allowed)}, not {verdict}")


POST_SECTIONS = {
    "coder": ("Qué hice", "Por qué", "Cómo lo probé"),
    "designer": ("Qué hice", "Por qué", "Cómo lo probé"),
    "reviewer": ("Fallos", "Observaciones"),
    "qa": ("Fallos", "Observaciones"),
}


def check_description(role, text, findings=()):
    """Require the role's headings and the key of every declared finding."""
    matches = list(re.finditer(r"(?m)^#{1,6} +([^\n]+?) *#* *$", text))
    headings = [match.group(1) for match in matches]
    for section in POST_SECTIONS.get(role, ()):
        if section not in headings:
            raise ValueError(f"missing section: {section}")
    if role in CHECKERS:
        start = next(match.end() for match in matches if match.group(1) == "Fallos")
        end = next((match.start() for match in matches if match.start() > start and match.group(1) == "Observaciones"), len(text))
        failures = text[start:end]
        for key in findings:
            if key and not re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", failures):
                raise ValueError(f"Fallos needs finding key: {key}")


SECTIONS = re.compile(r"(?m)(?=^## (?:turn \d+ ·|note ·|usage ·))")
INSTRUCTION = re.compile(r"## note · (human|orchestrator)\b[^\n]* · \d{4}-\d\d-\d\dT[\d:]+Z[ \t]*\n")
APPROVAL_NOTES = ("Approved for dispatch.", "Plan approved with mandate.")


def instructions(history):
    """[(index, section)] of the notes of the human and the orchestrator that carry words for the agents.

    Keyed notes (`alert`, `crash`, `batch`, `delivery`) and approval notes are left out.
    """
    found = []
    for index, section in enumerate(SECTIONS.split(history)):
        match = INSTRUCTION.match(section)
        if match and not section[match.end() :].strip().startswith(APPROVAL_NOTES) and section[match.end() :].strip():
            found.append((index, section.rstrip()))
    return found


def has_description(header, history):
    """Whether the item carries its task: a note of the human or the orchestrator, or a plan's text."""
    if header.get("kind") == "plan" and header.get("plan_version", "0") != "0":
        return True
    return bool(instructions(history))


def notes_since(history, role):
    """Human and orchestrator instructions since the role's last turn, oldest first."""
    sections = SECTIONS.split(history)
    turn = re.compile(r"## turn \d+ · " + re.escape(role) + r"(?:@| )")
    last = max((index for index, section in enumerate(sections) if turn.match(section)), default=-1)
    notes = dict(instructions(history))
    external_turn = re.compile(r"## turn \d+ · (?:human|orchestrator)(?:@| )")
    return [section.rstrip() for index, section in enumerate(sections)
            if index > last and (index in notes or external_turn.match(section))]


def brief_history(history):
    """Keep instructions and human decisions, plus the latest turn of every agent role."""
    latest = {}
    notes = dict(instructions(history))
    sections = SECTIONS.split(history)
    for index, section in enumerate(sections):
        match = re.match(r"## turn \d+ · (\w+)(?:@| )", section)
        if match:
            latest[match.group(1)] = index
    human_turn = re.compile(r"## turn \d+ · (?:human|orchestrator)(?:@| )")
    merge_conflict = re.compile(r"## note · elios · [^\n]+ · merge-conflict\n")
    kept = [section.rstrip() for index, section in enumerate(sections)
            if index in notes or index in latest.values() or human_turn.match(section) or merge_conflict.match(section)]
    return "\n\n".join(kept) + "\n"


def apply_post(
    header,
    history,
    role,
    wanted,
    text,
    commit=None,
    verdict=None,
    findings=None,
    now=None,
    agent=None,
    session_id=None,
    model=None,
    live_holder="",
    helpers=None,
    aliases=None,
    operator="human",
    stage=None,
    commit_message="",
):
    """Return the header and history after `role` posts `text`.

    `wanted` is the role the poster names with --next, or None to follow the
    flow. `operator` takes the operational hand-overs: `orchestrator` in an
    item under a mandate. The post releases the item: whoever takes the next
    turn claims it. `stage` and `commit_message` are a coder's request that
    Pantheon make the commit itself: it waits in the header until Elios
    records the SHA, so no checker runs before a real commit exists.
    """
    if role not in ROLES or (wanted and wanted not in ROLES):
        raise ValueError(f"roles are {', '.join(ROLES)}")
    check_verdict(role, verdict)
    check_claim(header, role, session_id, live_holder, model, history, aliases)
    if not text.strip():
        raise ValueError("a post needs text")
    if role in CHECKERS and not verdict and wanted not in ("human", operator):
        raise ValueError(f"a {role} needs --verdict unless escalating with --next {operator}")
    if header.get("kind") == "plan" and (commit or stage):
        raise ValueError("a plan post carries no commit")
    if commit and stage:
        raise ValueError("post with --commit or with --stage, not both")
    if stage and role not in BUILDERS:
        raise ValueError("only a coder or designer asks Pantheon to make its commit")
    if helpers and role != "coder":
        raise ValueError("only a coder declares helpers")
    found = findings_of(",".join(findings or []))
    following, reason = next_role(header, role, wanted, verdict, found, history, operator)
    back = ""
    if following == "orchestrator" and role != "orchestrator":
        back = role if reason == "escalated" else flow_next(header, role, verdict)
    approves_plan = role == "human" and verdict == "APPROVED" and header.get("kind") == "plan"
    if approves_plan:
        if header.get("plan_version", "0") == "0":
            raise ValueError("the plan has no text yet; write it with `plan`")
        following = "human"
    header = dict(header)
    turn = int(header.get("turn", "0")) + 1
    if role in PRODUCERS and header.get("verdict") in SENDS_BACK:
        header["round"] = str(int(header.get("round", "1")) + 1)
    stamp = now_stamp(now)
    header.update({"turn": str(turn), "next": following, "reason": reason, "updated": stamp, "holder": ""})
    if back:
        header["resume_role"] = back
    else:
        header.pop("resume_role", None)
    if role in BUILDERS and (stage or (commit and commit != header.get("commit"))):
        for checker in CHECKERS:
            header.pop(f"{checker}_commit", None)
            header.pop(f"{checker}_verdict", None)
        header.update(verdict="", findings="")
    if verdict == "PASSED" and role == "qa" and header.get("kind", "change") != "plan":
        if not header.get("commit"):
            raise ValueError("PASSED requires a current commit")
        if "reviewer" in flow_of(header) and (header.get("reviewer_commit") != header["commit"] or header.get("reviewer_verdict") != "APPROVED"):
            raise ValueError("PASSED requires APPROVED review on the current commit")
    if commit:
        header["commit"] = commit
    if stage:
        header["pending_commit"] = json.dumps(list(stage))
        header["pending_message"] = commit_message
    elif role in BUILDERS:
        header.pop("pending_commit", None)
        header.pop("pending_message", None)
    if role in BUILDERS and model:
        header["coder_model"] = model
    if role in CHECKERS or (role == "human" and verdict):
        header["verdict"] = verdict or ""
        header["findings"] = ",".join(found)
    if role in CHECKERS and verdict and header.get("kind", "change") != "plan":
        header[f"{role}_commit"] = header.get("commit", "")
        header[f"{role}_verdict"] = verdict
        final = ((role == "qa" and verdict == "PASSED") or
                 (role == "reviewer" and verdict == "APPROVED" and "qa" not in flow_of(header)))
        if following == "human" and not reason and role == flow_of(header)[-1] and final and not header.get("mr"):
            header["pending_pr"] = "1"
    if approves_plan:
        header["approved_version"] = header["plan_version"]
    details = [f"model: {model}"] if model else []
    if commit:
        details.append(f"commit: {commit}")
    if stage:
        details.append(f"pending commit: {', '.join(stage)}")
    for helper in helpers or []:
        details.append(f"helper: {helper}")
    if role in CHECKERS and verdict and header.get("commit") and not commit:
        details.append(f"commit: {header['commit']}")
    if verdict:
        details.append(f"verdict: {verdict}")
    if found:
        details.append(f"findings: {', '.join(found)}")
    if reason:
        details.append(f"handed to the {following}: {reason}")
    meta = "".join(f"- {d}\n" for d in details)
    title = f"## turn {turn} · {signature(role, agent, session_id)} → {following} · {stamp}"
    post = f"\n{title}\n\n{meta}{chr(10) if meta else ''}{text.strip()}\n"
    return header, history.rstrip("\n") + "\n" + post


def apply_note(header, history, role, text, now=None, agent=None, session_id=None, key=None):
    """Append a note that takes no turn: the turn, holder and verdict stay as they are.

    A `key` (`alert`, `crash`) ends the title: `## note · elios · STAMP · alert`.
    """
    check_open(header)
    if not text.strip():
        raise ValueError("a note needs text")
    header = dict(header)
    stamp = now_stamp(now)
    header["updated"] = stamp
    title = f"## note · {signature(role, agent, session_id)} · {stamp}" + (f" · {key}" if key else "")
    return header, history.rstrip("\n") + f"\n\n{title}\n\n{text.strip()}\n"


def keyed_notes(history, key):
    """[(stamp, author, text)] of the notes whose title ends in `· key`, oldest first."""
    found = []
    pattern = re.compile(r"## note · (.+?) · (\d{4}-\d\d-\d\dT[\d:]+Z) · " + re.escape(key) + r"$")
    for section in re.split(r"(?m)^(?=## )", history):
        title, _, body = section.partition("\n")
        match = pattern.match(title.strip())
        if match:
            found.append((match.group(2), match.group(1), body.strip()))
    return found


def apply_plan(header, role, now=None, session_id=None, live_holder=""):
    """The header of a plan after `role` replaces its text, bumping its version.

    Until it is approved, the plan is written on the writer's turn (the human
    writes any time). Revising an approved plan reopens it: the turn goes to
    whoever revised it and it needs a new approval. A coder that reopens a
    plan is outside the plan's flow, so its post hands the plan to the human.
    """
    if header.get("kind") != "plan":
        raise ValueError(f"{header.get('item')} is not a plan")
    if role not in PLAN_WRITERS:
        raise ValueError(f"plans are written by {', '.join(PLAN_WRITERS)}")
    reopens = plan_approved(header)
    if not reopens:
        check_claim(header, role, session_id, live_holder)
    header = dict(header)
    header["plan_version"] = str(int(header.get("plan_version", "0")) + 1)
    header["updated"] = now_stamp(now)
    if reopens:
        header.update({"next": role, "verdict": "", "findings": "", "reason": ""})
    return header


def ready(header, role, after_turn):
    """Whether `role` holds the turn of the item at a turn past `after_turn`."""
    try:
        turn = int(header.get("turn", "0"))
    except ValueError:
        return False
    return not header.get("closed") and header.get("next") == role and turn > after_turn


def last_post(history):
    """The last turn and any notes after it."""
    start = history.rfind("\n## turn ")
    if start < 0:
        return history.strip()
    return history[start:].strip()
