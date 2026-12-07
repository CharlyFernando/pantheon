"""Sessions: an agent playing a role, registered in `<home>/sessions/<id>.json`.

A session is alive while it has not left and its heartbeat is younger than
the lease (`[sessions] lease_minutes` in the config, 30 by default) and, when
it recorded a pid, that process still runs. Every command that names a
session refreshes its heartbeat, and so does `wait` or `inbox` while it
blocks, so only a session that stopped working loses its items.

A launched (headless) session closes by itself once its process is gone:
`finished` when the turn moved on, so it posted, `died` when it did not. A
session that left, finished or died takes no more commands.

An item's `holder` is the session working on it. The hold lasts while the
holder is alive; a dead holder's items are free to claim again.
"""

import datetime
import json
import os
import secrets
import signal
import time

from . import store

MODES = ("interactive", "headless")
CLOSED = ("left", "finished", "died")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def directory():
    path = os.path.join(store.home(), "sessions")
    os.makedirs(path, exist_ok=True)
    return path


def known_agents():
    """The built-in agents plus any `[agents.<name>]` of the config."""
    from . import agents

    return tuple(agents.definitions())


def lease_seconds():
    minutes = store.load_config().get("sessions", {}).get("lease_minutes", 30)
    return float(minutes) * 60


def max_turn_seconds():
    """How long one launched attempt may run before Elios cuts it (`[sessions] max_turn_minutes`, 60)."""
    minutes = store.load_config().get("sessions", {}).get("max_turn_minutes", 60)
    return float(minutes) * 60


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(moment=None):
    return (moment or utcnow()).strftime(STAMP)


def parse_stamp(value):
    try:
        return datetime.datetime.strptime(value, STAMP).replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def path_of(session_id):
    return os.path.join(directory(), f"{store.check_name('session', session_id)}.json")


def load(session_id):
    """The session record, or None when there is no such session."""
    try:
        with open(path_of(session_id), encoding="utf-8") as source:
            return json.load(source)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save(record):
    store.write_text(path_of(record["id"]), json.dumps(record, indent=2, ensure_ascii=False) + "\n")


def new_id():
    while True:
        candidate = f"s-{secrets.token_hex(3)}"
        if not os.path.exists(path_of(candidate)):
            return candidate


def create(agent, role, repo=None, item=None, model=None, mode="interactive", harness_session=None, pid=None, cwd=None, persist=True):
    if agent not in known_agents():
        raise ValueError(f"agents are {', '.join(known_agents())}")
    if mode not in MODES:
        raise ValueError(f"modes are {', '.join(MODES)}")
    now = stamp()
    record = {
        "id": new_id(),
        "agent": agent,
        "model": model or "",
        "role": role,
        "repo": repo or "",
        "item": item or "",
        "cwd": cwd or os.getcwd(),
        "mode": mode,
        "harness_session": harness_session or "",
        "pid": pid or 0,
        "state": "active",
        "started": now,
        "heartbeat": now,
    }
    if persist:
        save(record)
    return record


def process_stat(pid):
    """(state, start) of a process from /proc, or ("", "") where there is no /proc.

    `start` joins the boot id and the start time, so a pid reused later, even
    after a reboot, gives another value.
    """
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8", errors="replace") as source:
            fields = source.read().rpartition(")")[2].split()
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as source:
            return fields[0], f"{source.read().strip()}:{fields[19]}"
    except (OSError, IndexError):
        return "", ""


def pid_running(pid, start=""):
    """Whether the process runs and, when `start` is known, is still the same one.

    A zombie has finished: it only waits for its parent to collect it.
    """
    if not pid:
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    state, current = process_stat(pid)
    if state in ("Z", "X"):
        return False
    return not (start and current and start != current)


def running(record):
    """Whether the process the session recorded, if any, or its process group still runs."""
    pid = record.get("pid")
    if pid_running(pid, record.get("pid_start", "")):
        return True
    return bool(pid) and record.get("mode") == "headless" and group_alive(pid)


def alive(record, now=None):
    if not record or record.get("state") != "active":
        return False
    beat = parse_stamp(record.get("heartbeat"))
    if beat is None:
        return False
    age = ((now or utcnow()) - beat).total_seconds()
    return age < lease_seconds() and running(record)


def status(record, now=None):
    """`alive`, `stale` (stopped beating), or how it ended: `left`, `finished`, `died`."""
    if record.get("state") in CLOSED:
        return record["state"]
    return "alive" if alive(record, now) else "stale"


def touch(record, persist=True, **changes):
    """Save the record with a fresh heartbeat and the given changes.

    `persist=False` returns the updated record without writing it, so a caller
    can take the item first and only then persist the session.
    """
    record = {**record, **changes, "heartbeat": stamp()}
    if persist:
        save(record)
    return record


def require(session_id):
    """The live record of `session_id`, refreshed, or ValueError."""
    record = load(session_id)
    if record is None:
        raise ValueError(f"no session {session_id}")
    if record.get("state") in CLOSED:
        raise ValueError(f"session {session_id} has {record['state']}; join again")
    return touch(record)


def holder_alive(header, now=None):
    """The id of the live session holding the item, or ""."""
    holder = header.get("holder", "")
    if not holder:
        return ""
    try:
        record = load(holder)
    except ValueError:
        return ""
    return holder if alive(record, now) else ""


def hold(slug, item, role, record, expect_turn=None, save_record=None):
    """Make `record` the holder of the item; PermissionError when it may not.

    `expect_turn` (a UI's `--expect-turn`) is checked under this lock, before
    the item is taken, so a dispatch never launches over a turn that changed.
    `save_record` (a not-yet-persisted session, from dispatch) is written under
    the same lock, after the claim is accepted and before the holder is
    published, so no watcher can see a holder whose session does not exist.
    """
    from . import board

    with store.locked(slug):
        header, history = store.read(slug, item)
        if expect_turn is not None and header.get("turn", "0") != str(expect_turn):
            raise PermissionError(
                f"{slug}/{item} moved to turn {header.get('turn', '0')} since it showed turn {expect_turn}; refresh and try again"
            )
        board.check_claim(
            header, role, record["id"], holder_alive(header), record.get("model"), history,
            store.load_config().get("models", {}).get("aliases", {}),
        )
        if save_record is not None:
            save(save_record)
        header["holder"] = record["id"]
        store.write(slug, item, header, history)


def every():
    """Every session record, oldest first."""
    found = []
    for name in sorted(os.listdir(directory())):
        if name.endswith(".json") and not name.startswith("."):
            record = load(name[: -len(".json")])
            if record:
                found.append(record)
    return sorted(found, key=lambda r: r.get("started", ""))


def group_alive(pgid):
    """Whether a process other than a zombie still belongs to the process group `pgid`."""
    try:
        names = os.listdir("/proc")
    except OSError:
        try:
            os.killpg(int(pgid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as source:
                fields = source.read().rpartition(")")[2].split()
        except OSError:
            continue
        if len(fields) > 2 and fields[0] not in ("Z", "X") and fields[2] == str(int(pgid)):
            return True
    return False


def groups_of(session_id):
    """The process groups with a live process that carries PANTHEON_SESSION=`session_id`.

    How a launch that could not save its pid is found again: dispatch gives
    the variable to everything it starts.
    """
    wanted = f"PANTHEON_SESSION={session_id}".encode()
    found = set()
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as source:
                if wanted not in source.read().split(b"\0"):
                    continue
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as source:
                fields = source.read().rpartition(")")[2].split()
        except OSError:
            continue
        if len(fields) > 2 and fields[0] not in ("Z", "X"):
            found.add(int(fields[2]))
    return found


def stop_group(pid, grace=5.0, process=None):
    """End every process of the group of `pid`: SIGTERM, then SIGKILL after `grace` seconds.

    True once no process of the group remains; False when that cannot be
    confirmed (a signal was refused or something survived SIGKILL). `process`
    is the Popen of the leader, collected as it ends.
    """
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(int(pid), sig)
        except ProcessLookupError:
            return not group_alive(pid)
        except PermissionError:
            return False
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if process:
                process.poll()
            if not group_alive(pid):
                return True
            time.sleep(0.05)
    return not group_alive(pid)


def harness_id(log_path):
    """The conversation id a `--json` first turn printed in the log, or ""."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as source:
            for line in source:
                if not line.startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "thread.started" and event.get("thread_id"):
                    return str(event["thread_id"])
    except (OSError, TypeError):
        pass
    return ""


def posted_since_launch(record):
    """Whether the item's turn moved past the one the session was launched for."""
    try:
        header, _ = store.read(record["repo"], record["item"])
        return int(header.get("turn", 0)) > int(record["launched_turn"])
    except (KeyError, TypeError, ValueError, OSError):
        return False


def outcome_of(record, state):
    """How an attempt ended, for the history of its turn."""
    if state == "finished":
        return "posteó"
    if str(record.get("cause", "")).startswith("no se pudo lanzar"):
        return "no se pudo lanzar"
    if state == "left":
        return "la sesión se dejó"
    if record.get("uncertain"):
        return "lanzamiento incierto"
    if str(record.get("cause", "")).startswith("pasó de max_turn_minutes"):
        return "cortado por max_turn_minutes"
    return "cayó"


def close_history(record, state):
    """The attempt history of `record` with its open attempt ended now."""
    history = [dict(entry) for entry in record.get("history", [])]
    if history and not history[-1].get("ended"):
        history[-1].update(ended=stamp(), outcome=outcome_of(record, state), cause=record.get("cause", ""))
    return history


def turn_history(slug, item, turn):
    """[(session id, attempt)] of every attempt made for one turn of an item, across sessions, oldest first."""
    found = [
        (record["id"], entry)
        for record in every()
        if record.get("repo") == slug and record.get("item") == item
        for entry in record.get("history", [])
        if str(entry.get("turn")) == str(turn)
    ]
    return sorted(found, key=lambda pair: (pair[1].get("launched", ""), pair[1].get("number", 0)))


def set_outcome(session_id, outcome, cause=None):
    """Replace the outcome (and cause) of the last attempt of a session: Elios learns why one died after it closed."""
    record = load(session_id)
    if record and record.get("history"):
        record["history"][-1]["outcome"] = outcome
        if cause is not None:
            record["history"][-1]["cause"] = cause
        save(record)


def close(record, state):
    """Close the session as `state` and delete the permissions generated for it."""
    from . import permissions, usage

    if record.get("mode") == "headless" and record.get("pid") and not running(record):
        record = usage.capture(record)
    permissions.remove_settings(record["id"])
    record = {**record, "history": close_history(record, state), "state": state, "ended": stamp()}
    save(record)
    return record


def settle(record):
    """Close a launched session whose process is gone; return the record, closed or not."""
    if (
        not record
        or record.get("mode") != "headless"
        or record.get("state") != "active"
        or not record.get("pid")
        or running(record)
    ):
        return record
    changes = {}
    if not record.get("harness_session"):
        changes["harness_session"] = harness_id(record.get("log"))
    return close({**record, **changes}, "finished" if posted_since_launch(record) else "died")


def settle_all():
    """Settle every launched session."""
    for record in every():
        settle(record)
