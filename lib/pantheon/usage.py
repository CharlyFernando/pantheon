"""Normalized token usage per attempt, attributable to item, turn, role and model.

Every attempt (a headless launch, or the stretch of an interactive session
between two of its posts) becomes one entry of the session record's `usage`
list and one idempotent `## usage` line in the item's history. An entry keeps:

- who: repo, item, turn, attempt, session, role, agent, model, harness session;
- where the numbers came from: `source` (`json` of the launch log,
  `transcript` of the harness session files, or `none`), the `interval` they
  cover and `coverage` (`complete`, `incomplete` or `none`) with the `gaps`
  that explain anything less than complete;
- what: `tokens` (input = NOT cached, output, cache_read, cache_write), plus
  `thinking` (a breakdown already inside output, never added to it),
  `requests`, `context` (first and max prompt size), `cache_write_ttl`,
  `cost_reported`, `rate_limits` and `by_model`.

One source per attempt: the transcript when it holds events of the interval,
otherwise the JSON of the log; never both summed. A counter that could not
be measured stays None ("sin datos"): it is never turned into zero, and a
counter that restarted or a file that is truncated or corrupt is reported as
a gap instead of being hidden.

`report` turns those entries into the usage model shared by the text form and
`usage --json` (schema 1, documented in the README): `groups` by UTC day,
item, plan, role and agent:model; `items` with every attempt of an item; and
`cohorts`, one per plan, with cost per `PASSED`, success, rounds and retries
as numerator and denominator. Prices come only from `[prices]`; a category
without a rate is `sin precio` and an unreported counter is `sin datos`, and
either keeps a total from being presented as complete.
"""

import datetime
import glob
import json
import os
import re

from . import prices, sessions, store

FIELDS = ("input", "output", "cache_read", "cache_write")
USAGE_SCHEMA = 1
REQUIRED = ("input", "output", "cache_read")
SCHEMA = 1

TRANSCRIPTS = {
    "claude": ("~/.claude/projects/*/{session}.jsonl",),
    "codex": ("~/.codex/sessions/**/*{session}.jsonl",),
    "pi": ("~/.gentle-shell/agent/sessions/*/*{session}.jsonl",),
}
KINDS = {"claude": "claude", "codex": "codex", "gentle": "pi", "pi": "pi"}


def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def parse_time(value):
    """An aware UTC datetime from an ISO string or an epoch (s or ms), or None."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.datetime.fromtimestamp(value / 1000 if value > 1e11 else value, datetime.timezone.utc)
        moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def read_events(path, offset=0):
    """(events, problems) of a JSON-lines file; a bad last line is truncated, any other is corrupt."""
    try:
        with open(path, "rb") as source:
            source.seek(offset)
            data = source.read().decode("utf-8", errors="replace")
    except (OSError, TypeError):
        return [], {"ilegible"}
    lines = [line for line in data.split("\n") if line.strip()]
    events, problems = [], set()
    for number, line in enumerate(lines):
        try:
            event = json.loads(line)
        except ValueError:
            problems.add("truncado" if number == len(lines) - 1 and not data.endswith("\n") else "corrupto")
            continue
        if isinstance(event, dict):
            events.append(event)
    return events, problems


class Tally:
    """Sums per field; a field no event reported stays None."""

    def __init__(self):
        self.values = {}
        self.absent = {}

    def add(self, field, value):
        if count(value) is not None:
            self.values[field] = self.values.get(field, 0) + value
        else:
            self.absent[field] = self.absent.get(field, 0) + 1

    def get(self, field):
        return self.values.get(field)

    def partial(self, field):
        """Whether some events reported the field and others did not: the sum would be a lower bound."""
        return field in self.values and self.absent.get(field, 0) > 0


def log_measurement(log_path, offset=0):
    """What the JSON events of this attempt's slice of the launch log report, or None.

    `counters` use the four FIELDS with input NOT cached. `cumulative` is
    true for Codex (counters of the whole conversation).
    """
    events, _ = read_events(log_path, offset)
    found = None
    rate = None
    for event in events:
        for key in ("rate_limits", "rate_limit_info"):
            if isinstance(event.get(key), dict):
                rate = event[key]
        usage = event.get("usage")
        if not isinstance(usage, dict) or event.get("type") not in ("turn.completed", "result"):
            continue
        codex = event["type"] == "turn.completed"
        names = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens") if codex else (
            "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        counters = {field: count(usage.get(name)) for field, name in zip(FIELDS, names)}
        if codex and counters["input"] is not None:
            cached = counters["cache_read"]
            counters["input"] = counters["input"] - cached if cached is not None and cached <= counters["input"] else None
        if all(value is None for value in counters.values()):
            continue
        details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
        creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        iterations = [i for i in usage.get("iterations", []) if isinstance(i, dict)] if isinstance(usage.get("iterations"), list) else []
        windows = [sum(count(i.get(n)) or 0 for n in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) for i in iterations]
        found = {
            "counters": counters,
            "cumulative": codex,
            "thinking": count(usage.get("reasoning_output_tokens") if codex else details.get("thinking_tokens")),
            "ttl": {ttl: count(creation.get(f"ephemeral_{ttl}_input_tokens")) for ttl in ("5m", "1h") if count(creation.get(f"ephemeral_{ttl}_input_tokens")) is not None},
            "cost": event.get("total_cost_usd") if isinstance(event.get("total_cost_usd"), (int, float)) and not isinstance(event.get("total_cost_usd"), bool) else None,
            "requests": len(iterations) or None,
            "context": {"first": windows[0], "max": max(windows)} if windows else None,
            "models": sorted(event["modelUsage"]) if isinstance(event.get("modelUsage"), dict) else [],
        }
    if found:
        found["rate_limits"] = rate
    return found


def measurement(log_path, offset=0):
    """The last reported counters in this attempt and whether they are cumulative."""
    found = log_measurement(log_path, offset)
    return (found["counters"], found["cumulative"]) if found else (None, False)


def precise_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


def bound(end):
    """The exclusive upper limit of an interval ending at `end`.

    Stamps have whole seconds, so one that names the second of the close covers
    that whole second: a response a few hundred ms after `10:00:02Z` still
    belongs to the attempt. A stamp with a fraction is already exact.
    """
    moment = parse_time(end)
    if moment is not None and isinstance(end, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", end):
        moment += datetime.timedelta(seconds=1)
    return moment


def in_window(moment, lo, hi):
    return moment is not None and (lo is None or moment >= lo) and (hi is None or moment < hi)


def claude_transcript(paths, lo, hi):
    """Deduplicated assistant messages (main thread and subagents) inside the window."""
    kept, problems, skipped = {}, set(), 0
    for path in paths:
        events, bad = read_events(path)
        problems |= bad
        sub = os.sep + "subagents" + os.sep in path
        for event in events:
            message = event.get("message")
            if event.get("type") != "assistant" or not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                continue
            if message.get("model") == "<synthetic>":
                continue
            key = message.get("id") or event.get("uuid") or id(event)
            first = kept[key][0] if key in kept else parse_time(event.get("timestamp"))
            kept[key] = (first, message, sub)
    tally, by_model, requests, windows, ttl = Tally(), {}, 0, [], {}
    for moment, message, sub in sorted(kept.values(), key=lambda row: (row[0] is None, row[0] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))):
        if moment is None:
            skipped += 1
            continue
        if not in_window(moment, lo, hi):
            continue
        usage = message["usage"]
        names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        model = by_model.setdefault(message.get("model") or "?", Tally())
        for field, name in zip(FIELDS, names):
            tally.add(field, usage.get(name))
            model.add(field, usage.get(name))
        details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
        tally.add("thinking", details.get("thinking_tokens"))
        creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        for name in ("5m", "1h"):
            if count(creation.get(f"ephemeral_{name}_input_tokens")) is not None:
                ttl[name] = ttl.get(name, 0) + creation[f"ephemeral_{name}_input_tokens"]
        requests += 1
        if not sub:
            windows.append(sum(count(usage.get(n)) or 0 for n in names if n != "output_tokens"))
    if not requests and not skipped:
        return None
    return {
        "tally": tally, "requests": requests or None, "context": {"first": windows[0], "max": max(windows)} if windows else None,
        "ttl": ttl, "by_model": {name: dict(m.values) for name, m in by_model.items()}, "models": sorted(by_model),
        "problems": problems | ({"eventos sin marca de tiempo"} if skipped else set()), "rate_limits": None,
    }


def codex_transcript(paths, lo, hi):
    """Differences of the cumulative `token_count` counters between the last point before the window and its last."""
    points, problems, models = [], set(), set()
    for path in paths:
        events, bad = read_events(path)
        problems |= bad
        for event in events:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            moment = parse_time(event.get("timestamp"))
            if event.get("type") == "turn_context" and payload.get("model") and in_window(moment, lo, hi):
                models.add(payload["model"])
            info = payload.get("info")
            if payload.get("type") == "token_count" and isinstance(info, dict) and isinstance(info.get("total_token_usage"), dict) and moment:
                points.append((moment, info["total_token_usage"], info.get("last_token_usage") or {}, payload.get("rate_limits")))
    points.sort(key=lambda point: point[0])
    before = [p for p in points if lo is not None and p[0] < lo]
    inside = [p for p in points if in_window(p[0], lo, hi)]
    if not inside:
        return None
    names = {"input": "input_tokens", "cache_read": "cached_input_tokens", "output": "output_tokens",
             "thinking": "reasoning_output_tokens", "cache_write": "cache_write_input_tokens"}
    previous = {field: (count(before[-1][1].get(name)) if before else 0) for field, name in names.items()}
    tally, requests, windows, rate = Tally(), 0, [], None
    first_last = count((inside[0][2] or {}).get("input_tokens"))
    if not before and first_last is not None and count(inside[0][1].get("input_tokens")) != first_last:
        problems.add("sin punto previo para diferenciar")
        return {"tally": Tally(), "requests": None, "context": None, "ttl": {}, "by_model": {}, "models": sorted(models),
                "problems": problems, "rate_limits": inside[-1][3]}
    for _, total, last, limits in inside:
        rate = limits if isinstance(limits, dict) else rate
        step = {}
        for field, name in names.items():
            value = count(total.get(name))
            if value is None:
                continue
            if previous[field] is not None and value < previous[field]:
                problems.add("contador reiniciado")
                step[field] = value
            else:
                step[field] = value - (previous[field] or 0)
            previous[field] = value
        for field, value in step.items():
            tally.add(field, value)
        if step.get("input"):
            requests += 1
            if count(last.get("input_tokens")) is not None:
                windows.append(last["input_tokens"])
    cached = tally.get("cache_read")
    if tally.get("input") is not None:
        uncached = tally.get("input") - cached if cached is not None and cached <= tally.get("input") else None
        tally.values.pop("input")
        if uncached is not None:
            tally.values["input"] = uncached
    return {
        "tally": tally, "requests": requests or None, "context": {"first": windows[0], "max": max(windows)} if windows else None,
        "ttl": {}, "by_model": {}, "models": sorted(models), "problems": problems, "rate_limits": rate,
    }


def pi_transcript(paths, lo, hi):
    """Assistant messages of gentle/pi sessions inside the window, with the cost pi itself computed."""
    kept, problems, skipped = {}, set(), 0
    for path in paths:
        events, bad = read_events(path)
        problems |= bad
        for event in events:
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant" and isinstance(message.get("usage"), dict):
                moment = parse_time(event.get("timestamp") or message.get("timestamp"))
                kept[event.get("id") or (str(moment), json.dumps(message["usage"], sort_keys=True))] = (moment, message)
    tally, by_model, requests, windows, cost = Tally(), {}, 0, [], None
    for moment, message in sorted(kept.values(), key=lambda row: str(row[0])):
        if moment is None:
            skipped += 1
            continue
        if not in_window(moment, lo, hi):
            continue
        usage = message["usage"]
        name = f"{message['provider']}/{message.get('model', '?')}" if message.get("provider") else message.get("model") or "?"
        model = by_model.setdefault(name, Tally())
        for field, key in zip(FIELDS, ("input", "output", "cacheRead", "cacheWrite")):
            tally.add(field, usage.get(key))
            model.add(field, usage.get(key))
        spent = (usage.get("cost") or {}).get("total") if isinstance(usage.get("cost"), dict) else None
        if isinstance(spent, (int, float)) and not isinstance(spent, bool):
            cost = (cost or 0) + spent
        requests += 1
        windows.append(sum(count(usage.get(k)) or 0 for k in ("input", "cacheRead", "cacheWrite")))
    if not requests and not skipped:
        return None
    return {
        "tally": tally, "requests": requests or None, "context": {"first": windows[0], "max": max(windows)} if windows else None,
        "ttl": {}, "by_model": {name: dict(m.values) for name, m in by_model.items()}, "models": sorted(by_model),
        "problems": problems | ({"eventos sin marca de tiempo"} if skipped else set()), "rate_limits": None, "cost": cost,
    }


READERS = {"claude": claude_transcript, "codex": codex_transcript, "pi": pi_transcript}


def kind_of(record):
    """The transcript format of the record's agent, or ""."""
    agent = record.get("agent", "")
    try:
        from . import agents

        declared = agents.definitions(record.get("repo")).get(agent, {}).get("usage")
    except (ValueError, OSError):
        declared = None
    return KINDS.get(declared or agent, "")


def transcript_files(kind, harness, record):
    """The session files of `harness` for this agent; `[usage.transcripts]` of the config replaces the defaults."""
    if not harness or not re.fullmatch(r"[\w.-]+", str(harness)):
        return []
    configured = store.load_config().get("usage", {}).get("transcripts", {}).get(kind)
    patterns = list(configured) if isinstance(configured, list) else list(TRANSCRIPTS.get(kind, ()))
    if kind == "codex" and not isinstance(configured, list):
        home = record.get("codex_home")
        if "codex_home" not in record:
            try:
                from . import agents

                home = agents.definitions(record.get("repo")).get(record.get("agent", ""), {}).get("codex_home")
            except (ValueError, OSError):
                home = None
        if home:
            patterns.append(os.path.join(str(home), "sessions", "**", "*{session}.jsonl"))
    found = []
    for pattern in patterns:
        for path in glob.glob(os.path.expanduser(pattern.replace("{session}", harness)), recursive=True):
            if path not in found and os.path.isfile(path):
                found.append(path)
                if kind == "claude":
                    found += sorted(glob.glob(path[: -len(".jsonl")] + "/subagents/*.jsonl"))
    return found


def same_model(left, right, aliases=None):
    left, right = (str(left or "").lower(), str(right or "").lower())
    left = str((aliases or {}).get(left, left)).lower()
    return bool(left and right) and (left == right or left in right or right in left)


def shared_with(record):
    """Other sessions that recorded the same harness conversation."""
    from . import sessions

    harness = record.get("harness_session")
    if not harness:
        return []
    return [r["id"] for r in sessions.every() if r["id"] != record.get("id") and r.get("harness_session") == harness]


def attempt_entry(record, number, turn, start, end, log=None, offset=0, item=None, repo=None):
    """(entry, changes to the record) for one attempt interval; see the module docstring."""
    kind = kind_of(record)
    harness = record.get("harness_session", "")
    lo, hi = parse_time(start), bound(end)
    gaps = []
    raw = log_measurement(log, offset) if log else None
    chosen = None
    files = transcript_files(kind, harness, record) if kind and lo else []
    if kind and harness and lo is None:
        gaps.append("intervalo desconocido: no se usa la transcripción")
    if files:
        chosen = READERS[kind](files, lo, hi)
        if chosen and chosen["problems"]:
            gaps += [f"transcripción {problem}" for problem in sorted(chosen["problems"])]
    elif kind and harness and lo and not raw:
        gaps.append("transcripción ausente")
    changes = {}
    entry = {
        "schema": SCHEMA, "attempt": number, "launched_turn": turn, "repo": repo or record.get("repo", ""),
        "item": record.get("item", "") if item is None else item, "turn": turn, "session": record.get("id", ""),
        "role": record.get("role", ""), "agent": record.get("agent", ""), "model": record.get("model", ""),
        "harness_session": harness, "interval": {"start": start, "end": end},
    }
    hit = chosen and (chosen["tally"].values or chosen["requests"])
    tokens = {field: None for field in FIELDS}
    extra = {"thinking": None, "requests": None, "context": None, "cache_write_ttl": {}, "cost_reported": None, "rate_limits": None, "by_model": {}, "models": []}
    if hit:
        source = "transcript"
        tokens = {field: chosen["tally"].get(field) for field in FIELDS}
        for field in FIELDS:
            if chosen["tally"].partial(field):
                tokens[field] = None
                gaps.append(f"{field} ausente en {chosen['tally'].absent[field]} evento(s): suma parcial descartada")
        extra.update(thinking=chosen["tally"].get("thinking"), requests=chosen["requests"], context=chosen["context"],
                     cache_write_ttl=chosen["ttl"], by_model=chosen["by_model"], models=chosen["models"],
                     rate_limits=chosen["rate_limits"], cost_reported=chosen.get("cost"))
        if raw and raw["cumulative"]:
            changes["usage_cumulative"] = {f: v for f, v in raw["counters"].items() if v is not None}
            changes["usage_pending"] = {}
            if raw["thinking"] is not None:
                changes["thinking_cumulative"] = raw["thinking"]
        elif not raw and kind == "codex":
            pending = record.get("usage_pending", {})
            changes["usage_pending"] = {f: pending.get(f, 0) + (tokens[f] or 0) for f in FIELDS}
        if raw and raw["cost"] is not None:
            changes["cost_cumulative"] = raw["cost"]
            if extra["cost_reported"] is None:
                spent = raw["cost"] - record.get("cost_cumulative", 0)
                extra["cost_reported"] = spent if spent >= 0 else None
        if raw and extra["rate_limits"] is None:
            extra["rate_limits"] = raw["rate_limits"]
    elif raw:
        source = "json"
        counters = raw["counters"]
        baseline = record.get("usage_cumulative", {}) if raw["cumulative"] else {}
        pending = record.get("usage_pending", {}) if raw["cumulative"] else {}
        for field in FIELDS:
            value = counters[field]
            if value is None:
                continue
            spent = value - baseline.get(field, 0) - pending.get(field, 0)
            if spent < 0:
                gaps.append(f"contador {field} reiniciado")
                continue
            tokens[field] = spent
        if raw["cumulative"]:
            changes["usage_cumulative"] = {f: v for f, v in counters.items() if v is not None}
            changes["usage_pending"] = {}
            if record.get("usage_unmeasured"):
                gaps.append(f"incluye el consumo de {record['usage_unmeasured']} intento(s) previos sin medición")
                changes["usage_unmeasured"] = 0
        cost = raw["cost"]
        if cost is not None:
            spent = cost - record.get("cost_cumulative", 0)
            extra["cost_reported"] = spent if spent >= 0 else None
            if spent < 0:
                gaps.append("total_cost_usd reiniciado")
            changes["cost_cumulative"] = cost
        thinking = raw["thinking"]
        if raw["cumulative"] and thinking is not None:
            changes["thinking_cumulative"] = thinking
            thinking -= record.get("thinking_cumulative", 0)
            if thinking < 0 or any(pending.values()):
                gaps.append("thinking no diferenciable")
                thinking = None
        extra.update(thinking=thinking, requests=raw["requests"], context=raw["context"], cache_write_ttl=raw["ttl"],
                     rate_limits=raw["rate_limits"], models=raw["models"])
    else:
        source = "none"
        gaps.append("sin JSON final ni transcripción con datos" if harness or log else "sin harness_session ni log")
        if kind == "codex":
            changes["usage_unmeasured"] = record.get("usage_unmeasured", 0) + 1
    if source == "transcript" and raw and raw["counters"]:
        extra["alternate"] = {"source": "json", "tokens": raw["counters"], "cumulative": raw["cumulative"], "note": "misma actividad: no se suma"}
    gaps += identity_gaps(record, entry, extra["models"], source)
    if extra["thinking"] is not None and tokens["output"] is not None and extra["thinking"] > tokens["output"]:
        gaps.append("thinking mayor que output: no es un desglose")
    if source != "none":
        gaps += [f"{field} sin datos" for field in REQUIRED if tokens[field] is None]
    entry.update(source=source, tokens=tokens, raw=raw["counters"] if raw else None, gaps=list(dict.fromkeys(gaps)), **extra)
    entry["coverage"] = "none" if source == "none" else ("incomplete" if entry["gaps"] else "complete")
    return entry, changes


def identity_gaps(record, entry, models, source):
    """Why the numbers cannot be assigned with certainty to this item, role and model."""
    gaps = []
    for field in ("repo", "item", "role", "agent"):
        if not entry.get(field):
            gaps.append(f"identidad sin {field}")
    if source == "none":
        return gaps
    aliases = store.load_config().get("models", {}).get("aliases", {})
    if not entry["model"] and not models:
        gaps.append("modelo desconocido")
    elif entry["model"] and models and not any(same_model(entry["model"], seen, aliases) for seen in models):
        gaps.append(f"modelo del cast {entry['model']} distinto del observado {', '.join(models)}")
    if shared_with(record):
        gaps.append("sesión del harness compartida con " + ", ".join(shared_with(record)))
    return gaps


def history_line(entry, turn):
    values = ", ".join(f"{field}={value if value is not None else 'sin datos'}" for field, value in entry["tokens"].items())
    extra = f", thinking={entry['thinking'] if entry['thinking'] is not None else 'sin datos'}, requests={entry['requests'] if entry['requests'] is not None else 'sin datos'}"
    return f"## usage · {entry['session']} · intento {entry['attempt']} · post {turn}: {values}{extra}, fuente={entry['source']}, cobertura={entry['coverage']}"


def write_line(record, entry, number, launched_turn):
    """Append the idempotent history line of an attributed attempt."""
    try:
        with store.locked(record["repo"]):
            header, history = store.read(record["repo"], record["item"])
            titles = re.findall(r"(?m)^## turn (\d+) · [^\n]*\[" + re.escape(record["id"]) + r"\][^\n]*$", history)
            turn = next((value for value in reversed(titles) if int(value) > int(launched_turn or 0)), "sin post")
            marker = f"## usage · {record['id']} · intento {number} ·"
            if marker not in history:
                store.write(record["repo"], record["item"], header, history.rstrip() + "\n\n" + history_line(entry, turn) + "\n")
    except (OSError, KeyError, ValueError):
        pass


def launch_interval(record):
    """(start, end) of the open attempt of a headless record, from its history.

    The start is the precise launch time (`launched_at`) so that consecutive
    attempts of one conversation, closed and relaunched within the same
    second, do not share events; the end is the capture instant, which
    always precedes the next launch.
    """
    history = record.get("history") or []
    entry = history[-1] if history else {}
    start = entry.get("launched_at") or entry.get("launched") or record.get("launched")
    return start, entry.get("ended") or precise_now()


def capture(record):
    """Store one launched attempt and append its idempotent usage line linked to its post."""
    attempts = list(record.get("usage", []))
    number = record.get("attempt", len(attempts) + 1)
    start, end = launch_interval(record)
    if any(a["attempt"] == number or (start and a.get("harness_session") == record.get("harness_session") and (a.get("interval") or {}).get("start") == start) for a in attempts):
        return record
    entry, changes = attempt_entry(record, number, record.get("launched_turn"), start, end, record.get("log"), record.get("log_offset", 0))
    record = {**record, **changes, "usage": attempts + [entry]}
    write_line(record, entry, number, record.get("launched_turn", 0))
    return record


def checkpoint(record, repo, item, now=None):
    """Close the usage of an interactive session since its last mark and open the next one at (repo, item).

    The stretch is attributed to the item only when the session held that same
    item since the mark; otherwise it stays in the record as unattributed.
    """
    now = now or precise_now()
    mark = record.get("usage_mark") or {"at": record.get("started"), "repo": record.get("repo", ""), "item": record.get("item", ""), "turn": "0"}
    attempts = list(record.get("usage", []))
    number = len(attempts) + 1
    same = bool(item) and mark.get("repo") == repo and mark.get("item") == item
    edge = bound(now)
    result = {**record, "usage_mark": {"at": edge.isoformat(timespec="microseconds") if edge else now, "repo": repo, "item": item, "turn": _turn(repo, item)}}
    if not mark.get("at") or parse_time(mark["at"]) is None:
        return result
    entry, changes = attempt_entry(record, number, mark.get("turn", "0"), mark["at"], now, item=item if same else "", repo=repo if same else mark.get("repo", ""))
    if not same:
        entry["gaps"] = list(dict.fromkeys(entry["gaps"] + [f"intervalo sin atribución inequívoca: {mark.get('item') or 'sin ítem'} → {item or 'sin ítem'}"]))
        entry["coverage"] = "none" if entry["source"] == "none" else "incomplete"
        entry["unattributed_from"] = {"repo": mark.get("repo", ""), "item": mark.get("item", "")}
    result = {**result, **changes, "usage": attempts + [entry]}
    if same and record.get("harness_session"):
        write_line(result, entry, number, mark.get("turn", "0"))
    return result


def _turn(repo, item):
    try:
        return str(store.read(repo, item)[0].get("turn", "0")) if item else "0"
    except (OSError, ValueError, KeyError):
        return "0"


def summarize(entries):
    """Totals and coverage over attempt entries; a total with an unmeasured attempt says so."""
    summary = {"schema": SCHEMA, "attempts": len(entries), "coverage": {}, "source": {}, "totals": {}, "unmeasured": {}, "gaps": {}}
    for entry in entries:
        summary["coverage"][entry["coverage"]] = summary["coverage"].get(entry["coverage"], 0) + 1
        summary["source"][entry["source"]] = summary["source"].get(entry["source"], 0) + 1
        for gap in entry["gaps"]:
            summary["gaps"][gap] = summary["gaps"].get(gap, 0) + 1
    for field in (*FIELDS, "thinking", "requests"):
        values = [e["tokens"][field] if field in FIELDS else e.get(field) for e in entries]
        known = [v for v in values if v is not None]
        summary["totals"][field] = sum(known) if known else None
        summary["unmeasured"][field] = len(values) - len(known)
    return summary


def day_of(entry):
    """The UTC day (`YYYY-MM-DD`) of an attempt's interval start; "" when unknown."""
    start = (entry.get("interval") or {}).get("start")
    moment = parse_time(start) if start else None
    return moment.strftime("%Y-%m-%d") if moment else ""


def parts_of(entry):
    """[(agent, model, tokens, cache_write_ttl)] of an attempt, split by the models it observed.

    A transcript that mixed a subagent of another model keeps its tokens per
    model in `by_model`; those parts are priced and grouped by their own
    agent:model instead of charging them to the cast model.
    """
    observed = entry.get("by_model") or {}
    model = entry.get("model", "")
    if observed and (len(observed) > 1 or model not in observed):
        return [
            (entry.get("agent", ""), name, {field: observed[name].get(field) for field in FIELDS}, {})
            for name in sorted(observed)
        ]
    return [(entry.get("agent", ""), model, entry.get("tokens") or {}, entry.get("cache_write_ttl") or {})]


def part_cost(entry, agent, model, tokens, ttl, configured):
    """Cost of one (agent, model) part of an attempt, or its reason for having none.

    A measured category the prices do not name is `sin precio`; an attempt or
    a required counter the harness did not report is `sin datos`. Neither is
    ever read as zero, and a spend with either is not complete.
    """
    if entry.get("source") == "none":
        return {"amount": None, "currency": None, "complete": False, "reasons": ["sin datos"]}
    missing = [field for field in REQUIRED if tokens.get(field) is None]
    if missing:
        return {"amount": None, "currency": None, "complete": False, "reasons": [f"sin datos: {', '.join(missing)}"]}
    price = prices.price_of(configured, agent, model)
    key = f"{agent}:{model}"
    if price is None:
        return {"amount": None, "currency": None, "complete": False, "reasons": [f"sin precio: {key}"]}
    amount, unpriced, currency = prices.cost({"tokens": tokens, "cache_write_ttl": ttl}, price)
    if unpriced:
        return {
            "amount": None,
            "currency": currency,
            "complete": False,
            "reasons": [f"sin precio: {key}/{category}" for category in unpriced],
        }
    return {"amount": round(amount, 6), "currency": currency, "complete": True, "reasons": []}


def merge_costs(costs):
    """The cost of several parts: its amount only when every part has one, in one currency."""
    reasons = [reason for cost in costs for reason in cost["reasons"]]
    if not costs:
        reasons.append("sin datos")
    currencies = {cost["currency"] for cost in costs if cost["currency"]}
    if len(currencies) > 1:
        reasons.append("monedas distintas")
    complete = bool(costs) and all(cost["complete"] and cost["amount"] is not None for cost in costs) and len(currencies) <= 1
    amount = None
    if costs and len(currencies) <= 1 and all(cost["amount"] is not None for cost in costs):
        amount = round(sum(cost["amount"] for cost in costs), 6)
    return {"amount": amount, "currency": next(iter(currencies)) if len(currencies) == 1 else None, "complete": complete, "reasons": unique(reasons)}


def with_coverage(cost, entries):
    """`cost` marked partial when any attempt's coverage is not complete; also its coverage counts."""
    counts = {}
    for entry in entries:
        coverage = entry.get("coverage", "none")
        counts[coverage] = counts.get(coverage, 0) + 1
    reasons = list(cost["reasons"])
    for coverage in ("incomplete", "none"):
        if counts.get(coverage):
            reasons.append(f"cobertura {coverage}: {counts[coverage]} intento(s)")
    complete = cost["complete"] and not counts.get("incomplete") and not counts.get("none")
    return {**cost, "complete": complete, "reasons": unique(reasons)}, counts


def unique(values):
    return list(dict.fromkeys(values))


def add_tokens(totals, unmeasured, tokens, fields=FIELDS):
    for field in fields:
        value = tokens.get(field)
        if value is None:
            unmeasured[field] = unmeasured.get(field, 0) + 1
        else:
            totals[field] = totals.get(field, 0) + value


def plan_of(entry, headers):
    item = entry.get("item", "")
    return headers.get(f"{entry.get('repo', '')}/{item}", {}).get("plan", "") if item else ""


def state_of(header):
    """`passed`, `failed`, `abandoned` or `open`; only a closed item has `next` human.

    A verdict alone does not close an item: a flow that returned it to a role keeps
    it `open`, so an item the human resumed leaves the closed cohort again.
    """
    if header.get("next") != "human":
        return "open"
    verdict = header.get("verdict", "")
    if verdict == "PASSED":
        return "passed"
    if verdict == "FAILED":
        return "failed"
    if verdict == "NEEDS_DECISION":
        return "abandoned"
    return "open"


def report(slugs, plan=None):
    """The usage model of the given repos, optionally of one plan; see the module docstring.

    Groups the attributed attempts of every session by UTC day, item, plan,
    role and agent:model, keeps each item with all of its attempts, and
    summarizes every closed cohort of a plan with its numerators and
    denominators. The prices of `[prices]` price each attempt with the
    agent:model it recorded, so a later change of cast never reprices history.
    """
    configured = prices.parse_prices()
    headers = {f"{slug}/{name}": header for slug, name, header, _ in store.items(slugs)}
    if plan is not None:
        headers = {key: header for key, header in headers.items() if header.get("plan", "") == plan}
    entries, seen = [], set()
    for record in sessions.every():
        for entry in record.get("usage") or []:
            marker = (entry.get("session") or record.get("id", ""), entry.get("attempt"))
            if marker in seen:
                continue
            seen.add(marker)
            repo = entry.get("repo", "")
            if repo and repo not in slugs:
                continue
            if plan and plan_of(entry, headers) != plan:
                continue
            entries.append(entry)

    grouped, per_item = {}, {}
    for entry in entries:
        day = day_of(entry)
        item = f"{entry.get('repo', '')}/{entry['item']}" if entry.get("item") else ""
        plan_name = plan_of(entry, headers)
        parts = parts_of(entry)
        for agent, model, tokens, ttl in parts:
            key = (day, item, plan_name, entry.get("role", ""), agent, model)
            group = grouped.setdefault(key, {"attempts": 0, "totals": {}, "unmeasured": {}, "coverage": {}, "costs": [], "entries": []})
            group["attempts"] += 1
            group["entries"].append(entry)
            group["costs"].append(part_cost(entry, agent, model, tokens, ttl, configured))
            add_tokens(group["totals"], group["unmeasured"], tokens)
            if len(parts) == 1:
                add_tokens(group["totals"], group["unmeasured"], entry, ("thinking", "requests"))
            coverage = entry.get("coverage", "none")
            group["coverage"][coverage] = group["coverage"].get(coverage, 0) + 1
        if item:
            per_item.setdefault(item, []).append(entry)

    groups = []
    for (day, item, plan_name, role, agent, model), group in sorted(grouped.items()):
        cost, coverage = with_coverage(merge_costs(group["costs"]), group["entries"])
        groups.append(
            {
                "day": day,
                "item": item,
                "plan": plan_name,
                "role": role,
                "agent": agent,
                "model": model,
                "attempts": group["attempts"],
                "tokens": {field: group["totals"].get(field) for field in (*FIELDS, "thinking", "requests")},
                "unmeasured": {field: group["unmeasured"].get(field, 0) for field in (*FIELDS, "thinking", "requests")},
                "coverage": coverage,
                "cost": cost,
            }
        )

    items = []
    for key in sorted(set(per_item) | set(headers)):
        header = headers.get(key, {})
        item_entries = per_item.get(key, [])
        parts = [(entry, part) for entry in item_entries for part in parts_of(entry)]
        cost, coverage = with_coverage(merge_costs([part_cost(entry, *part, configured) for entry, part in parts]), item_entries)
        totals, unmeasured, roles = {}, {}, {}
        for entry in item_entries:
            add_tokens(totals, unmeasured, entry.get("tokens") or {})
            add_tokens(totals, unmeasured, entry, ("thinking", "requests"))
            role_key = (entry.get("role", ""), entry.get("agent", ""), entry.get("model", ""))
            roles.setdefault(role_key, []).append(entry)
        role_rows = []
        for (role, agent, model), role_entries in sorted(roles.items()):
            role_parts = [(entry, part) for entry in role_entries for part in parts_of(entry)]
            role_cost, role_coverage = with_coverage(
                merge_costs([part_cost(entry, *part, configured) for entry, part in role_parts]), role_entries
            )
            role_totals, role_unmeasured = {}, {}
            for entry in role_entries:
                add_tokens(role_totals, role_unmeasured, entry.get("tokens") or {})
                add_tokens(role_totals, role_unmeasured, entry, ("thinking", "requests"))
            role_rows.append(
                {
                    "role": role,
                    "agent": agent,
                    "model": model,
                    "attempts": len(role_entries),
                    "tokens": {field: role_totals.get(field) for field in (*FIELDS, "thinking", "requests")},
                    "unmeasured": {field: role_unmeasured.get(field, 0) for field in (*FIELDS, "thinking", "requests")},
                    "coverage": role_coverage,
                    "cost": role_cost,
                }
            )
        items.append(
            {
                "item": key,
                "repo": header.get("repo") or key.partition("/")[0],
                "plan": header.get("plan", ""),
                "kind": header.get("kind", ""),
                "verdict": header.get("verdict", ""),
                "state": state_of(header),
                "rounds": int(header.get("round") or 0),
                "days": sorted({day_of(entry) for entry in item_entries if day_of(entry)}),
                "attempts": len(item_entries),
                "tokens": {field: totals.get(field) for field in (*FIELDS, "thinking", "requests")},
                "unmeasured": {field: unmeasured.get(field, 0) for field in (*FIELDS, "thinking", "requests")},
                "coverage": coverage,
                "cost": cost,
                "roles": role_rows,
            }
        )

    cohorts = []
    closed = {}
    for record in items:
        if record["state"] == "open" or not record["plan"]:
            continue
        closed.setdefault((record["repo"], record["plan"]), []).append(record)
    for repo, plan_name in sorted(closed):
        records = closed[(repo, plan_name)]
        keys = {record["item"] for record in records}
        cohort_entries = [entry for key in keys for entry in per_item.get(key, [])]
        spend, coverage = with_coverage(
            merge_costs([part_cost(entry, *part, configured) for entry in cohort_entries for part in parts_of(entry)]),
            cohort_entries,
        )
        states = {record["item"]: record["state"] for record in records}
        unsuccessful = [
            entry
            for key in keys
            for entry in per_item.get(key, [])
            if states.get(key) in ("failed", "abandoned")
        ]
        if unsuccessful:
            failed_spend, _ = with_coverage(
                merge_costs([part_cost(entry, *part, configured) for entry in unsuccessful for part in parts_of(entry)]),
                unsuccessful,
            )
        else:
            failed_spend = {"amount": 0.0, "currency": spend["currency"], "complete": bool(spend["currency"]), "reasons": []}
        passed = [record for record in records if record["state"] == "passed"]
        rounds = [record["rounds"] or 1 for record in records]
        attempts = sum(record["attempts"] for record in records)
        retries = 0
        for record in records:
            roles = {}
            for role_row in record["roles"]:
                roles[role_row["role"]] = roles.get(role_row["role"], 0) + role_row["attempts"]
            retries += sum(max(0, count - 1) for count in roles.values())
        cohorts.append(
            {
                "repo": repo,
                "plan": plan_name,
                "currency": spend["currency"],
                "complete": spend["complete"],
                "reasons": spend["reasons"],
                "items": {
                    "attempted": len(records),
                    "passed": len(passed),
                    "failed": sum(1 for record in records if record["state"] == "failed"),
                    "abandoned": sum(1 for record in records if record["state"] == "abandoned"),
                },
                "spend": spend,
                "unsuccessful_spend": failed_spend,
                "cost_per_passed": per_passed(spend, len(passed)),
                "success": ratio(len(passed), len(records)),
                "rounds": {
                    "total": sum(rounds),
                    "items": len(records),
                    "mean": round(sum(rounds) / len(records), 3) if records else None,
                    "multi": sum(1 for value in rounds if value > 1),
                    "multi_rate": ratio(sum(1 for value in rounds if value > 1), len(records))["rate"],
                },
                "retries": ratio(retries, attempts),
                "coverage": coverage,
            }
        )

    total, _ = with_coverage(
        merge_costs([part_cost(entry, *part, configured) for entry in entries for part in parts_of(entry)]),
        entries,
    )
    if not entries:
        total = {**total, "reasons": ["sin intentos medidos"]}
    reasons = unique(total["reasons"] + ([reason for cohort in cohorts for reason in cohort["reasons"]]))
    return {
        "usage_schema": USAGE_SCHEMA,
        "currency": total["currency"],
        "complete": total["complete"] and all(cohort["complete"] for cohort in cohorts),
        "reasons": reasons,
        "prices": sorted(configured),
        "days": sorted({group["day"] for group in groups if group["day"]}) + ([""] if any(not group["day"] for group in groups) else []),
        "groups": groups,
        "items": items,
        "cohorts": cohorts,
    }


def per_passed(spend, passed):
    """Cost per `PASSED` of a cohort: no division by zero, no number over an incomplete spend."""
    if not passed:
        return {"amount": None, "currency": spend["currency"], "complete": False, "reasons": ["sin PASSED"]}
    if spend["amount"] is None:
        return {"amount": None, "currency": spend["currency"], "complete": False, "reasons": unique(spend["reasons"] + ["gasto sin precio"])}
    if not spend["complete"]:
        return {"amount": None, "currency": spend["currency"], "complete": False, "reasons": unique(spend["reasons"] + ["gasto parcial"])}
    return {"amount": round(spend["amount"] / passed, 6), "currency": spend["currency"], "complete": True, "reasons": []}


def ratio(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator, "rate": round(numerator / denominator, 3) if denominator else None}


def cost_text(cost):
    """`sin precio`, `sin datos`, a partial amount or the amount, for the text report."""
    if cost["amount"] is None:
        kinds = []
        if any(reason.startswith("sin precio") for reason in cost["reasons"]):
            kinds.append("sin precio")
        if any(reason.startswith("sin datos") or reason.startswith("cobertura none") for reason in cost["reasons"]):
            kinds.append("sin datos")
        return " + ".join(kinds) or "parcial"
    text = f"{cost['amount']:.6g} {cost['currency'] or ''}".strip()
    return text if cost["complete"] else f"{text} (parcial)"


def render(report):
    """The text form of `report`: the same data, grouped for reading."""
    from . import dashboard

    if report["complete"]:
        head = f"===== usage · schema {report['usage_schema']} · completo ====="
    else:
        head = f"===== usage · schema {report['usage_schema']} · parcial ====="
    lines = [head]
    if report["currency"]:
        lines.append(f"moneda: {report['currency']}")
    for reason in report["reasons"]:
        lines.append(f"parcial: {reason}")
    if not report["groups"]:
        lines.append("sin intentos medidos")
    else:
        rows = [
            (
                group["day"] or "sin día",
                group["item"] or "sin atribución",
                group["plan"] or "",
                group["role"],
                f"{group['agent']}:{group['model']}" if group["model"] else group["agent"],
                str(group["attempts"]),
                s(group["tokens"]["input"]),
                s(group["tokens"]["output"]),
                s(group["tokens"]["cache_read"]),
                s(group["tokens"]["cache_write"]),
                cost_text(group["cost"]),
            )
            for group in report["groups"]
        ]
        lines.append("")
        lines += dashboard.table(("DÍA", "ÍTEM", "PLAN", "ROL", "AGENTE:MODELO", "INTENTOS", "INPUT", "OUTPUT", "CACHE_READ", "CACHE_WRITE", "COSTO"), rows)
    measured = [record for record in report["items"] if record["attempts"]]
    if measured:
        lines.append("")
        rows = [
            (
                record["item"],
                record["state"],
                str(record["attempts"]),
                ", ".join(record["days"]) or "sin día",
                s(record["tokens"]["input"]),
                s(record["tokens"]["output"]),
                cost_text(record["cost"]),
            )
            for record in measured
        ]
        lines += dashboard.table(("ÍTEM", "ESTADO", "INTENTOS", "DÍAS", "INPUT", "OUTPUT", "COSTO"), rows)
    if report["cohorts"]:
        lines.append("")
        rows = []
        for cohort in report["cohorts"]:
            items = cohort["items"]
            rows.append(
                (
                    cohort["repo"],
                    cohort["plan"],
                    f"{items['passed']}/{items['attempted']}",
                    cost_text(cohort["spend"]),
                    cost_text(cohort["unsuccessful_spend"]),
                    "sin PASSED" if not items["passed"] else cost_text(cohort["cost_per_passed"]),
                    f"{cohort['rounds']['mean']:.2f}" if cohort["rounds"]["mean"] is not None else "sin datos",
                    f"{cohort['rounds']['multi']}/{cohort['rounds']['items']}",
                    f"{cohort['retries']['numerator']}/{cohort['retries']['denominator']}",
                    coverage_text(cohort["coverage"]),
                )
            )
        lines += dashboard.table(
            ("REPO", "COHORTE", "PASSED/INTENTADOS", "GASTO", "GASTO FALLIDOS", "COSTO/PASSED", "RONDAS MEDIA", "RONDAS >1", "REINTENTOS", "COBERTURA"),
            rows,
        )
    return lines


def coverage_text(coverage):
    return " ".join(f"{name} {coverage[name]}" for name in ("complete", "incomplete", "none") if coverage.get(name))


def s(value):
    return "sin datos" if value is None else str(value)
