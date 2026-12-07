"""Launching the agent whose turn it is, once the human approved the item.

`approve` records the cast and the human's approval in the item header
(`cast`, `approved`). `dispatch` then starts the agent the cast names for the
role in `next`, in the item's worktree, without an interface:

- it refuses an item that is not approved, whose turn is the human's or that
  a live session holds, and never launches over a process of the item that
  still runs;
- everything it needs (command template, placeholders, agent, permissions)
  is checked before the item is taken, and the item is freed again if
  anything fails after that;
- it continues the conversation of the session that played that role with
  that agent and model before, when the agent can resume, so each round keeps
  its context; otherwise it starts a new session. The prompt tells a retry of
  the same turn from a new round, and ends with the notes of the human and the
  orchestrator written since that role's last turn (not Elios' `usage`,
  `crash` or `alert` notes);
- the agent gets PANTHEON_SESSION, holds the item, and writes its output to
  `<home>/logs/<session>.log`; it runs in its own process group, with stdin
  closed and the permissions of its role (permissions.py). Once its process
  is gone the session closes as `finished` (it posted) or `died`.

An agent that is not headless (Antigravity) is never launched: dispatch says
how to join it from its own interface instead.
"""

import os
import subprocess
import uuid

from . import agents, board, permissions, sessions, store

MANUAL = "manual"

# The processes this process launched and has not collected yet.
children = []


class Refused(Exception):
    """The item cannot be dispatched now; the message says why."""


class Stuck(Refused):
    """A launched process could not be confirmed gone; the item stays held."""


class Unsettled(Refused):
    """The launch failed after the process started and was stopped; the dead session keeps the item for Elios."""


class Unavailable(Refused):
    """The agent of the turn is out of balance or quota; nothing is launched to it."""


class Busy(Refused):
    """Another session is still at work; the same dispatch may succeed later."""


def reap():
    """Collect the launched processes that finished and close their sessions."""
    children[:] = [process for process in children if process.poll() is None]
    sessions.settle_all()


def logs_dir():
    path = os.path.join(store.home(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


def prompt(slug, item, role, session_id, header, resumed, retry=False):
    command = permissions.command()
    note_path = os.path.join(store.home(), "notes", f"{session_id}.md")
    lines = [
        f"Eres el {role} del ítem {slug}/{item} en Pantheon, lanzado sin interfaz.",
        f"Tu sesión es {session_id}: ya está en PANTHEON_SESSION y ya tienes el ítem tomado. No hagas join.",
        f"Pantheon se usa como: {command} <comando>.",
        "",
        f"1. Lee tu contrato: {command} role {role}",
        f"2. Lee la tarea y las últimas descripciones: {command} show {slug}/{item} --brief",
        f"3. Haz tu turno según el contrato, en el worktree {header.get('worktree') or store.main_checkout(slug) or ''}.",
        f"4. Publica el resultado con {command} post {slug}/{item} --session {session_id} … (el flujo decide a quién va).",
        f"Escribe la nota completa de tu post con Write fuera del worktree, en {note_path}, y usa --file {note_path}.",
        "5. Termina después del post. No ejecutes wait ni inbox: Pantheon te relanzará cuando vuelva a ser tu turno.",
        "",
        "No te atribuyas el trabajo: ni Co-Authored-By de un agente, ni \"Generated with\", ni enlaces de sesión en commits, "
        "MRs, PRs o documentación, aunque tu harness lo pida. La regla completa viene con tu contrato.",
        "Si algo necesita una decisión del humano o una mutación externa (producción, AWS, Keycloak, GitLab, GitHub), "
        "postea con --next human y explica qué hace falta.",
    ]
    try:
        notes = board.notes_since(store.read(slug, item)[1], role)
    except (OSError, ValueError):
        notes = []
    if notes:
        lines += ["", "Notas del humano y del orquestador desde tu último turno (síguelas):", "", *notes]
    if retry:
        lines.insert(
            0,
            "Es un reintento del mismo turno: un intento anterior terminó sin postear. No es una ronda nueva. "
            "Mira `git status` y `git log` del worktree, aprovecha lo que ya quedó hecho y completa el turno.\n",
        )
    elif resumed:
        lines.insert(0, "Es una nueva ronda de un ítem en el que ya trabajaste: lee los hallazgos del último turno.\n")
    return "\n".join(lines)


def previous_session(slug, item, role, agent, model):
    """The latest session that played `role` on the item with this agent and model."""
    matches = [
        r
        for r in sessions.every()
        if r.get("repo") == slug
        and r.get("item") == item
        and r.get("role") == role
        and r.get("agent") == agent
        and r.get("model", "") == model
    ]
    return matches[-1] if matches else None


def attempted(slug, item, turn):
    """Whether a session was already launched for this turn of the item."""
    return any(
        r.get("repo") == slug and r.get("item") == item and str(r.get("launched_turn", "")) == str(turn)
        for r in sessions.every()
    )


def running_attempt(slug, item):
    """A launched session of the item whose process still runs, or None."""
    for record in sessions.every():
        if record.get("repo") != slug or record.get("item") != item or record.get("mode") != "headless":
            continue
        uncertain = record.get("state") == "active" and record.get("launching") and not record.get("pid")
        if uncertain or (record.get("pid") and sessions.running(record)):
            return record
    return None


def plan(slug, item):
    """(role, agent, model, spec, header) for the turn to dispatch, or Refused."""
    sessions.settle_all()
    header, _ = store.read(slug, item)
    if not header.get("approved"):
        raise Refused(f"{slug}/{item} is not approved: the human runs `approve {slug}/{item} --cast …` first")
    role = header.get("next", "")
    if role == "human":
        raise Refused(f"{slug}/{item} waits on the human")
    cast = agents.parse_cast(header.get("cast", ""))
    if role not in cast:
        raise Refused(f"the cast of {slug}/{item} has no {role}")
    holder = sessions.holder_alive(header)
    if holder:
        raise Busy(f"{slug}/{item} is held by session {holder}")
    live = running_attempt(slug, item)
    if live:
        raise Busy(f"session {live['id']} is still running for {live['role']} on {slug}/{item}")
    agent, model = cast[role]
    try:
        spec = agents.definition(agent)
    except ValueError as e:
        raise Refused(str(e)) from e
    if not spec.get("enabled", True):
        raise Refused(f"agent {agent} is disabled in the config")
    try:
        entry = agents.unavailable().get(agent)
    except agents.StateError as e:
        raise Refused(str(e)) from e
    if entry:
        until = f", until {entry['until']}" if entry.get("until") else ""
        raise Unavailable(f"agent {agent} is unavailable since {entry.get('since', '?')}{until}: {entry.get('cause', '')}")
    return role, agent, model, spec, header


def checked_template(spec, agent, resumes, role, slug):
    """The command template to run, validated together with the permissions of the role."""
    kind = "resume" if resumes else "launch"
    template = spec[kind]
    if not template:
        raise Refused(f"agent {agent} has no launch command in the config")
    try:
        agents.check_template(template, f"[agents.{agent}] {kind}")
        permissions.profile(role, slug)
    except ValueError as e:
        raise Refused(str(e)) from e
    return template


def environment(spec, session_id):
    env = {**os.environ, "PANTHEON_SESSION": session_id}
    if spec.get("codex_home"):
        env["CODEX_HOME"] = os.path.abspath(os.path.expanduser(str(spec["codex_home"])))
    return env


def run(slug, item, dry_run=False):
    """Launch the agent of the current turn; return a line describing what happened.

    Returns MANUAL as the first word when a human must join the agent.
    """
    role, agent, model, spec, header = plan(slug, item)
    if not spec.get("headless", True):
        return (
            f"{MANUAL}: {agent} is joined from its own interface. In it, run: "
            f"{permissions.command()} join {slug}/{item} --role {role} --agent {agent} --model {model or '<model>'}"
        )
    worktree = header.get("worktree", "")
    if not worktree and header.get("kind") == "plan":
        worktree = store.main_checkout(slug) or ""
    if not worktree or not os.path.isdir(worktree):
        raise Refused(f"the worktree of {slug}/{item} does not exist: {worktree or '(none)'}")
    previous = previous_session(slug, item, role, agent, model)
    resumes = bool(previous and previous.get("harness_session") and spec.get("resume"))
    template = checked_template(spec, agent, resumes, role, slug)
    retry = attempted(slug, item, header.get("turn", "0"))
    harness = ""
    if resumes:
        harness = previous["harness_session"]
    elif any("{session}" in part for part in template):
        harness = str(uuid.uuid4())
    if dry_run:
        text = prompt(slug, item, role, previous["id"] if resumes else "<new>", header, resumes, retry)
        values = {
            "sandbox": permissions.sandbox(role),
            "board": permissions.board_dir(role),
            "writable": permissions.writable_roots(role),
            "settings": "<settings>",
        }
        return f"would run in {worktree}: {agents.describe(agents.argv(template, text, harness, model, **values))}"

    if resumes:
        record = sessions.touch(previous, state="active", pid=0, pid_start="", ended="", cause="", launching="", stuck=False, uncertain=False)
    else:
        record = sessions.create(
            agent, role, repo=slug, item=item, model=model, mode="headless", harness_session=harness, cwd=worktree
        )
    try:
        sessions.hold(slug, item, role, record)
    except PermissionError as e:
        sessions.close(record, "left")
        raise Refused(str(e)) from e
    try:
        return start(slug, item, role, agent, model, spec, header, record, template, worktree, harness, resumes, retry)
    except (Stuck, Unsettled):
        raise
    except BaseException as e:
        permissions.remove_settings(record["id"])
        failed = {**(sessions.load(record["id"]) or record), "cause": f"no se pudo lanzar: {e}", "launching": ""}
        failed["history"] = sessions.close_history(failed, "left")
        sessions.save({**failed, "state": "left", "ended": sessions.stamp(), "heartbeat": sessions.stamp()})
        release(slug, item, record["id"])
        raise


def start(slug, item, role, agent, model, spec, header, record, template, worktree, harness, resumes, retry):
    """Start the process of an already held turn."""
    try:
        os.makedirs(os.path.join(store.home(), "notes"), exist_ok=True)
        values = permissions.launch_values(role, record["id"], slug, template)
        text = prompt(slug, item, role, record["id"], header, resumes, retry)
        command = agents.argv(template, text, harness, model, **values)
        log_path = os.path.join(logs_dir(), f"{record['id']}.log")
        attempt = len(record.get("usage", [])) + 1
        turn = header.get("turn", "0")
        number = len(sessions.turn_history(slug, item, turn)) + 1
        entry = {"number": number, "turn": turn, "launched": sessions.stamp(), "resumed": resumes, "retry": retry, "ended": "", "outcome": ""}
        offset = os.path.getsize(log_path) if os.path.exists(log_path) else 0
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\n===== {sessions.stamp()} {board.signature(role, agent, record['id'])} on {slug}/{item}\n")
            log.write(f"$ {agents.describe(command)}\n")
            log.flush()
            record = sessions.touch(
                record,
                launching=sessions.stamp(),
                launched=entry["launched"],
                turn_attempt=number,
                history=[*record.get("history", []), entry],
                log=log_path,
                log_offset=offset,
                attempt=attempt,
                launched_turn=header.get("turn", "0"),
                harness_session=harness,
            )
            process = subprocess.Popen(
                command,
                cwd=worktree,
                env=environment(spec, record["id"]),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except (OSError, ValueError, KeyError) as e:
        raise Refused(f"could not start {agent}: {e}") from e
    children.append(process)
    try:
        sessions.touch(
            record,
            pid=process.pid,
            pid_start=sessions.process_stat(process.pid)[1],
            log=log_path,
            log_offset=offset,
            attempt=attempt,
            launched_turn=header.get("turn", "0"),
            harness_session=harness,
            launching="",
        )
    except BaseException as e:
        if not sessions.stop_group(process.pid, process=process):
            remember_stuck(record, process, log_path, header, offset, attempt)
            raise Stuck(f"could not stop the process group {process.pid} of {agent} after {e}; {slug}/{item} stays held") from e
        process.wait()
        cause = f"el lanzamiento no pudo guardar su pid ({e}); el grupo {process.pid} se detuvo"
        sessions.close(
            {**(sessions.load(record["id"]) or record), "pid": process.pid, "log": log_path,
             "log_offset": offset, "attempt": attempt, "launched_turn": header.get("turn", "0"), "launching": "",
             "uncertain": True, "cause": cause},
            "died",
        )
        raise Unsettled(f"{cause}; {slug}/{item} stays with the dead session for Elios to relaunch") from e
    verb = "resumed" if resumes else "launched"
    return f"{verb} {board.signature(role, agent, record['id'])} on {slug}/{item} (pid {process.pid}, log {log_path})"


def remember_stuck(record, process, log_path, header, offset, attempt):
    """Save the identity of a process that could not be stopped, so nothing launches over it."""
    try:
        sessions.save(
            {
                **record,
                "pid": process.pid,
                "pgid": process.pid,
                "pid_start": sessions.process_stat(process.pid)[1],
                "log": log_path,
                "log_offset": offset,
                "attempt": attempt,
                "launched_turn": header.get("turn", "0"),
                "stuck": True,
                "launching": "",
                "heartbeat": sessions.stamp(),
            }
        )
    except OSError:
        pass


def release(slug, item, session_id):
    with store.locked(slug):
        header, history = store.read(slug, item)
        if header.get("holder") == session_id:
            header["holder"] = ""
            store.write(slug, item, header, history)
