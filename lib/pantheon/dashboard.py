"""`status PLAN`: every step of a plan with who plays it, its round, verdict, alerts and tokens.

Tokens come from the `usage` lines of each item, one per session and
attempt. Each line already holds the delta of its attempt (usage.capture
subtracts what a resumed conversation had counted before), so the sum per
item and role counts each token once; a repeated line of the same session
and attempt is counted once too.
"""

import re

from . import agents, board, plans, sessions, usage

USAGE_LINE = re.compile(r"(?m)^## usage · (s-[0-9a-f]+) · intento (\d+) · post [^:]*: (.*)$")


def usage_lines(history):
    """{(session, attempt): {field: int or None}} of an item's usage lines."""
    found = {}
    for session_id, attempt, values in USAGE_LINE.findall(history):
        counters = {}
        for pair in values.split(","):
            field, _, value = pair.strip().partition("=")
            if field in usage.FIELDS:
                counters[field] = int(value) if value.isdigit() else None
        found.setdefault((session_id, int(attempt)), counters)
    return found


def tokens_by_role(history):
    """{role: {field: total or None}}; a field no attempt measured stays None."""
    roles = {}
    known = {}
    for (session_id, _), counters in usage_lines(history).items():
        if session_id not in known:
            record = sessions.load(session_id) or {}
            known[session_id] = record.get("role", "?")
        totals = roles.setdefault(known[session_id], {field: None for field in usage.FIELDS})
        for field in usage.FIELDS:
            if counters.get(field) is not None:
                totals[field] = (totals[field] or 0) + counters[field]
    return roles


def total(totals):
    values = [totals[field] for field in ("input", "output") if totals.get(field) is not None]
    return sum(values) if values else None


def number(value):
    return "sin datos" if value is None else str(value)


def who(cast, role):
    if role not in cast:
        return ""
    agent, model = cast[role]
    return f"{agent}:{model}" if model else agent


def report(slug, plan_name, plan_header, items):
    """The lines of the dashboard; `items` are (name, header, history) of the plan's repo."""
    lines = [
        f"===== status {slug}/{plan_name} v{plan_header.get('plan_version', '0')} "
        f"({'approved' if board.plan_approved(plan_header) else 'not approved'}) ====="
    ]
    if plan_header.get("orchestrator"):
        lines.append(f"orchestrator: {plan_header['orchestrator']}")
        lines.append(f"cast rule: {plan_header.get('cast_rule', '')}")
        lines.append(f"base: {plan_header.get('base', '')}")
    histories = {name: history for name, _, history in items}
    lines.append(f"plan alerts: {len(board.keyed_notes(histories.get(plan_name, ''), 'alert'))}")
    difficulties = plans.read_difficulties(plan_header.get("difficulties"))
    rows, spent = [], []
    pairs = [(name, header) for name, header, _ in items]
    for step, _, name, state, _ in plans.step_states(plan_header, pairs):
        header = dict(pairs).get(name, {})
        history = histories.get(name, "")
        try:
            cast = agents.parse_cast(header.get("cast", ""))
        except ValueError:
            cast = {}
        roles = tokens_by_role(history)
        item_total = [total(t) for t in roles.values() if total(t) is not None]
        rows.append(
            (
                str(step),
                header.get("level") or difficulties.get(step, ""),
                name,
                state,
                header.get("next", ""),
                who(cast, "coder"),
                who(cast, "reviewer"),
                who(cast, "qa"),
                header.get("round", "") and f"{header.get('round')}/{header.get('max_rounds', '')}",
                header.get("verdict", ""),
                str(len(board.keyed_notes(history, "alert"))) if name else "",
                str(sum(item_total)) if item_total else ("sin datos" if roles else ""),
            )
        )
        for role, totals in sorted(roles.items()):
            spent.append((name, role, *(number(totals[field]) for field in usage.FIELDS)))
    columns = ("STEP", "LEVEL", "ITEM", "STATE", "NEXT", "CODER", "REVIEWER", "QA", "ROUND", "VERDICT", "ALERTS", "TOKENS")
    lines += table(columns, rows) if rows else ["no steps: write them as a numbered list under ## Steps"]
    if spent:
        lines.append("")
        lines += table(("ITEM", "ROLE", "INPUT", "OUTPUT", "CACHE_READ", "CACHE_WRITE"), spent)
    return lines


def table(columns, rows):
    widths = [max(len(str(row[i])) for row in [columns] + rows) for i in range(len(columns))]
    return ["  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in [columns] + rows]
