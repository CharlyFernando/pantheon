"""The orchestrator's mandate: who it is, the cast rule, and what it may do.

The human approves a plan with `approve PLAN --orchestrator agent:model
--cast-rule RULE`. The rule names the coder of each difficulty and an ordered
list of checkers:

    baja=gentle:deepseek/deepseek-flash media=codex:gpt-6.1-sol alta=claude:claude-sonnet-5-5
    muy-alta=claude:claude-opus-5-5 checkers=codex:gpt-6.1-sol,claude:claude-sonnet-5-5

The reviewer and the QA of a step take the first checker whose model is not
one the step's coder ran: the coders of every level the step went through,
the models of the coder's posts and the helpers it declared. The plan header
keeps the mandate (`orchestrator`, `cast_rule`) and the commit the steps start
from (`base`).

Inside its plan the orchestrator, a session of the role `orchestrator` whose
agent and model are the ones the mandate names, may open and approve steps
with the cast of the rule, relaunch an agent, give one extra round per step,
move the coder one level up the rule when the turn failed, and give a turn it
received back to the role it came from. Each of those actions leaves an
`alert` note («falló X porque Y; decidí Z; sigo») and a desktop notice. An
action outside the rule is refused; the second extra round and a level past
the top of the rule hand the item to the human. Approving or changing the
plan and the rule, push, PR, merge and deploy stay the human's.
"""

import secrets

from . import agents, board, plans, store

CHECKERS_KEY = "checkers"


class Refused(PermissionError):
    """An action outside the mandate; `to_human` says the item went to the human."""

    def __init__(self, message, to_human=False):
        super().__init__(message)
        self.to_human = to_human


def parse_member(value, what):
    agent, sep, model = (value or "").partition(":")
    if not sep or not agent.strip() or not model.strip():
        raise ValueError(f"{what} is agent:model with an explicit model, not {value!r}")
    return agent.strip(), model.strip()


def parse_rule(text):
    """{"coder": {level: (agent, model)}, "checkers": [(agent, model)]} from a rule; ValueError when malformed."""
    coder, checkers = {}, []
    for token in (text or "").split():
        key, sep, value = token.partition("=")
        if not sep or not value:
            raise ValueError(f"cast rule entries are level=agent:model or checkers=a:m,b:m, not {token!r}")
        if key == CHECKERS_KEY:
            checkers = [parse_member(part, "a checker") for part in value.split(",") if part]
            continue
        level = plans.level_of(key.replace("_", "-"))
        if level not in plans.LEVELS:
            raise ValueError(f"cast rule levels are {', '.join(plans.LEVELS)}, not {key!r}")
        coder[level] = parse_member(value, f"the coder of {level}")
    if not coder:
        raise ValueError("the cast rule names no coder: give level=agent:model")
    if not checkers:
        raise ValueError("the cast rule names no checkers: give checkers=agent:model,...")
    return {"coder": coder, "checkers": checkers}


def format_rule(rule):
    levels = [f"{level}={':'.join(rule['coder'][level])}" for level in plans.LEVELS if level in rule["coder"]]
    return " ".join(levels + [f"{CHECKERS_KEY}=" + ",".join(f"{a}:{m}" for a, m in rule["checkers"])])


def aliases():
    return store.load_config().get("models", {}).get("aliases", {})


def validate_rule(rule):
    """Every agent of the rule exists and is enabled, and every checker model is exact."""
    for agent, _ in list(rule["coder"].values()) + rule["checkers"]:
        if not agents.definition(agent).get("enabled", True):
            raise ValueError(f"agent {agent} is disabled in the config")
    rule["checkers"] = [(agent, board.exact_model(model, aliases())) for agent, model in rule["checkers"]]
    return rule


def checker_for(rule, coder_models):
    """The first checker whose model is none of `coder_models`; ValueError when every one is."""
    for agent, model in rule["checkers"]:
        if not any(board.same_model(model, used) for used in coder_models):
            return agent, model
    raise ValueError(f"every checker of the rule runs a model of the coder ({', '.join(coder_models)})")


def levels_between(rule, start, current):
    """The levels of the rule from `start` up to `current`, both included."""
    order = [level for level in plans.LEVELS if level in rule["coder"]]
    if start not in order or current not in order:
        return [current] if current in order else []
    return order[order.index(start) : order.index(current) + 1]


def level_above(rule, level):
    order = [name for name in plans.LEVELS if name in rule["coder"]]
    if level not in order or order.index(level) + 1 >= len(order):
        return None
    return order[order.index(level) + 1]


def cast_for(rule, flow, start, level, used=()):
    """The cast of a step at `level` that began at `start`: the coder of the level and a checker for the rest."""
    if level not in rule["coder"]:
        raise ValueError(f"the cast rule has no coder for {level or 'a step without difficulty'}")
    coders = [rule["coder"][name][1] for name in levels_between(rule, start, level)]
    checker = checker_for(rule, [*coders, *used])
    cast = {}
    for role in flow:
        cast[role] = rule["coder"][level] if role in board.PRODUCERS else checker
    return cast


def check_steps(rule, steps, flow=board.DEFAULT_FLOWS["change"]):
    """Refuse a plan whose steps the rule does not cover: no difficulty, a difficulty with no coder, or no checker."""
    for number, step in steps.items():
        level = getattr(step, "difficulty", "")
        if not level:
            raise ValueError(f"step {number} has no Dificultad: (baja, media, alta or muy alta)")
        if level not in rule["coder"]:
            raise ValueError(f"step {number} is {level}, and the cast rule has no coder for {level}")
        cast_for(rule, flow, level, level)


def plan_of(slug, header):
    """The header of the plan an item belongs to (the item itself for a plan), or None."""
    if header.get("kind") == "plan":
        return header
    if not header.get("plan"):
        return None
    try:
        return store.read(slug, header["plan"])[0]
    except (OSError, ValueError):
        return None


def mandate_of(slug, header):
    """The approved plan header whose mandate covers the item, or None."""
    plan = plan_of(slug, header)
    if plan and plan.get("orchestrator") and plan.get("cast_rule") and board.plan_approved(plan):
        return plan
    return None


def named(plan_header, record):
    agent, _, model = plan_header.get("orchestrator", "").partition(":")
    return bool(record) and record.get("agent") == agent and board.same_model(record.get("model", ""), model)


def require(slug, header, record):
    """The mandate plan of the item when `record` is its orchestrator; Refused otherwise."""
    if not record or record.get("role") != "orchestrator":
        raise Refused("only an orchestrator session acts under a mandate")
    plan = mandate_of(slug, header)
    if not plan:
        raise Refused(f"{header.get('item')} is in no approved plan with an orchestrator")
    if not named(plan, record):
        raise Refused(
            f"the mandate of {plan.get('item')} names {plan.get('orchestrator')}, "
            f"not {record.get('agent')}:{record.get('model', '')}"
        )
    return plan


def item_level(header):
    return header.get("level") or header.get("difficulty", "")


def item_cast(plan_header, header, history):
    """The cast the rule gives the item at its current level."""
    rule = parse_rule(plan_header["cast_rule"])
    used = board.coder_models(header, history)
    return cast_for(rule, board.flow_of(header), header.get("difficulty", ""), item_level(header), used)


def same_cast(given, wanted):
    """Whether each role of `given` has the agent and model of `wanted`."""
    for role, (agent, model) in given.items():
        expected = wanted.get(role)
        if not expected or expected[0] != agent or not board.same_model(model, expected[1]):
            return False
    return True


def reopen(header, role):
    """Give the turn to `role` under a new approval id, so Elios launches it as a new attempt."""
    header.update(
        next=role, reason="", resume_role="", holder="", approval=secrets.token_hex(4), updated=board.now_stamp()
    )
    return header


def resume_role(header):
    return header.get("resume_role") or board.flow_of(header)[0]


def to_human(header, reason):
    header.update(next="human", reason=reason, resume_role="", holder="", updated=board.now_stamp())
    return header


def alert_text(failed, because, decided):
    return f"falló {failed} porque {because}; decidí {decided}; sigo"


def alert(slug, name, record, failed, because, decided, author="orchestrator"):
    """Leave the `alert` note of an action of the orchestrator and send the desktop notice."""
    from . import elios

    text = alert_text(failed, because, decided)
    with store.locked(slug):
        header, history = store.read(slug, name)
        header, history = board.apply_note(
            header,
            history,
            author,
            text,
            agent=record.get("agent") if record else None,
            session_id=record.get("id") if record else None,
            key="alert",
        )
        store.write(slug, name, header, history)
    elios.notify(f"{slug}/{name}: orchestrator", text)
    return text
