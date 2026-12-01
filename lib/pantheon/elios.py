"""Elios: the watcher that does the mechanical part of every board.

Each look (`Elios.tick`) goes through every repo and:

1. collects the agents it launched that finished;
2. keeps the lease of a launched agent whose process still runs: a long turn
   that runs no Pantheon command does not lose its item;
3. frees an item whose agent died without posting, or whose session stopped
   beating, and tells the human;
4. launches the agent of an approved turn that nobody holds;
5. tells the human about turns handed to them and steps that became ready.

Elios launches a turn at most once per approval. A turn that failed, or that
it had to free, waits for the human: `dispatch` retries it, and so does a new
`approve`. Elios never approves, posts, or opens an item.

What it already did lives in `<home>/elios.json`, not in the items. With no
such file, the first look records the human's pending turns and the ready
steps without notifying them.

Config, all optional:

    [elios]
    interval_seconds = 5
    notify = ["notify-send", "-a", "Pantheon", "{title}", "{body}"]   # [] disables it
    notify_only = ["repo"]   # repos where Elios watches and notifies but launches nothing
"""

import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading

from . import agents, board, dispatch, plans, sessions, store

ALREADY_RUNNING = 4
BEAT_SECONDS = 60
NOTIFY_TIMEOUT = 10
STEPS_SHOWN = 5
DEFAULTS = {
    "interval_seconds": 5,
    "notify": ["notify-send", "-a", "Pantheon", "{title}", "{body}"],
    "notify_only": [],
}
BY_HUMAN = re.compile(r"^## turn \d+ · human → ")


class AlreadyRunning(Exception):
    """Another Elios watches this home."""


def settings():
    merged = {**DEFAULTS, **store.load_config().get("elios", {})}
    for key in ("notify", "notify_only"):
        if not isinstance(merged[key], list) or not all(isinstance(v, str) for v in merged[key]):
            raise ValueError(f"[elios] {key} is a list of strings")
    return merged


def log(text):
    print(text, flush=True)


def notify(title, body):
    """Log the event and show it with the configured command; never fails."""
    log(f"{title}: {body}")
    try:
        command = [part.format(title=title, body=body) for part in settings()["notify"]]
        if command:
            subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, timeout=NOTIFY_TIMEOUT, check=True
            )
    except (OSError, ValueError, LookupError, subprocess.SubprocessError) as e:
        log(f"could not notify: {e}")


def state_path():
    return os.path.join(store.home(), "elios.json")


def load_state():
    """The saved state, or None when there is none to read."""
    try:
        with open(state_path(), encoding="utf-8") as source:
            state = json.load(source)
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(state, dict) or not all(isinstance(state.get(k), dict) for k in ("tried", "told", "ready")):
        return None
    return state


@contextlib.contextmanager
def single():
    """Hold the lock that makes this the only Elios of the home."""
    os.makedirs(store.home(), exist_ok=True)
    with open(os.path.join(store.home(), "elios.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise AlreadyRunning("Elios is already running") from e
        yield


def attempt_of(header):
    """What one launch attempt covers: this turn, under this approval."""
    return f"{header.get('turn', '')}@{header.get('approved', '')}"


def launchable(slug, ref, header, tried, notify_only):
    """Whether the turn is approved, an agent's, free, and not tried yet."""
    return bool(
        slug not in notify_only
        and header.get("approved")
        and header.get("next") in agents.parse_cast(header.get("cast", ""))
        and not sessions.holder_alive(header)
        and tried.get(ref) != attempt_of(header)
    )


def preview():
    """One line per turn the next look would launch, changing nothing.

    A turn whose holder is dead is left out: Elios frees it and waits for the human.
    """
    tried = (load_state() or {}).get("tried", {})
    notify_only = settings()["notify_only"]
    lines = []
    for slug, name, header, _ in store.items(store.repos()):
        ref = f"{slug}/{name}"
        try:
            if not header.get("holder") and launchable(slug, ref, header, tried, notify_only):
                lines.append(f"{ref}: {dispatch.run(slug, name, dry_run=True)}")
        except (dispatch.Refused, ValueError, OSError) as e:
            lines.append(f"{ref}: cannot launch: {e}")
    return lines


class Elios:
    def __init__(self):
        saved = load_state()
        self.baseline = saved is None
        self.state = saved or {"tried": {}, "told": {}, "ready": {}}
        self.saved = None if self.baseline else json.dumps(self.state, sort_keys=True)
        self.errors = {}

    def save(self):
        text = json.dumps(self.state, sort_keys=True)
        if text != self.saved:
            store.write_text(state_path(), json.dumps(self.state, indent=2, sort_keys=True) + "\n")
            self.saved = text

    def guarded(self, key, action, *args):
        """Run one action; a failure is logged once and does not stop the others."""
        try:
            action(*args)
            self.errors.pop(key, None)
        except Exception as e:  # one broken item must not stop the watch
            text = f"{type(e).__name__}: {e}"
            if self.errors.get(key) != text:
                self.errors[key] = text
                log(f"error in {key}: {text}")

    def tick(self):
        dispatch.reap()
        if self.baseline:
            # Recorded before acting, so a restart in between does not repeat this.
            self.tell()
            self.baseline = False
            self.save()
        notify_only = settings()["notify_only"]
        for slug, name, header, _ in store.items(store.repos()):
            if header.get("holder"):
                self.guarded(f"holder of {slug}/{name}", self.watch_holder, slug, name, header)
        for slug, name, header, _ in store.items(store.repos()):
            self.guarded(f"launch of {slug}/{name}", self.launch, slug, name, header, notify_only)
        self.tell()
        self.save()

    def tell(self):
        found = store.items(store.repos())
        for slug, name, header, history in found:
            self.guarded(f"turn of {slug}/{name}", self.tell_turn, f"{slug}/{name}", header, history)
            if header.get("kind") == "plan":
                pairs = [(n, h) for s, n, h, _ in found if s == slug]
                self.guarded(f"steps of {slug}/{name}", self.tell_ready, f"{slug}/{name}", header, pairs)

    def watch_holder(self, slug, name, header):
        """Beat for a launched agent that still runs; free the item of a dead session."""
        holder = header["holder"]
        record = sessions.load(holder)
        if record and record.get("state") == "active" and record.get("pid") and sessions.running(record):
            if record.get("mode") == "headless":
                beat = sessions.parse_stamp(record.get("heartbeat"))
                limit = min(BEAT_SECONDS, sessions.lease_seconds() / 3)
                if beat is None or (sessions.utcnow() - beat).total_seconds() >= limit:
                    sessions.touch(record)
                return
        if sessions.holder_alive(header):
            return
        with store.locked(slug):
            current, history = store.read(slug, name)
            if current.get("holder") != holder or sessions.holder_alive(current):
                return
            record = sessions.load(holder)
            died = bool(record and record.get("mode") == "headless" and not sessions.running(record))
            # Saved before the item is freed, so a restart in between cannot relaunch it.
            if current.get("approved"):
                self.state["tried"][f"{slug}/{name}"] = attempt_of(current)
                self.save()
            current["holder"] = ""
            store.write(slug, name, current, history)
            if died:
                sessions.save({**record, "state": "left"})
        role = current.get("next", "")
        retry = f" Retry: pantheon dispatch {slug}/{name}" if current.get("approved") else ""
        if died:
            notify(
                f"{slug}/{name}: {role} died",
                f"{record['agent']} [{holder}] ended without posting. Log: {record.get('log') or '(none)'}.{retry}",
            )
        else:
            notify(f"{slug}/{name}: {role} lease expired", f"Session {holder} stopped responding; the item is free.{retry}")

    def launch(self, slug, name, header, notify_only):
        ref = f"{slug}/{name}"
        # A holder set since the first pass is that pass's to judge, on the next look.
        if header.get("holder") or not launchable(slug, ref, header, self.state["tried"], notify_only):
            return
        try:
            message = dispatch.run(slug, name)
        except dispatch.Busy:
            return  # the previous process is still closing; the next look tries again
        except (dispatch.Refused, ValueError, OSError) as e:
            message, title = str(e), f"{ref}: could not launch {header.get('next')}"
        else:
            title = f"{ref}: join as {header.get('next')}" if message.startswith(dispatch.MANUAL) else ""
        self.state["tried"][ref] = attempt_of(header)
        self.save()
        if title:
            notify(title, message)
        else:
            log(message)

    def tell_turn(self, ref, header, history):
        """Tell the human, once per turn, that it is theirs; not when they left it there."""
        turn = header.get("turn", "0")
        if header.get("next") != "human" or self.state["told"].get(ref) == turn:
            return
        self.state["told"][ref] = turn
        if self.baseline or BY_HUMAN.match(board.last_post(history)):
            return
        why = [part for part in (header.get("verdict"), header.get("reason")) if part]
        notify(f"{ref}: your turn", " · ".join(why + [header.get("title") or f"turn {turn}"]))

    def tell_ready(self, ref, header, pairs):
        """Tell the human which steps of an approved plan became ready."""
        if not plans.approved(header):
            return
        version = header["plan_version"]
        known = self.state["ready"].get(ref, {})
        told = known.get("steps", []) if known.get("version") == version else []
        new = [step for step, _, _, state, _ in plans.step_states(header, pairs) if state == "ready" and step not in told]
        if not new:
            return
        self.state["ready"][ref] = {"version": version, "steps": sorted(told + new)}
        if self.baseline:
            return
        shown = ", ".join(map(str, new[:STEPS_SHOWN]))
        more = f" and {len(new) - STEPS_SHOWN} more" if len(new) > STEPS_SHOWN else ""
        notify(f"{ref}: steps ready", f"Step {shown}{more} can start; each one needs its item and your approval.")


def serve(once=False, interval=None):
    """Watch until SIGTERM or Ctrl-C; agents already launched keep running."""
    stop = threading.Event()
    with single():
        watcher = Elios()
        if once:
            watcher.tick()
            return
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        log(f"Elios watches {store.boards_root()}")
        while not stop.is_set():
            watcher.guarded("look", watcher.tick)
            stop.wait(pause(interval))


def pause(interval):
    """Seconds until the next look; a broken config does not stop the watch."""
    try:
        return max(0.1, float(interval or settings()["interval_seconds"]))
    except (TypeError, ValueError, OSError):
        return DEFAULTS["interval_seconds"]
