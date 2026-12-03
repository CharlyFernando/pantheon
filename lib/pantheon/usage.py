"""Token measurements from a single launch, preserving absent counters as None."""

import json
import re

from . import store

FIELDS = ("input", "output", "cache_read", "cache_write")


def measurement(log_path, offset=0):
    """The last reported counters in this attempt and whether they are cumulative."""
    result = None
    try:
        with open(log_path, "rb") as source:
            source.seek(offset)
            lines = source.read().decode("utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return None, False
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or not isinstance(event.get("usage"), dict):
            continue
        if event.get("type") == "turn.completed":
            names = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens")
            cumulative = True
        elif event.get("type") == "result":
            names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            cumulative = False
        else:
            continue
        counters = {}
        for field, name in zip(FIELDS, names):
            value = event["usage"].get(name)
            counters[field] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        if any(value is not None for value in counters.values()):
            result = counters, cumulative
    return result if result else (None, False)


def capture(record):
    """Store one attempt's delta and append an idempotent usage line linked to its post."""
    attempts = list(record.get("usage", []))
    number = record.get("attempt", len(attempts) + 1)
    if any(attempt["attempt"] == number for attempt in attempts):
        return record
    raw, cumulative = measurement(record.get("log"), record.get("log_offset", 0))
    baseline = record.get("usage_cumulative", {}) if cumulative else {}
    tokens = {field: None if raw is None or raw[field] is None else max(0, raw[field] - baseline.get(field, 0)) for field in FIELDS}
    attempt = {"attempt": number, "launched_turn": record.get("launched_turn"), "tokens": tokens, "raw": raw}
    attempts.append(attempt)
    record = {**record, "usage": attempts}
    if cumulative and raw:
        record["usage_cumulative"] = {field: value for field, value in raw.items() if value is not None}
    try:
        with store.locked(record["repo"]):
            header, history = store.read(record["repo"], record["item"])
            titles = re.findall(r"(?m)^## turn (\d+) · [^\n]*\[" + re.escape(record["id"]) + r"\][^\n]*$", history)
            turn = next((value for value in reversed(titles) if int(value) > int(record.get("launched_turn", 0))), "sin post")
            marker = f"## usage · {record['id']} · intento {number} ·"
            if marker not in history:
                values = ", ".join(f"{field}={value if value is not None else 'sin datos'}" for field, value in tokens.items())
                history = history.rstrip() + f"\n\n{marker} post {turn}: {values}\n"
                store.write(record["repo"], record["item"], header, history)
    except (OSError, KeyError, ValueError):
        pass
    return record
