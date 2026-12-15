"""Elios: the watcher that does the mechanical part of every board.

Each look (`Elios.tick`) goes through every repo and:

1. collects the agents it launched that finished, closing their sessions and
   capturing their tokens;
2. cuts an attempt that runs past `[sessions] max_turn_minutes` (60): SIGTERM
   to its process group, SIGKILL after 10 s, and only once no process of the
   group remains is the session `died` and the item free;
3. settles a launch that could not save its pid: dispatch leaves a durable
   mark before it starts the process, and Elios finds the group by its
   PANTHEON_SESSION, stops it, clears the mark and launches again;
4. keeps the lease of a launched agent whose process still runs;
5. frees an item whose agent died without posting and launches it once more
   (the conversation is resumed when the agent kept one); the second death
   hands the turn to the orchestrator when the item's plan has one, and to the
   human otherwise (so does an agent out of balance). Each death leaves a report in the item: the
   last log lines, `git status --short`, the duration and the cause;
6. marks an agent unavailable when an attempt ended with a billing, balance,
   quota or usage-limit warning (`agents.state_path`), hands that turn to the
   human without spending the retry, and checks the marked agents: at their
   release time or every `[elios] recheck_minutes`, with a one-word probe;
7. makes the commit a coder asked for instead of making it itself (its
   sandbox may keep `.git` read-only), before any checker runs; a commit that
   fails is told and the turn goes to the human, with no retry;
8. launches the agent of an approved turn that nobody holds, unless the agent
   is unavailable: that turn waits, with one notice;
9. tells the human about turns handed to them and steps that became ready.

Every action of Elios leaves a note with the key `alert` in the item and a
desktop notice. Failures use "falló X porque Y; decidí Z; sigo". `pantheon
alerts --failures` lists failures. Elios never approves, posts, or opens an item.

What it already did lives in `<home>/elios.json`, not in the items; a file
that exists and cannot be read stops Elios instead of passing for a first
start. Each start is silent about the turns and steps already pending, but
launches the approved turns.

Config, all optional:

    [elios]
    interval_seconds = 5
    recheck_minutes = 30
    max_launches_per_agent = 2
    notify = ["notify-send", "-a", "Pantheon", "{title}", "{body}"]   # [] disables it
    notify_only = ["repo"]   # repos where Elios watches and notifies but launches nothing
"""

import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import agents, board, commits, dispatch, forge, orchestrator, permissions, plans, sessions, store

ALREADY_RUNNING = 4
STATE_UNREADABLE = 5
BEAT_SECONDS = 60
NOTIFY_TIMEOUT = 10
STEPS_SHOWN = 5
TERM_GRACE = 10.0
LAUNCH_GRACE = 15
PROBE_TIMEOUT = 120
LOG_LINES = 15
LINE_WIDTH = 300
UNIT = "pantheon-elios.service"
DEFAULTS = {
    "interval_seconds": 5,
    "recheck_minutes": 30,
    "max_launches_per_agent": 2,
    "notify": ["notify-send", "-a", "Pantheon", "{title}", "{body}"],
    "notify_only": [],
}
REQUIRED_STATE = ("tried", "told", "ready")
OPTIONAL_STATE = ("retried", "uncertain", "waiting", "waiting_order", "agent_turns", "recovering", "manual_turns")
BY_HUMAN = re.compile(r"^## turn \d+ · human → ")


class AlreadyRunning(Exception):
    """Another Elios watches this home."""


class StateError(ValueError):
    """`elios.json` exists and cannot be read."""


def settings():
    merged = {**DEFAULTS, **store.load_config().get("elios", {})}
    for key in ("notify", "notify_only"):
        if not isinstance(merged[key], list) or not all(isinstance(v, str) for v in merged[key]):
            raise ValueError(f"[elios] {key} is a list of strings")
    minutes = merged["recheck_minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        raise ValueError("[elios] recheck_minutes is a positive number")
    limit = merged["max_launches_per_agent"]
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("[elios] max_launches_per_agent is a positive integer")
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
    """The saved state, or None on a first start; StateError when the file exists and cannot be read."""
    try:
        with open(state_path(), encoding="utf-8") as source:
            state = json.load(source)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise StateError(f"cannot read {state_path()}: {e}") from e
    if not isinstance(state, dict) or not all(isinstance(state.get(k), dict) for k in REQUIRED_STATE):
        raise StateError(f"cannot read {state_path()}: it lacks {', '.join(REQUIRED_STATE)}")
    for key in OPTIONAL_STATE:
        if not isinstance(state.setdefault(key, {}), dict):
            raise StateError(f"cannot read {state_path()}: {key} is not a table")
    return state


def empty_state():
    return {key: {} for key in REQUIRED_STATE + OPTIONAL_STATE}


@contextlib.contextmanager
def single():
    """Hold the lock that makes this the only Elios of the home."""
    os.makedirs(store.home(), exist_ok=True)
    with open(os.path.join(store.home(), "elios.lock"), "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise AlreadyRunning("Elios is already running") from e
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))
        lock.flush()
        yield


def lock_status():
    """Whether the existing lock is held, and its owner's PID; never create a file."""
    try:
        with open(os.path.join(store.home(), "elios.lock"), encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                value = lock.read().strip()
                return True, int(value) if value.isdecimal() else None
    except FileNotFoundError:
        pass
    return False, None


def unit_status():
    """Read systemd's properties, including when its user bus is unavailable."""
    properties = {}
    error = None
    try:
        result = systemctl("show", UNIT, "--property=ActiveState,UnitFileState,MainPID")
        if result.returncode:
            error = (result.stderr or result.stdout).strip()
        else:
            properties = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    except (OSError, subprocess.SubprocessError) as exc:
        error = str(exc)
    pid = properties.get("MainPID", "0")
    return {
        "unit": UNIT,
        "active": properties.get("ActiveState") == "active",
        "enabled": properties.get("UnitFileState") in ("enabled", "enabled-runtime"),
        "active_state": properties.get("ActiveState"),
        "unit_file_state": properties.get("UnitFileState"),
        "pid": int(pid) if pid.isdecimal() else None,
        "error": error,
    }


def status():
    """A pure snapshot of the watcher, systemd and executable discovery."""
    state = load_state() or {}
    alive, pid = lock_status()
    path = state.get("path", os.environ.get("PATH", os.defpath))
    found = {}
    for name, spec in agents.definitions().items():
        command = spec["launch"]
        found[name] = {
            "enabled": spec["enabled"],
            "headless": spec["headless"],
            "executable": shutil.which(command[0].replace("{skill}", agents.SKILL_DIR), path=path) if command else None,
        }
    return {
        "alive": alive,
        "pid": pid,
        "last_tick": state.get("last_tick"),
        "systemd": unit_status(),
        "path": path,
        "agents": found,
    }


def attempt_of(header):
    """What one launch attempt covers: this turn, under this approval (each one has its own id)."""
    return f"{header.get('turn', '')}@{header.get('approval') or header.get('approved', '')}"


def launchable(slug, ref, header, tried, notify_only):
    """Whether the turn is approved, an agent's, free, not tried yet, and its commit exists."""
    return bool(
        not header.get("closed")
        and slug not in notify_only
        and header.get("approved")
        and header.get("next") in agents.parse_cast(header.get("cast", ""))
        and not header.get("pending_commit")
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


def duration_text(record):
    began = sessions.parse_stamp(record.get("launched")) or sessions.parse_stamp(record.get("started"))
    ended = sessions.parse_stamp(record.get("ended")) or sessions.utcnow()
    if began is None:
        return "desconocida"
    seconds = max(0, int((ended - began).total_seconds()))
    return f"{seconds // 60} min {seconds % 60} s"


def useful_lines(text):
    """The lines an agent wrote, without the two header lines dispatch adds to every attempt."""
    return [
        line.rstrip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("===== ") and not line.startswith("$ ")
    ]


def attempt_number(record):
    """Which attempt of its turn this session's last launch was (a retry in a new session continues the count)."""
    return record.get("turn_attempt") or record.get("attempt", 1)


def history_lines(history, current):
    """The attempts of one turn as report lines: launch, end, whether it resumed, and how it ended."""
    lines = []
    for session_id, entry in history:
        marks = [mark for mark, on in (("retoma la conversación", entry.get("resumed")), ("reintento", entry.get("retry"))) if on]
        lines.append(
            f"- intento {entry.get('number')} ({session_id}{', este' if session_id == current else ''}): "
            f"lanzado {entry.get('launched') or '?'}, terminó {entry.get('ended') or 'sin cerrar'}, "
            f"resultado: {entry.get('outcome') or 'en curso'}"
            + (f" ({entry['cause']})" if entry.get("cause") else "")
            + (f"; {', '.join(marks)}" if marks else "")
        )
    return "\n".join(lines)


def crash_report(record, cause, log_text, history=()):
    """The text of the report a dead attempt leaves in its item; it states what the log lacks."""
    lines = useful_lines(log_text)[-LOG_LINES:]
    if lines:
        shown = "\n".join("    " + line[:LINE_WIDTH] for line in lines)
    elif record.get("agent") == "claude":
        shown = (
            "    (sin líneas útiles: Claude corre con --output-format stream-json y escribe su resultado como eventos en vivo, "
            "así que un intento colgado o cortado puede dejar el log sin el resultado final)"
        )
    else:
        shown = "    (sin líneas útiles: el agente no escribió nada en el log de este intento)"
    status = store.git(record.get("cwd"), "status", "--short") if record.get("cwd") else None
    changes = "\n".join("    " + line for line in status.splitlines()) if status else "    (sin cambios)"
    if status is None:
        changes = "    (no se pudo leer: el worktree no existe o git falló)"
    previous = history_lines(history, record["id"]) if history else "- (sin historial de intentos)"
    return (
        f"Informe de caída de {record.get('role')} con {record.get('agent')} "
        f"(sesión {record['id']}, intento {attempt_number(record)})\n\n"
        f"- causa: {cause}\n"
        f"- duración: {duration_text(record)}\n"
        f"- log: {record.get('log') or '(ninguno)'}\n\n"
        f"Intentos de este turno ({len(history)} hasta ahora):\n\n{previous}\n\n"
        f"Últimas líneas del log:\n\n{shown}\n\n"
        f"git status --short del worktree:\n\n{changes}"
    )


def unit_text():
    """The systemd user unit, with this installation's command and the PATH of the shell that installs it."""
    with open(os.path.join(agents.SKILL_DIR, "systemd", UNIT), encoding="utf-8") as source:
        template = source.read()

    def quoted(value):
        value = value.replace("%", "%%").replace("$", "$$").replace("\\", "\\\\").replace('"', '\\"')
        return f'"{value}"' if any(c in value for c in " \t\"'\\") else value

    command = ["/usr/bin/env", *shlex.split(permissions.command()), "elios"]
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin").replace("%", "%%")
    return template.replace("@EXEC@", " ".join(quoted(part) for part in command)).replace("@PATH@", path)


def unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "systemd", "user", UNIT)


def systemctl(*args):
    return subprocess.run(("systemctl", "--user", *args), capture_output=True, text=True, check=False, timeout=10)


def install():
    """Write the user unit and enable it; the lines to print. ValueError says what to run by hand."""
    alive, pid = lock_status()
    linger = "To keep Elios running after logout: loginctl enable-linger $USER"
    if alive and not unit_status()["active"]:
        return [
            f"A manual Elios is already running (PID {pid}); stop it before installing the unit.",
            "Then run pantheon elios --install again.",
            linger,
        ]
    path = unit_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    store.write_text(path, unit_text())
    lines = [f"wrote {path}"]
    for args in (("daemon-reload",), ("enable", "--now", "pantheon-elios")):
        try:
            result = systemctl(*args)
        except (OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"{path} is written; run `systemctl --user {' '.join(args)}` yourself: {e}") from e
        if result.returncode:
            raise ValueError(
                f"{path} is written; `systemctl --user {' '.join(args)}` failed: {(result.stderr or result.stdout).strip()}"
            )
        lines.append(f"systemctl --user {' '.join(args)}")
    return [*lines, linger]


class Elios:
    def __init__(self):
        saved = load_state()
        self.baseline = True
        self.state = saved or empty_state()
        self.saved = None if saved is None else json.dumps(self.state, sort_keys=True)
        self.errors = {}
        self.stuck = set()
        self.silent = set()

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
        except Exception as e:
            text = f"{type(e).__name__}: {e}"
            if self.errors.get(key) != text:
                self.errors[key] = text
                log(f"error in {key}: {text}")

    def tick(self):
        dispatch.reap()
        if self.baseline:
            self.tell()
            self.baseline = False
            self.save()
        notify_only = settings()["notify_only"]
        self.guarded("overdue attempts", self.cut_overdue)
        self.guarded("uncertain launches", self.settle_uncertain_launches)
        self.guarded("unfinished recoveries", self.finish_recoveries)
        self.guarded("stale waits", self.clean_waiting)
        self.guarded("unavailable agents", self.review_agents)
        for slug, name, header, _ in store.items(store.repos()):
            if header.get("holder"):
                self.guarded(f"holder of {slug}/{name}", self.watch_holder, slug, name, header)
        for slug, name, header, _ in store.items(store.repos()):
            if header.get("pending_commit"):
                self.guarded(f"commit of {slug}/{name}", self.commit_pending, slug, name)
            if header.get("pending_pr"):
                self.guarded(f"request of {slug}/{name}", self.open_pending_pr, slug, name)
        items = store.items(store.repos())
        for slug, name, header, _ in items:
            self.guarded(f"queue of {slug}/{name}", self.queue_turn, slug, name, header, notify_only)
        items.sort(key=lambda item: abs(self.state["waiting_order"].get(f"{item[0]}/{item[1]}", 0)))
        for slug, name, header, _ in items:
            self.guarded(f"launch of {slug}/{name}", self.launch, slug, name, header, notify_only)
        self.tell()
        self.state.update(last_tick=sessions.stamp(), pid=os.getpid(), path=os.environ.get("PATH", os.defpath))
        self.save()

    def tell(self):
        found = store.items(store.repos())
        notify_only = settings()["notify_only"]
        for slug, name, header, history in found:
            if header.get("closed"):
                continue
            self.guarded(f"turn of {slug}/{name}", self.tell_turn, f"{slug}/{name}", header, history)
            if slug in notify_only:
                self.guarded(f"agent turn of {slug}/{name}", self.tell_agent_turn, f"{slug}/{name}", header)
            if header.get("kind") == "plan":
                pairs = [(n, h) for s, n, h, _ in found if s == slug]
                self.guarded(f"steps of {slug}/{name}", self.tell_ready, f"{slug}/{name}", header, pairs)

    def watch_holder(self, slug, name, header):
        """Beat for a launched agent that still runs; free the item of a dead session."""
        holder = header["holder"]
        ref = f"{slug}/{name}"
        record = sessions.settle(sessions.load(holder))
        active = bool(record and record.get("state") == "active")
        if active and record.get("pid") and sessions.running(record):
            if record.get("mode") == "headless":
                beat = sessions.parse_stamp(record.get("heartbeat"))
                limit = min(BEAT_SECONDS, sessions.lease_seconds() / 3)
                if beat is None or (sessions.utcnow() - beat).total_seconds() >= limit:
                    sessions.touch(record)
                return
        if active and record.get("launching") and not record.get("pid"):
            return
        if sessions.holder_alive(header):
            return
        with store.locked(slug):
            current, history = store.read(slug, name)
            if current.get("closed") or current.get("holder") != holder or sessions.holder_alive(current):
                return
            record = sessions.load(holder)
            died = bool(record and record.get("mode") == "headless" and record.get("state") == "died")
            if current.get("approved"):
                self.state["tried"][ref] = attempt_of(current)
            if died:
                self.state["recovering"][ref] = {"session": holder}
            self.save()
            current["holder"] = ""
            store.write(slug, name, current, history)
        if died:
            self.finish_death(slug, name, current, record)
        else:
            role = current.get("next", "")
            self.alert(
                slug,
                name,
                f"la sesión {holder} de {role}",
                "dejó de responder y su lease venció",
                "liberar el ítem; el turno espera al humano",
                title=f"{ref}: {role} lease expired",
            )

    def finish_death(self, slug, name, header, record):
        """Decide what follows a death; the journal entry stays until it is done, so a restart completes it."""
        ref = f"{slug}/{name}"
        self.state["recovering"].setdefault(ref, {"session": record["id"]})
        self.after_death(slug, name, header, record)
        self.state["recovering"].pop(ref, None)
        self.save()

    def finish_recoveries(self):
        """Complete the deaths that a previous Elios freed but did not finish deciding."""
        for ref, journal in list(self.state["recovering"].items()):
            slug, _, name = ref.partition("/")
            try:
                header, _ = store.read(slug, name)
            except (OSError, ValueError):
                header = None
            record = sessions.load(journal.get("session", ""))
            if header is None or header.get("holder") or not record or record.get("state") != "died":
                del self.state["recovering"][ref]
                self.save()
                continue
            self.guarded(f"recovery of {ref}", self.finish_death, slug, name, header, record)

    def after_death(self, slug, name, header, record):
        """A launched attempt ended without posting: report it, then retry once, hand over, or mark the agent."""
        ref = f"{slug}/{name}"
        role = header.get("next", "")
        agent = record.get("agent", "")
        cause = record.get("cause") or "el proceso terminó sin postear"
        text = agents.read_log(record.get("log"), record.get("log_offset", 0))
        warning = agents.detect_billing(agent, text)
        if warning:
            cause = f"{agent} avisó de saldo o cuota agotados ({warning[0]})"
            sessions.set_outcome(record["id"], "sin saldo o cuota", cause)
        signature = f"sesión {record['id']}, intento {attempt_number(record)})"
        history = sessions.turn_history(slug, name, record.get("launched_turn"))
        if not any(signature in body for _, _, body in board.keyed_notes(store.read(slug, name)[1], "crash")):
            self.note(slug, name, crash_report(record, cause, text, history), "crash")
        failed = f"el intento {attempt_number(record)} de {role} con {agent} ({record['id']})"
        if warning:
            cause_text, until = warning
            agents.mark_unavailable(agent, cause_text, until, record.get("model", ""))
            who = self.hand_over(slug, name, f"{agent} sin saldo o cuota")
            hours = f" hasta {until}" if until else ""
            self.alert(
                slug,
                name,
                failed,
                f"{agent} avisó de saldo o cuota agotados ({cause_text})",
                f"marcar {agent} no disponible{hours} y pasar el turno al {who} sin gastar el reintento",
            )
            return
        if not header.get("approved"):
            self.alert(slug, name, failed, cause, "dejar el ítem libre: ya no está aprobado")
            return
        attempt = attempt_of(header)
        journal = self.state["recovering"].setdefault(ref, {"session": record["id"]})
        if "spent" in journal:
            spent = journal["spent"]
        else:
            book = self.state["uncertain"] if record.get("uncertain") else self.state["retried"]
            spent = journal["spent"] = book.get(ref) == attempt
            book[ref] = attempt
        if not spent:
            self.state["tried"].pop(ref, None)
            self.silent.add(ref)
        self.save()
        if spent:
            who = self.hand_over(slug, name, f"el intento de {role} cayó dos veces")
            self.alert(
                slug,
                name,
                failed,
                cause,
                f"no relanzar más y pasar el turno al {who}",
                title=f"{ref}: {role} died again",
            )
        else:
            decided = "limpiar la marca y relanzarlo sin gastar el reintento" if record.get("uncertain") else "relanzarlo una vez"
            self.alert(slug, name, failed, cause, decided, title=f"{ref}: {role} died, retrying")

    def hand_over(self, slug, name, reason):
        """Give the turn to the orchestrator of the item's mandate, or to the human, with `reason`.

        The turn number stays and the notice goes with the alert. Returns who
        took it, as the alert names them: `orquestador` or `humano`.
        """
        with store.locked(slug):
            header, history = store.read(slug, name)
            board.check_open(header)
            operator = "orchestrator" if orchestrator.mandate_of(slug, header) else "human"
            who = "orquestador" if operator == "orchestrator" else "humano"
            if header.get("next") in ("human", "orchestrator") or header.get("holder"):
                return who
            if operator == "orchestrator":
                header["resume_role"] = header.get("next", "")
            header.update(next=operator, reason=reason, updated=board.now_stamp())
            store.write(slug, name, header, history)
        if operator == "human":
            self.state["told"][f"{slug}/{name}"] = header.get("turn", "0")
            self.save()
        return who

    def note(self, slug, name, text, key):
        try:
            with store.locked(slug):
                header, history = store.read(slug, name)
                header, history = board.apply_note(header, history, "elios", text, key=key)
                store.write(slug, name, header, history)
        except (OSError, ValueError) as e:
            log(f"could not write the {key} note of {slug}/{name}: {e}")

    def alert(self, slug, name, failed, because, decided, title=None, body=None):
        """Leave the `alert` note of an action of Elios and send the desktop notice (`body` replaces its text)."""
        text = f"falló {failed} porque {because}; decidí {decided}; sigo"
        self.note(slug, name, text, "alert")
        notify(title or f"{slug}/{name}: alert", body or text)

    def open_pending_pr(self, slug, name):
        """Attempt a queued request once, recording either its URL or a failure."""
        with store.locked(slug):
            header, history = store.read(slug, name)
            if not header.pop("pending_pr", None):
                return
            store.write(slug, name, header, history)
        if header.get("mr") or not store.load_config().get("forge", {}).get("auto_pr", True):
            return
        try:
            number, url = forge.open_request(slug, name, header, history)
        except (forge.Failed, OSError, ValueError, KeyError) as error:
            with store.locked(slug):
                current, history = store.read(slug, name)
                current.pop("pending_pr", None)
                current.update(next="human", reason="no se pudo abrir el PR/MR", holder="")
                store.write(slug, name, current, history)
            self.alert(slug, name, "abrir el PR/MR", f"{error}\nAcción requerida", "dejar el turno en tus manos, sin reintentar")
            return
        with store.locked(slug):
            current, history = store.read(slug, name)
            if not current.get("mr"):
                current["mr"] = number
                current, history = board.apply_note(current, history, "elios", f"PR/MR: {url}", key="delivery")
            store.write(slug, name, current, history)

    def commit_pending(self, slug, name):
        """Make the commit a coder asked for, outside its sandbox, and record its SHA in the item.

        Only runs once the turn is free: the coder posted it and no session of
        the item is alive. Until the SHA is recorded, `launchable` keeps the
        next role waiting, so a checker never sees a commit that does not exist.
        """
        header, _ = store.read(slug, name)
        if sessions.holder_alive(header):
            return
        paths, message = commits.pending(header)
        try:
            sha = commits.make(header.get("worktree", ""), paths, message)
        except (commits.Failed, ValueError, OSError) as e:
            self.fail_commit(slug, name, str(e))
            return
        with store.locked(slug):
            current, history = store.read(slug, name)
            if commits.pending(current)[0] != paths:
                return
            current = dict(current)
            current["commit"] = sha
            current.pop("pending_commit", None)
            current.pop("pending_message", None)
            text = f"commit: {sha}\npaths: {', '.join(paths)}\nmessage: {message}"
            current, history = board.apply_note(current, history, "elios", text, key="commit")
            store.write(slug, name, current, history)

    def fail_commit(self, slug, name, reason):
        """Leave the reason in the item and hand the turn to the human; the request is not retried."""
        with store.locked(slug):
            current, history = store.read(slug, name)
            if not current.get("pending_commit"):
                return
            current = dict(current)
            current.pop("pending_commit", None)
            current.pop("pending_message", None)
            current.update(next="human", reason=" ".join(f"no se pudo commitear: {reason}".split())[:200], holder="")
            store.write(slug, name, current, history)
        self.alert(
            slug,
            name,
            "el commit que pidió el coder",
            reason,
            "dejar el turno en tus manos, sin reintentar",
            title=f"{slug}/{name}: commit failed",
        )

    def cut_overdue(self):
        """Stop the launched attempts that run past `[sessions] max_turn_minutes`."""
        limit = sessions.max_turn_seconds()
        for record in sessions.every():
            if (
                record.get("mode") != "headless"
                or record.get("state") != "active"
                or not record.get("pid")
                or not sessions.running(record)
            ):
                continue
            began = sessions.parse_stamp(record.get("launched")) or sessions.parse_stamp(record.get("started"))
            if began is not None and (sessions.utcnow() - began).total_seconds() > limit:
                self.guarded(f"cut of {record['id']}", self.cut, record, limit)

    def cut(self, record, limit):
        """SIGTERM to the group, SIGKILL after TERM_GRACE, and the session closes only once nothing of it remains."""
        process = next((p for p in dispatch.children if p.pid == record["pid"]), None)
        slug, name = record.get("repo", ""), record.get("item", "")
        minutes = f"{limit / 60:g}"
        if not sessions.stop_group(record["pid"], grace=TERM_GRACE, process=process):
            if record["id"] not in self.stuck:
                self.stuck.add(record["id"])
                why = f"el grupo {record['pid']} sigue vivo tras SIGTERM y SIGKILL, o no pude señalarlo"
                if slug and name:
                    self.alert(slug, name, f"cortar {record['id']}", why, "mantener el ítem tomado y reintentar en la próxima pasada")
                else:
                    notify(f"{record['id']}: cannot cut", why)
            return
        cause = f"pasó de max_turn_minutes ({minutes} min): SIGTERM al grupo, SIGKILL a los {TERM_GRACE:g} s si no cedía"
        closed = sessions.settle({**(sessions.load(record["id"]) or record), "cause": cause})
        if closed.get("state") == "finished" and slug and name:
            self.alert(slug, name, f"{record['id']} siguió vivo tras postear", cause, "cortarlo; el turno ya había avanzado")

    def settle_uncertain_launches(self):
        """Resolve the launches that left a mark but never saved a pid."""
        for record in sessions.every():
            if record.get("state") != "active" or not record.get("launching") or record.get("pid"):
                continue
            marked = sessions.parse_stamp(record["launching"])
            if marked is None or (sessions.utcnow() - marked).total_seconds() >= LAUNCH_GRACE:
                self.guarded(f"launch of {record['id']}", self.settle_uncertain, record)

    def settle_uncertain(self, record):
        groups = sessions.groups_of(record["id"])
        if not all([sessions.stop_group(group, grace=TERM_GRACE) for group in sorted(groups)]):
            if record["id"] not in self.stuck:
                self.stuck.add(record["id"])
                notify(f"{record.get('repo')}/{record.get('item')}: launch unresolved", f"could not stop the processes of {record['id']}")
            return
        found = f"encontré y detuve los grupos {sorted(groups)}" if groups else "no encontré ningún proceso"
        cause = f"el lanzamiento no guardó su pid ({found}); marca limpiada"
        sessions.close({**(sessions.load(record["id"]) or record), "launching": "", "uncertain": True, "cause": cause}, "died")

    def check_merge(self, slug, name, header):
        if header.get("next") not in board.CHECKERS or not header.get("commit"):
            return True
        producer = next((role for role in board.flow_of(header) if role in board.BUILDERS), None)
        if not producer:
            return True
        repo = store.main_checkout(slug)
        if not repo:
            raise ValueError("no se pudo encontrar el checkout principal")
        remote = subprocess.run(("git", "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"), cwd=repo, capture_output=True, text=True)
        base = remote.stdout.strip().removeprefix("origin/") if remote.returncode == 0 else ""
        if not base:
            branch = subprocess.run(("git", "symbolic-ref", "--quiet", "--short", "HEAD"), cwd=repo, capture_output=True, text=True)
            base = branch.stdout.strip()
        if not base:
            raise ValueError("no se pudo determinar la rama base local")
        result = subprocess.run(("git", "merge-tree", "--write-tree", "--name-only", "-z", f"refs/heads/{base}", header["commit"]), cwd=repo, capture_output=True)
        error = result.stderr.decode("utf-8", "replace")
        if result.returncode not in (0, 1) and ("unknown option" in error or "unknown subcommand" in error or "not a git command" in error):
            with store.locked(slug):
                current, history = store.read(slug, name)
                if not list(board.keyed_notes(history, "merge-check-unavailable")):
                    current, history = board.apply_note(current, history, "elios", "Git no admite merge-tree --write-tree; no se comprobó el conflicto con la base.", key="merge-check-unavailable")
                    store.write(slug, name, current, history)
            return True
        if result.returncode == 0:
            return True
        parts = result.stdout.decode("utf-8", "replace").split("\0")
        files = []
        for part in parts[1:]:
            if not part:
                break
            files.append(part)
        if result.returncode != 1 or not files:
            raise ValueError(f"falló merge-tree: {error.strip() or 'sin lista de conflictos'}")
        with store.locked(slug):
            current, history = store.read(slug, name)
            if current.get("holder") or current.get("next") != header.get("next") or current.get("commit") != header.get("commit") or current.get("turn") != header.get("turn"):
                return False
            current = dict(current)
            current.update(next=producer, turn=str(int(current.get("turn", "0")) + 1), verdict="", findings="")
            current, history = board.apply_note(current, history, "elios", f"Conflictos con {base}:\n" + "\n".join(f"- {path}" for path in files) + f"\nHaz rebase sobre {base} y vuelve a publicar el commit.", key="merge-conflict")
            store.write(slug, name, current, history)
        return False

    def launch(self, slug, name, header, notify_only):
        ref = f"{slug}/{name}"
        if header.get("holder"):
            return
        if not launchable(slug, ref, header, self.state["tried"], notify_only):
            return
        role = header["next"]
        agent = agents.parse_cast(header["cast"])[role][0]
        active = sum(1 for record in sessions.every() if record.get("agent") == agent
                     and record.get("mode") == "headless" and sessions.running(record))
        if active >= settings()["max_launches_per_agent"]:
            return
        was_waiting = ref in self.state["waiting"] and self.state["waiting_order"].get(ref, 0) <= 0 and agent not in agents.unavailable()
        try:
            if not self.check_merge(slug, name, header):
                return
            message = dispatch.run(slug, name)
        except (dispatch.Busy, dispatch.Unsettled):
            return
        except dispatch.Unavailable as e:
            self.wait_for_agent(slug, name, header, e)
            return
        except (dispatch.Refused, ValueError, OSError) as e:
            if store.read(slug, name)[0].get("closed"):
                return
            self.state["tried"][ref] = attempt_of(header)
            self.state["waiting"].pop(ref, None)
            self.state["waiting_order"].pop(ref, None)
            self.save()
            role = header.get("next")
            self.alert(
                slug, name, f"lanzar {role}", str(e), "dejar el turno esperando al humano", title=f"{ref}: could not launch {role}"
            )
            return
        self.state["tried"][ref] = attempt_of(header)
        self.state["waiting"].pop(ref, None)
        self.state["waiting_order"].pop(ref, None)
        self.save()
        role = header.get("next")
        if message.startswith(dispatch.MANUAL):
            self.silent.discard(ref)
            log(message)
            if self.state["manual_turns"].get(ref) == header.get("turn"):
                return
            self.state["manual_turns"][ref] = header.get("turn")
            self.save()
            agent = agents.parse_cast(header["cast"])[role][0]
            notice = f"{ref}: le toca a {role} ({agent})"
            self.note(slug, name, f"{notice}. {message}", "alert")
            notify(notice, message)
        elif ref in self.silent:
            self.silent.discard(ref)
            log(message)
        else:
            text = f"lancé a {role} con {agent} en el turno {header.get('turn')}"
            if was_waiting:
                text += f"; relanzo el turno: {agent} volvió"
            self.note(slug, name, text, "alert")
            notify(f"{ref}: launched {role}", text)

    def enqueue(self, ref, header, agent):
        key = f"{attempt_of(header)}|{agent}"
        if self.state["waiting"].get(ref) != key:
            self.state["waiting"][ref] = key
            self.state["waiting_order"][ref] = time.time_ns()

    def queue_turn(self, slug, name, header, notify_only):
        ref = f"{slug}/{name}"
        with store.locked(slug):
            header, _ = store.read(slug, name)
            if not header.get("holder") and launchable(slug, ref, header, self.state["tried"], notify_only):
                agent = agents.parse_cast(header["cast"])[header["next"]][0]
                self.enqueue(ref, header, agent)

    def clean_waiting(self):
        current = {f"{slug}/{name}": header for slug, name, header, _ in store.items(store.repos())}
        for ref, key in list(self.state["waiting"].items()):
            header = current.get(ref, {})
            try:
                cast = agents.parse_cast(header.get("cast", ""))
            except ValueError:
                cast = {}
            agent = cast.get(header.get("next"), ("",))[0]
            if header.get("closed") or not header.get("approved") or not agent or key != f"{attempt_of(header)}|{agent}":
                self.state["waiting"].pop(ref, None)
                self.state["waiting_order"].pop(ref, None)

    def wait_for_agent(self, slug, name, header, why):
        ref = f"{slug}/{name}"
        agent = agents.parse_cast(header.get("cast", ""))[header["next"]][0]
        key = f"{attempt_of(header)}|{agent}"
        if self.state["waiting"].get(ref) == key and self.state["waiting_order"].get(ref, 0) < 0:
            return
        self.state["waiting"][ref] = key
        self.state["waiting_order"][ref] = -abs(self.state["waiting_order"].get(ref) or time.time_ns())
        self.save()
        self.alert(
            slug,
            name,
            f"lanzar {header['next']} con {agent}",
            str(why),
            "esperar a que el agente vuelva a estar disponible; el turno se lanza solo",
            title=f"{ref}: waiting for {agent}",
        )

    def tell_agent_turn(self, ref, header):
        """A notify-only repo: tell the human, once per turn, that an agent's turn is ready to launch."""
        if not (header.get("approved") and header.get("next") in agents.parse_cast(header.get("cast", ""))):
            return
        if sessions.holder_alive(header) or self.state["agent_turns"].get(ref) == attempt_of(header):
            return
        self.state["agent_turns"][ref] = attempt_of(header)
        if self.baseline:
            return
        agent, model = agents.parse_cast(header["cast"])[header["next"]]
        who = f"{agent}:{model}" if model else agent
        slug, _, name = ref.partition("/")
        self.note(slug, name, f"avisarte que le toca a {who}; este repo es solo de aviso (notify_only)", "alert")
        notify(f"{ref}: {header['next']} turn", f"{who} is up; launch it with: pantheon dispatch {ref}")

    def review_agents(self):
        """Clear the agents that are back: a session of theirs ended well, or a probe answered."""
        for agent, entry in agents.unavailable().items():
            self.guarded(f"agent {agent}", self.review_agent, agent, entry)

    def review_agent(self, agent, entry):
        since = agents.parse_stamp(entry.get("since"))
        for record in sessions.every():
            ended = sessions.parse_stamp(record.get("ended"))
            if record.get("agent") == agent and record.get("state") == "finished" and ended and since and ended > since:
                return self.recover(agent, f"la sesión {record['id']} terminó bien")
        if not agents.probe_due(entry, settings()["recheck_minutes"]):
            return
        answered, output = self.probe(agent, entry)
        if answered:
            return self.recover(agent, "respondió a la prueba mínima")
        warning = agents.detect_billing(agent, output)
        if warning:
            agents.update_unavailable(
                agent, checked=agents.stamp(), until=warning[1], cause=warning[0], probe_error=""
            )
            return
        broken = agents.failure_excerpt(output)
        cause = "el lanzamiento falla y no es saldo ni cuota" if broken else entry.get("cause", "")
        agents.update_unavailable(agent, checked=agents.stamp(), until="", cause=cause, probe_error=broken)
        if broken and broken != entry.get("probe_error"):
            self.probe_broken(agent, broken)

    def probe_broken(self, agent, error):
        """Tell, once per distinct error, that `agent` fails for a reason that is not balance or quota."""
        body = f"{agent} no arranca y no es saldo ni cuota: {error}. Revisá [agents.{agent}]."
        notify(f"agent {agent} is broken", body)
        for ref, key in list(self.state["waiting"].items()):
            if not key.endswith(f"|{agent}"):
                continue
            slug, _, name = ref.partition("/")
            self.alert(
                slug,
                name,
                f"lanzar con {agent}",
                f"el lanzamiento está roto y no es saldo ni cuota: {error}",
                "avisarte una sola vez por cada error y seguir esperando; revisá la definición del agente",
                title=f"{ref}: {agent} is broken",
                body=body,
            )

    def probe(self, agent, entry):
        """Launch the agent once with a one-word prompt, in an empty directory, with no tools."""
        spec = agents.definition(agent)
        template = spec["launch"]
        agents.check_template(template, f"[agents.{agent}] launch")
        harness = str(uuid.uuid4()) if any("{session}" in part for part in template) else ""
        with tempfile.TemporaryDirectory(prefix="pantheon-probe-") as scratch:
            self.probe_repo(scratch)
            values = {"sandbox": "read-only", "board": "", "writable": "", "settings": ""}
            if any("{settings}" in part for part in template):
                values["settings"] = os.path.join(scratch, "settings.json")
                store.write_text(
                    values["settings"],
                    json.dumps(
                        {
                            "attribution": permissions.NO_ATTRIBUTION,
                            "permissions": {"allow": [], "deny": ["Bash", "Edit", "Write", "Read", "WebFetch"]},
                        }
                    ),
                )
            command = agents.argv(template, "ok", harness, entry.get("model") or spec.get("model", ""), **values)
            env = dispatch.environment(spec, "")
            env.pop("PANTHEON_SESSION", None)
            try:
                process = subprocess.Popen(
                    command,
                    cwd=scratch,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as e:
                return False, str(e)
            try:
                output, _ = process.communicate(timeout=PROBE_TIMEOUT)
            except subprocess.TimeoutExpired:
                sessions.stop_group(process.pid, grace=2.0, process=process)
                process.communicate()
                return False, "timeout"
            sessions.stop_group(process.pid, grace=2.0)
            return process.returncode == 0 and not agents.detect_billing(agent, output), output

    def probe_repo(self, scratch):
        """`scratch` as a git repo: an agent that refuses to start outside one still answers the probe."""
        try:
            subprocess.run(
                ["git", "init", "-q", scratch],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=PROBE_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError) as e:
            log(f"could not init the probe directory {scratch}: {e}")

    def recover(self, agent, why):
        agents.clear_unavailable(agent)
        self.save()
        notify(f"agent {agent} is available", why)

    def tell_turn(self, ref, header, history):
        """Tell the human, once per turn, that it is theirs; not when they left it there."""
        turn = header.get("turn", "0")
        if header.get("next") != "human" or self.state["told"].get(ref) == turn:
            return
        self.state["told"][ref] = turn
        if self.baseline or BY_HUMAN.match(board.last_post(history)):
            return
        why = [part for part in (header.get("verdict"), header.get("reason")) if part]
        slug, _, name = ref.partition("/")
        self.note(slug, name, f"avisarte: el turno pasó al humano ({' · '.join(why) or 'sin motivo'})", "alert")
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
        slug, _, name = ref.partition("/")
        mandate = bool(header.get("orchestrator"))
        approver = ("la del orquestador", "the orchestrator's") if mandate else ("tu aprobación", "your")
        self.note(slug, name, f"avisarte: los pasos {shown}{more} quedaron listos y cada uno necesita su ítem y {approver[0]}", "alert")
        notify(f"{ref}: steps ready", f"Step {shown}{more} can start; each one needs its item and {approver[1]} approval.")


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
