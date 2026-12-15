"""The `pantheon` command line.

An item is named `ITEM` (the repo around the current directory, or the only
repo that has it when outside git) or `repo/ITEM`. `list` and `inbox` look at
the current repo, or at every repo outside git or with `--all`.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import time

from . import (
    agents,
    authorship,
    batch,
    bench,
    board,
    commits,
    contracts,
    dashboard,
    dispatch,
    elios,
    frozen,
    orchestrator,
    permissions,
    plans,
    sessions,
    store,
    usage,
    worktrees,
)

ROLES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "roles")
COMMON_RULES = os.path.join(os.path.dirname(ROLES_DIR), "rules", "autoria.md")
AGENT_ROLES = tuple(r for r in board.ROLES if r != "human")
BEAT_SECONDS = 30


class Failure(Exception):
    """An error reported to the user as `error: ...` with exit status 1."""


def identity(args, required=True):
    """(role, session record or None) of whoever runs the command.

    The session comes from `--session` or PANTHEON_SESSION and fixes the
    role. Without a session only the human acts, unless `required` is false
    (a read that only needs the role).
    """
    session_id = getattr(args, "session", None) or os.environ.get("PANTHEON_SESSION")
    role = getattr(args, "role", None)
    if session_id:
        try:
            record = sessions.require(session_id)
        except ValueError as e:
            raise Failure(e) from e
        if role and role != record["role"]:
            raise Failure(f"session {session_id} plays {record['role']}, not {role}")
        return record["role"], record
    if not role:
        raise Failure("name a --session (or --role for the human)")
    if required and role != "human":
        raise Failure(f"a {role} acts through a session: join first, then pass --session")
    return role, None


def role_contract(role):
    """The contract of `role`; an agent's also carries the common rules."""
    return contracts.role_contract(role)


def resolve(ref, explicit_repo=None):
    """(repo, item) named by `ref`."""
    try:
        if "/" in ref:
            slug, _, item = ref.partition("/")
            return store.check_name("repo", slug), store.check_name("item", item)
        store.check_name("item", ref)
        slug, common = store.current_repo(explicit_repo)
        if slug:
            store.repo_dir(slug, common)
            return slug, ref
    except ValueError as e:
        raise Failure(e) from e
    owners = [s for s in store.repos() if os.path.exists(os.path.join(store.boards_root(), s, f"{ref}.md"))]
    if len(owners) == 1:
        return owners[0], ref
    if not owners:
        raise Failure(f"no item {ref} in any repo")
    raise Failure(f"{ref} is in several repos ({', '.join(owners)}); name it repo/{ref}")


def scope(args):
    """The repos `list` and `inbox` look at."""
    if getattr(args, "all", False):
        return store.repos()
    slug, _ = store.current_repo(args.repo)
    return [slug] if slug else store.repos()


def read_existing(slug, item):
    try:
        return store.read(slug, item)
    except FileNotFoundError as e:
        raise Failure(f"no item {slug}/{item}") from e


def emit_json(payload):
    """Print the `schema: 1` envelope of a read command."""
    print(json.dumps({"schema": 1, **payload}, ensure_ascii=False))


def guard_turn(header, args):
    """Refuse a stale human write: --expect-turn N must be the item's current turn."""
    expected = getattr(args, "expect_turn", None)
    if expected is not None and header.get("turn", "0") != str(expected):
        raise Failure(
            f"{header.get('repo', '')}/{header.get('item', '')} moved to turn {header.get('turn', '0')} "
            f"since it showed turn {expected}; refresh and try again"
        )


def item_state(header):
    """The lifecycle state of an item: `finished`, `approved`, `draft` or `active`."""
    if header.get("closed"):
        return "closed"
    if plans.finished(header):
        return "finished"
    if header.get("kind") == "plan":
        return "approved" if board.plan_approved(header) else "draft"
    return "active"


def text_of(args):
    if getattr(args, "file", None):
        try:
            with open(args.file, encoding="utf-8") as source:
                return source.read()
        except (OSError, UnicodeError) as error:
            raise Failure(f"cannot read {args.file}: {error}") from error
    return getattr(args, "message", None) or ""


def plan_context(slug, header, brief=False):
    """The plan an item belongs to, as text printed with the item, or ""."""
    if header.get("kind") == "plan":
        if header.get("plan_version", "0") == "0":
            return ""
        name, step = header.get("item", ""), ""
    elif header.get("plan"):
        name, step = header["plan"], header.get("step", "")
    else:
        return ""
    try:
        plan_header, _ = store.read(slug, name)
        text = store.read_plan(slug, name)
    except (OSError, ValueError):
        return f"===== plan {slug}/{name}: missing =====\n"
    version = plan_header.get("plan_version", "0")
    state = "approved" if board.plan_approved(plan_header) else "not approved"
    title = f"===== plan {slug}/{name} v{version} ({state})"
    lines = [title + (f" · this item is step {step} =====" if step else " =====")]
    if step:
        lines.append(f"Only step {step} is in scope; the other steps belong to their own items.")
        opened = header.get("plan_version", "")
        if opened and opened != version:
            lines.append(f"This item was opened at plan v{opened}.")
    lines.append(plans.brief_context(text, int(step)) if brief and step.isdigit() else text)
    return "\n".join(lines) + "\n"


def print_item(slug, header, history, role=None):
    print(store.render(header, ""), end="")
    text = board.last_post(history)
    notes = board.notes_since(history, role or header.get("next", ""))
    for note in notes:
        if note not in text:
            print(note, end="\n\n")
    print(text)
    context = plan_context(slug, header, brief=True)
    if context:
        print()
        print(context, end="")
        if header.get("kind") != "plan" and header.get("plan"):
            print(f"Full context: {permissions.command()} show {slug}/{header['item']}")


def acting(args):
    """(role, record) of whoever runs a command the human or an orchestrator may run: no session is the human."""
    if getattr(args, "session", None) or os.environ.get("PANTHEON_SESSION"):
        return identity(args)
    return "human", None


class StepRefused(Failure):
    """A step could not be opened; the plan's orchestrator hears about it."""


def cmd_init(args):
    explicit = args.repo
    try:
        slug, common = store.current_repo(explicit)
    except ValueError as e:
        raise Failure(e) from e
    if not slug:
        raise Failure("not inside a git repo; name the repo with --repo")
    store.check_name("item", args.item)
    board.parse_flow(args.flow, args.kind)
    store.validate_header(vars(args))
    if args.max_rounds < 1:
        raise Failure("--max-rounds must be positive")
    role, record = acting(args)
    if role not in ("human", "orchestrator"):
        raise Failure("items are opened by the human or an orchestrator")
    if record and (args.kind == "plan" or args.plan is None):
        raise Failure("an orchestrator opens the steps of its plan: --plan PLAN --step N")
    if record:
        refuse_step_overrides(args)
    store.repo_dir(slug, common)
    try:
        opened = open_item(args, slug, common, role, record)
    except StepRefused as e:
        orchestrator.alert(
            slug, args.plan, record, f"abrir el paso {args.step} como {args.item}", str(e),
            "no crear nada: ni rama, ni carpeta, ni ítem", author=role,
        )
        raise
    if record:
        orchestrator.alert(
            slug, args.item, record, f"el paso {args.step} de {args.plan} sin ítem",
            "sus dependencias están terminadas", f"abrirlo como {args.item}: {opened}",
        )
    return 0


STEP_OVERRIDES = {
    "ignore_needs": "--ignore-needs",
    "branch": "--branch",
    "worktree": "--worktree",
    "base": "--base",
    "flow": "--flow",
}


def refuse_step_overrides(args):
    """An orchestrator opens a step as the plan says: no option that skips its needs, its base or its flow."""
    used = [flag for name, flag in STEP_OVERRIDES.items() if getattr(args, name, None)]
    if used:
        raise Failure(
            f"{', '.join(used)} change what the approved plan fixes; only the human opens a step with them"
        )


def step_merges(slug, plan_name, step, pairs, steps):
    """[(branch, label)] of the steps `step` needs that have an item with a branch."""
    opened = plans.step_items(plan_name, pairs)
    merges = []
    for need in steps.get(step, ()):
        if need in opened and opened[need][1].get("branch"):
            name, header = opened[need]
            merges.append((header["branch"], f"paso {need} ({name})"))
    return merges


def open_item(args, slug, common, role, record):
    with store.locked(slug):
        path = store.item_path(slug, args.item)
        if os.path.exists(path):
            raise Failure(f"{slug}/{args.item} already exists")
        if args.kind == "plan":
            header = board.new_plan(args.item, slug, args.title, args.max_rounds, flow=args.flow)
            store.write(slug, args.item, header, f"\n# {args.item}\n")
            print(f"{slug}/{args.item}")
            return ""
        if (args.plan is None) != (args.step is None):
            raise Failure("--plan and --step go together")
        if args.step is not None and args.step < 1:
            raise Failure("steps are numbered from 1")
        fields = {}
        title, description, mandate, merges = args.title, "", None, []
        if args.plan:
            try:
                plan_header, _ = store.read(slug, args.plan)
            except (OSError, ValueError) as e:
                raise Failure(f"no plan {slug}/{args.plan}") from e
            board.check_open(plan_header)
            if plan_header.get("kind") != "plan":
                raise Failure(f"{args.plan} is not a plan")
            if not board.plan_approved(plan_header):
                raise Failure(
                    f"plan {args.plan} v{plan_header.get('plan_version', '0')} is not approved by the human"
                )
            if record:
                try:
                    orchestrator.require(slug, plan_header, record)
                except PermissionError as e:
                    raise Failure(e) from e
            mandate = orchestrator.mandate_of(slug, plan_header)
            steps = plans.read_steps(plan_header.get("steps"))
            if args.step not in steps:
                raise Failure(f"plan {args.plan} has no step {args.step}")
            pairs = [(name, h) for _, name, h, _ in store.items([slug])]
            if any(h.get("plan") == args.plan and h.get("step") == str(args.step) for _, h in pairs):
                raise Failure(f"step {args.step} of {args.plan} already has an item")
            missing = plans.missing_needs(plan_header, args.step, pairs)
            if missing and not args.ignore_needs:
                raise Failure(
                    f"step {args.step} needs step {', '.join(map(str, missing))} done first "
                    "(--ignore-needs opens it anyway)"
                )
            fields.update(
                plan=args.plan,
                step=args.step,
                needs=",".join(map(str, steps.get(args.step, ()))),
                plan_version=plan_header["plan_version"],
            )
            try:
                text = store.read_plan(slug, args.plan)
                written = plans.parse_steps(text).get(args.step)
            except (OSError, ValueError):
                text, written = "", None
            difficulty = plans.read_difficulties(plan_header.get("difficulties")).get(args.step) or getattr(
                written, "difficulty", ""
            )
            if difficulty:
                fields.update(difficulty=difficulty, level=difficulty)
            title = title or (written.title if written else "")
            description = plans.step_text(text, args.step) if text else ""
            merges = step_merges(slug, args.plan, args.step, pairs, steps)
        cwd = os.getcwd()
        base_used = ""
        if args.new_worktree or (mandate and not args.worktree and not args.branch):
            base_used = args.base or (mandate or {}).get("base") or "HEAD"
            try:
                worktree, branch = new_worktree(slug, args.item, args.branch, base_used, common, merges)
            except worktrees.Refused as e:
                if mandate:
                    raise StepRefused(e) from e
                raise Failure(e) from e
        else:
            worktree = args.worktree or (store.git(cwd, "rev-parse", "--show-toplevel") if common else None)
            branch = args.branch or (store.git(cwd, "branch", "--show-current") if common else None)
        if not worktree or not branch:
            raise Failure("an item needs --branch and --worktree")
        fields.update(
            branch=branch,
            worktree=os.path.abspath(os.path.expanduser(worktree)),
            forge=store.forge_of(common) if common else "",
            mr=args.mr or "",
            commit="",
        )
        header = board.new_item(args.item, slug, title, args.max_rounds, flow=args.flow, **fields)
        history = f"\n# {args.item}\n"
        if description:
            header, history = board.apply_note(
                header,
                history,
                role,
                f"Paso {args.step} de {args.plan}: {title}\n\n{description}",
                agent=record["agent"] if record else None,
                session_id=record["id"] if record else None,
            )
        store.write(slug, args.item, header, history)
    print(f"{slug}/{args.item}")
    merged = ", ".join(label for _, label in merges) or "ninguna dependencia"
    return f"rama {branch} en {header['worktree']}, desde {base_used or 'la rama actual'}, con merge de {merged}"


def new_worktree(slug, item, branch, base, common, merges=()):
    """Create the item's worktree at the configured path, merging `merges`; return (path, branch)."""
    if not common:
        raise Failure("--new-worktree needs a git repo")
    path = worktrees.path_for(slug, item)
    branch = branch or worktrees.branch_for(item)
    worktrees.create(os.getcwd(), path, branch, base, merges)
    return path, branch


def frozen_spec(slug, item, header):
    """(reference, spec) of the snapshot an item was approved with, or ("", None) when it has none or it cannot be read."""
    try:
        return header.get("spec", ""), frozen.load(slug, item, header)
    except frozen.Invalid:
        return header.get("spec", ""), None


def human_only(command):
    if os.environ.get("PANTHEON_SESSION"):
        raise Failure(f"{command} is the human's; an agent session cannot run it")


def cmd_close(args):
    human_only("close")
    failed = False
    for ref in args.items:
        try:
            slug, item = resolve(ref, args.repo)
            with store.locked(slug):
                header, history = read_existing(slug, item)
                holder = sessions.holder_alive(header)
                attempt = dispatch.running_attempt(slug, item)
                if holder or attempt or header.get("pending_commit"):
                    raise Failure(f"{slug}/{item} has a live holder, running attempt or pending_commit; stop the running agent, use `leave SESSION` for its holder, and let Elios settle pending commits")
                header.pop("closed", None)
                header, history = board.apply_note(header, history, "human", f"Closed: {args.reason}" + (f"\n\n{args.message}" if args.message else ""))
                header["closed"] = args.reason
                store.write(slug, item, header, history)
            print(f"closed {slug}/{item}: {args.reason}")
        except (Failure, ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


def cmd_reopen(args):
    human_only("reopen")
    role, record = identity(args)
    if role != "human" or record:
        raise Failure("reopen is the human's")
    if not args.message.strip():
        raise Failure("reopen needs a reason")
    slug, item = resolve(args.item, args.repo)
    with store.locked(slug):
        header, history = read_existing(slug, item)
        guard_turn(header, args)
        if not header.get("closed"):
            raise Failure(f"{slug}/{item} is not closed")
        header.pop("closed")
        header["next"] = args.next or board.flow_of(header)[0]
        header["round"] = str(int(header.get("round", "1")) + 1)
        header["turn"] = str(int(header.get("turn", "0")) + 1)
        header.update(approved="", approval="", verdict="", findings="", reason="", holder="")
        header.pop("resume_role", None)
        header, history = board.apply_note(header, history, "human", f"Reopened: {args.message}")
        store.write(slug, item, header, history)
    print(f"reopened {slug}/{item}: next {header['next']}")
    if header.get("worktree") and not os.path.isdir(header["worktree"]):
        print(f"worktree {header['worktree']} is missing; recreate it from branch {header.get('branch', '')} with git worktree add")
    return 0


def cmd_approve(args):
    slug, item = resolve(args.item, args.repo)
    role, record = acting(args)
    if args.orchestrator or args.cast_rule:
        if record:
            raise Failure("approving a plan and its cast rule is the human's")
        return approve_mandate(args, slug, item)
    if role not in ("human", "orchestrator"):
        raise Failure("approve is the human's, or an orchestrator's inside its mandate")
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
        if not board.has_description(header, history):
            raise Failure(
                f"{slug}/{item} has no description: the human or the orchestrator writes the task "
                f"first with `note {slug}/{item} --file TAREA.md`"
            )
        try:
            given = agents.parse_cast(args.cast or [])
            mandate = orchestrator.mandate_of(slug, header)
            if record:
                mandate = orchestrator.require(slug, header, record)
            if mandate and (record or not given):
                cast = orchestrator.item_cast(mandate, header, history)
                if given and not orchestrator.same_cast(given, cast):
                    raise orchestrator.Refused(
                        f"the cast rule gives {agents.format_cast(cast)}; {agents.format_cast(given)} is outside it"
                    )
            else:
                cast = agents.complete_cast(board.flow_of(header), given)
            previous = frozen_spec(slug, item, header)
            ref, spec = frozen.freeze(slug, item, cast)
        except (PermissionError, ValueError, OSError) as e:
            raise Failure(e) from e
        header["cast"] = agents.format_cast(cast)
        header["spec"] = ref
        header["approved"] = board.now_stamp()
        header["approval"] = secrets.token_hex(4)
        header, history = board.apply_note(
            header,
            history,
            role,
            f"Approved for dispatch. Cast: {header['cast']}. {frozen.note(ref, previous[0], previous[1], spec)}",
            agent=record["agent"] if record else None,
            session_id=record["id"] if record else None,
        )
        store.write(slug, item, header, history)
    if record:
        step = f"el paso {header.get('step')} de {header.get('plan')}" if header.get("plan") else item
        orchestrator.alert(
            slug, item, record, f"{step} sin aprobar", "sus dependencias están terminadas y tiene su descripción",
            f"aprobarlo con el reparto de la regla ({header['cast']})",
        )
    print(f"approved {slug}/{item}: {header['cast']}")
    if args.dispatch:
        return dispatch_one(slug, item, False, expect_turn=getattr(args, "expect_turn", None))
    return 0


def approve_mandate(args, slug, item):
    """The human approves a plan with its orchestrator, its cast rule and the base its steps start from."""
    if not (args.orchestrator and args.cast_rule):
        raise Failure("a mandate needs both --orchestrator agent:model and --cast-rule RULE")
    if args.cast or args.dispatch:
        raise Failure("--cast and --dispatch approve an item; a mandate approves a plan")
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
        if header.get("kind") != "plan":
            raise Failure(f"{item} is not a plan: --orchestrator and --cast-rule approve a plan")
        if header.get("plan_version", "0") == "0":
            raise Failure("the plan has no text yet; write it with `plan`")
        try:
            steps = plans.parse_steps(store.read_plan(slug, item))
            agent, model = orchestrator.parse_member(args.orchestrator, "--orchestrator")
            agents.definition(agent)
            rule = orchestrator.validate_rule(orchestrator.parse_rule(args.cast_rule))
            orchestrator.check_steps(rule, steps)
        except (OSError, ValueError) as e:
            raise Failure(e) from e
        checkout = store.main_checkout(slug) or os.getcwd()
        base = store.git(checkout, "rev-parse", "--verify", f"{args.base or 'HEAD'}^{{commit}}")
        if not base:
            raise Failure(f"no commit {args.base or 'HEAD'} in {checkout}")
        header.update(
            orchestrator=f"{agent}:{model}",
            cast_rule=orchestrator.format_rule(rule),
            base=base,
            steps=plans.format_steps(steps),
            difficulties=plans.format_difficulties(steps),
            approved_version=header["plan_version"],
            next="human",
            verdict="APPROVED",
            reason="",
        )
        header, history = board.apply_note(
            header,
            history,
            "human",
            f"Plan approved with mandate. v{header['plan_version']} · orchestrator {header['orchestrator']} · "
            f"cast rule: {header['cast_rule']} · base {base}",
        )
        store.write(slug, item, header, history)
    print(f"approved plan {slug}/{item} v{header['plan_version']}: orchestrator {header['orchestrator']}")
    return 0


def cmd_revoke(args):
    human_only("revoke")
    slug, item = resolve(args.item, args.repo)
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
        header["approved"] = ""
        header["approval"] = ""
        header, history = board.apply_note(header, history, "human", "Dispatch approval revoked.")
        store.write(slug, item, header, history)
    print(f"revoked {slug}/{item}")
    return 0


def dispatch_one(slug, item, dry_run, expect_turn=None):
    try:
        message = dispatch.run(slug, item, dry_run=dry_run, expect_turn=expect_turn)
    except dispatch.Refused as e:
        raise Failure(e) from e
    print(message)
    return 3 if message.startswith(dispatch.MANUAL) else 0


def cmd_dispatch(args):
    slug, item = resolve(args.item, args.repo)
    with store.locked(slug):
        header, _ = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
    return dispatch_one(slug, item, args.dry_run, expect_turn=getattr(args, "expect_turn", None))


def cmd_elios(args):
    if args.action == "status":
        if args.install or args.once or args.interval is not None or args.dry_run:
            raise Failure("elios status cannot install or run the watcher")
        snapshot = elios.status()
        if args.json:
            emit_json(snapshot)
        else:
            unit = snapshot["systemd"]
            print(f"Elios: {'alive' if snapshot['alive'] else 'stopped'} (PID {snapshot['pid'] or '-'})")
            print(f"systemd: {unit['active_state'] or 'unknown'}, {unit['unit_file_state'] or 'unknown'}")
            if unit["error"]:
                print(f"systemd: {unit['error']}")
            print(f"Last tick: {snapshot['last_tick'] or 'never'}")
            print(f"PATH: {snapshot['path']}")
            for name, agent in snapshot["agents"].items():
                print(f"{name}: {agent['executable'] or 'not found'}")
        return 0
    if args.json:
        raise Failure("--json requires elios status")
    human_only("elios")
    if args.install:
        try:
            print("\n".join(elios.install()))
        except (ValueError, OSError) as e:
            raise Failure(e) from e
        return 0
    try:
        if args.dry_run:
            lines = elios.preview()
            print("\n".join(lines) if lines else "nothing to launch")
            return 0
        elios.serve(once=args.once, interval=args.interval)
    except elios.AlreadyRunning as e:
        print(f"error: {e}", file=sys.stderr)
        return elios.ALREADY_RUNNING
    except (elios.StateError, agents.StateError) as e:
        print(f"error: {e}", file=sys.stderr)
        return elios.STATE_UNREADABLE
    return 0


def cmd_alerts(args):
    """The `alert` notes of every item in scope, oldest first."""
    rows = []
    for slug, name, _, history in store.items(scope(args)):
        if args.item and args.item not in (name, f"{slug}/{name}"):
            continue
        rows += [(stamp, f"{slug}/{name}", author, text) for stamp, author, text in board.keyed_notes(history, "alert")]
    if getattr(args, "failures", False):
        rows = [row for row in rows if row[3].startswith("falló ")]
    if getattr(args, "json", False):
        emit_json({
            "alerts": [
                {"stamp": stamp, "item": ref, "author": author, "text": text}
                for stamp, ref, author, text in sorted(rows)
            ]
        })
        return 0
    for stamp, ref, author, text in sorted(rows):
        print(f"{stamp}  {ref}  {author}: {text}")
    if not rows:
        print("no alerts")
    return 0


def cmd_plan(args):
    slug, item = resolve(args.item, args.repo)
    text = text_of(args)
    if not text.strip():
        raise Failure("the plan is empty")
    role, record = identity(args)
    if role not in board.PLAN_WRITERS:
        raise Failure(f"plans are written by {', '.join(board.PLAN_WRITERS)}")
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        try:
            header = board.apply_plan(
                header,
                role,
                session_id=record["id"] if record else None,
                live_holder=sessions.holder_alive(header),
            )
            steps = plans.parse_steps(text)
            header["steps"] = plans.format_steps(steps)
            header["difficulties"] = plans.format_difficulties(steps)
        except (PermissionError, ValueError) as e:
            raise Failure(e) from e
        header["approved_version"] = ""
        store.write(slug, item, header, history)
        store.write_text(store.plan_path(slug, item), text.strip() + "\n")
    print(f"plan {slug}/{item} v{header['plan_version']}")
    return 0


def current_commit(header, supplied=None):
    """Validate against the declared branch, not whichever branch is checked out."""
    worktree, branch = header.get("worktree"), header.get("branch", "")
    tip = store.git(worktree, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}") if worktree and branch else None
    commit = store.git(worktree, "rev-parse", "--verify", f"{supplied}^{{commit}}") if worktree and supplied else None
    if not commit or commit != tip:
        raise ValueError("the commit must exist and be the tip of the item's branch")
    return commit


def model_aliases():
    return store.load_config().get("models", {}).get("aliases", {})


def helper_models(values, aliases):
    helpers = []
    for value in values or []:
        agent, sep, model = value.partition(":")
        if not sep or not agent or not model:
            raise ValueError("--helper requires agent:model")
        store.check_name("helper agent", agent)
        helpers.append(f"{agent}:{board.exact_model(model, aliases)}")
    return helpers


def refuse_attribution(slug, item, commit):
    header, _ = read_existing(slug, item)
    found = authorship.check_commit(header.get("worktree"), commit, header.get("branch", ""))
    if found:
        lines = "\n".join(f"  {sha}: {line}" for sha, line in found)
        raise Failure(
            f"these commits credit an agent:\n{lines}\n"
            "fix them if they are not pushed; otherwise post with --next human and no --commit"
        )


def cmd_authorship(args):
    if args.commit:
        cwd = os.getcwd()
        if not authorship.commits_to_check(cwd, args.commit):
            raise Failure(f"no commit {args.commit} here")
        found = [f"{sha}: {line}" for sha, line in authorship.check_commit(cwd, args.commit)]
    else:
        found = authorship.find(text_of(args))
    if found:
        raise Failure("agent attribution found:\n" + "\n".join(f"  {line}" for line in found))
    print("no agent attribution")
    return 0


def checkpoint_usage(record, slug, item):
    """Close the usage of an interactive session up to now; a launched session is captured when it ends."""
    if record.get("mode") != "interactive":
        return record
    try:
        return usage.checkpoint(sessions.load(record["id"]) or record, slug, item)
    except (OSError, ValueError, KeyError):
        return record


def cmd_post(args):
    slug, item = resolve(args.item, args.repo)
    text = text_of(args)
    if not text.strip():
        raise Failure("a post needs -m TEXT or --file PATH")
    role, record = identity(args)
    board.check_description(role, text, board.findings_of(args.findings or ""))
    if args.commit and role != "human":
        refuse_attribution(slug, item, args.commit)
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
        before = dict(header)
        try:
            stage = list(args.stage or [])
            if stage or args.commit_message:
                if not (stage and args.commit_message):
                    raise ValueError("--stage and --commit-message go together")
                if args.commit:
                    raise ValueError("post with --commit or with --stage, not both")
                if role not in board.BUILDERS:
                    raise ValueError("only a coder or designer asks Pantheon to make its commit")
                stage, commit_message = commits.check(header.get("worktree"), stage, args.commit_message)
            else:
                commit_message = ""
            mandate = orchestrator.mandate_of(slug, header)
            if role == "orchestrator":
                orchestrator.require(slug, header, record)
            aliases = model_aliases()
            commit = args.commit
            if header.get("kind", "change") != "plan":
                if role in board.BUILDERS and commit:
                    commit = current_commit(header, commit)
                elif role in board.BUILDERS and not stage and args.next != "human":
                    raise ValueError(
                        "a coder posts a commit: --commit <sha>, or --stage <path> and --commit-message"
                    )
                elif role in board.CHECKERS and args.verdict:
                    evaluated = current_commit(header, commit or header.get("commit"))
                    if evaluated != header.get("commit"):
                        raise ValueError("the evaluated commit is not the current coder commit")
                    commit = None
            model = record.get("model") if record else None
            if model:
                model = board.exact_model(model, aliases)
            header, history = board.apply_post(
                header,
                history,
                role,
                args.next,
                text,
                commit=commit,
                verdict=args.verdict,
                findings=(args.findings or "").split(","),
                agent=record["agent"] if record else None,
                session_id=record["id"] if record else None,
                model=model,
                helpers=helper_models(args.helper, aliases),
                aliases=aliases,
                live_holder=sessions.holder_alive(header),
                operator="orchestrator" if mandate else "human",
                stage=stage,
                commit_message=commit_message,
            )
        except (PermissionError, ValueError) as e:
            raise Failure(e) from e
        if args.mr:
            header["mr"] = args.mr
        store.write(slug, item, header, history)
    if role == "orchestrator":
        orchestrator.alert(
            slug, item, record, f"el turno de {orchestrator.resume_role(before)}",
            before.get("reason") or "me lo pasaron", f"devolver el turno a {header['next']}",
        )
    if record:
        sessions.touch(checkpoint_usage(record, slug, item), repo=slug, item=item)
    print(f"turn {header['turn']}: next {header['next']}" + (f" ({header['reason']})" if header["reason"] else ""))
    return 0


def available(header, role, after_turn, record, history=""):
    """Whether the turn is `role`'s past `after_turn` and no other live session holds it."""
    if header.get("pending_commit") or not board.ready(header, role, after_turn):
        return False
    if record and role == "orchestrator":
        try:
            orchestrator.require(header.get("repo", ""), header, record)
        except PermissionError:
            return False
    if record and role in board.CHECKERS:
        try:
            board.check_model(header, history, role, record.get("model"), model_aliases())
        except (PermissionError, ValueError):
            return False
    holder = sessions.holder_alive(header)
    return not holder or (record is not None and holder == record["id"])


class Beat:
    """Refreshes a waiting session's heartbeat every BEAT_SECONDS."""

    def __init__(self, record):
        self.record, self.last = record, time.monotonic()

    def __call__(self):
        if self.record and time.monotonic() - self.last >= BEAT_SECONDS:
            current = sessions.load(self.record["id"]) or self.record
            if current.get("state") == "active":
                self.record = sessions.touch(current)
            self.last = time.monotonic()


def cmd_note(args):
    slug, item = resolve(args.item, args.repo)
    text = text_of(args)
    role, record = identity(args)
    if args.key and role != "human":
        raise Failure(f"a {args.key} note is the human's")
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        guard_turn(header, args)
        try:
            if role == "orchestrator":
                orchestrator.require(slug, header, record)
            header, history = board.apply_note(
                header,
                history,
                role,
                text,
                agent=record["agent"] if record else None,
                session_id=record["id"] if record else None,
                key=args.key,
            )
        except (PermissionError, ValueError) as e:
            raise Failure(e) from e
        store.write(slug, item, header, history)
    if role == "orchestrator":
        first = short(text.strip().splitlines()[0], 80)
        orchestrator.alert(
            slug, item, record, f"el próximo turno de {item}", "le faltaba una instrucción del orquestador",
            f"dejar la nota «{first}», que entra en el prompt de cada rol que se lance después",
        )
    print(f"note on {slug}/{item}")
    return 0


def cmd_wait(args):
    slug, item = resolve(args.item, args.repo)
    role, record = identity(args, required=False)
    beat = Beat(record)
    deadline = time.monotonic() + args.timeout if args.timeout else None
    while True:
        try:
            header, history = store.read(slug, item)
        except (OSError, ValueError):
            header, history = {}, ""
        if header.get("closed"):
            raise Failure(f"{slug}/{item} is closed: {header['closed']}")
        if header and available(header, role, args.after_turn, record, history):
            print_item(slug, header, history, role)
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            print(f"timeout waiting for {role} on {slug}/{item}", file=sys.stderr)
            return 2
        beat()
        time.sleep(args.interval)


def holders(slugs, roles):
    """The turn of every item whose turn one of `roles` holds, by repo/item."""
    return {
        f"{slug}/{name}": header.get("turn", "")
        for slug, name, header, _ in store.items(slugs)
        if any(board.ready(header, role, 0) for role in roles)
    }


def steps_to_open(slug, header, record, found):
    """The ready steps of a plan whose mandate names `record` (any mandate plan without a session)."""
    if header.get("closed") or header.get("kind") != "plan" or not orchestrator.mandate_of(slug, header):
        return []
    if record and not orchestrator.named(header, record):
        return []
    pairs = [(name, h) for s, name, h, _ in found if s == slug]
    return [step for step, _, _, state, _ in plans.step_states(header, pairs) if state == "ready"]


def cmd_inbox(args):
    role, record = (None, None) if args.agent else identity(args, required=False)
    beat = Beat(record)
    deadline = time.monotonic() + args.timeout if args.timeout else None
    handed = (args.handed_to or []) if not args.agent else []
    already = holders(scope(args), handed)
    while True:
        slugs = scope(args)
        current = holders(slugs, handed) if handed else {}
        found = store.items(slugs)
        pending = [
            (slug, name, header, history)
            for slug, name, header, history in found
            if (args.agent and agents.parse_cast(header.get("cast", "")).get(header.get("next"), (None,))[0] == args.agent
                and available(header, header.get("next"), -1, None, history))
            or (not args.agent and available(header, role, -1, record, history))
            or (f"{slug}/{name}" in current and already.get(f"{slug}/{name}") != current[f"{slug}/{name}"])
            or (role == "orchestrator" and steps_to_open(slug, header, record, found))
        ]
        if pending:
            for slug, name, header, history in pending:
                print(f"===== {slug}/{name} =====")
                ready_steps = steps_to_open(slug, header, record, found) if role == "orchestrator" else []
                if ready_steps:
                    print(f"steps ready to open: {', '.join(map(str, ready_steps))}")
                print_item(slug, header, history, role if not args.agent else header.get("next"))
                if args.agent:
                    wanted = header["next"]
                    agent, model = agents.parse_cast(header["cast"])[wanted]
                    print(f"{permissions.command()} join {slug}/{name} --role {wanted} --agent {agent} --model {model or '<model>'}")
                print()
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            print(f"timeout waiting for any item for {args.agent or role}", file=sys.stderr)
            return 2
        beat()
        time.sleep(args.interval)


def take(slug, item, role, record):
    """Make `record` the holder of the item, or explain why it cannot be."""
    read_existing(slug, item)
    try:
        sessions.hold(slug, item, role, record)
    except (PermissionError, ValueError) as e:
        raise Failure(e) from e


def live_session(agent, role, slug, item, model):
    """The live session of the same agent, role and item, which a new join continues."""
    sessions.settle_all()
    for record in reversed(sessions.every()):
        if (
            record.get("agent") == agent
            and record.get("role") == role
            and record.get("repo") == slug
            and record.get("item") == item
            and record.get("model", "") == (model or "")
            and sessions.alive(record)
        ):
            return record
    return None


def cmd_join(args):
    if args.item:
        slug, item = resolve(args.item, args.repo)
        board.check_open(read_existing(slug, item)[0])
    else:
        slug, _ = store.current_repo(args.repo)
        item = None
    record = live_session(args.agent, args.role, slug, item, args.model) if item else None
    if record:
        record = sessions.touch(record, **({"harness_session": args.harness_session} if args.harness_session and not record.get("harness_session") else {}))
    else:
        try:
            record = sessions.create(
                args.agent,
                args.role,
                repo=slug,
                item=item,
                model=args.model,
                mode=args.mode,
                harness_session=args.harness_session,
                pid=args.pid,
            )
        except ValueError as e:
            raise Failure(e) from e
    state = "no item yet: wait with inbox"
    if item:
        try:
            take(slug, item, args.role, record)
            state = f"holding {slug}/{item}"
        except Failure as e:
            board.check_open(read_existing(slug, item)[0])
            state = f"waiting on {slug}/{item}: {e}"
    print(f"session {record['id']} · {board.signature(args.role, args.agent)} · {state}")
    print(f"pass --session {record['id']} to every command")
    contract = role_contract(args.role)
    if contract:
        print()
        print(contract)
    return 0


def cmd_claim(args):
    slug, item = resolve(args.item, args.repo)
    role, record = identity(args)
    if not record:
        raise Failure("the human does not claim items")
    take(slug, item, role, record)
    sessions.touch(checkpoint_usage(record, slug, item), repo=slug, item=item)
    print(f"{record['id']} holds {slug}/{item}")
    return 0


def release_all(session_id, only=None):
    """Clear `session_id` as holder of every item, or of the (repo, item) in `only`."""
    released = []
    for slug in [only[0]] if only else store.repos():
        with store.locked(slug):
            for _, name, header, history in store.items([slug]):
                if header.get("holder") == session_id and (not only or name == only[1]):
                    header["holder"] = ""
                    store.write(slug, name, header, history)
                    released.append(f"{slug}/{name}")
    return released


def cmd_release(args):
    slug, item = resolve(args.item, args.repo)
    _, record = identity(args)
    if not record:
        raise Failure("name the --session that holds the item")
    released = release_all(record["id"], (slug, item))
    print(f"released {', '.join(released)}" if released else f"{record['id']} does not hold {slug}/{item}")
    return 0


def cmd_heartbeat(args):
    try:
        record = sessions.require(args.session)
    except ValueError as e:
        raise Failure(e) from e
    print(f"{record['id']} {sessions.status(record)}")
    return 0


def cmd_leave(args):
    record = sessions.load(args.session)
    if record is None:
        raise Failure(f"no session {args.session}")
    if record.get("mode") == "headless" and record.get("pid") and sessions.running(record):
        if not sessions.stop_group(record["pid"]):
            raise Failure(f"could not stop the processes of {record['id']}; it keeps its items")
    if record.get("state") == "active":
        record = checkpoint_usage(record, record.get("repo", ""), record.get("item", ""))
    sessions.save({**record, "state": "left", "heartbeat": sessions.stamp()})
    permissions.remove_settings(record["id"])
    released = release_all(record["id"])
    print(f"{record['id']} left" + (f"; released {', '.join(released)}" if released else ""))
    return 0


def cmd_sessions(args):
    rows = []
    if not getattr(args, "json", False):
        sessions.settle_all()
    for record in sessions.every():
        state = sessions.status(record)
        if state in ("left", "finished") and not args.all:
            continue
        where = f"{record['repo']}/{record['item']}" if record.get("item") else record.get("repo", "")
        rows.append(
            (
                record["id"],
                record["agent"],
                record.get("model", ""),
                record["role"],
                where,
                record.get("mode", ""),
                state,
                record.get("heartbeat", ""),
            )
        )
    if getattr(args, "json", False):
        emit_json({
            "sessions": [
                {
                    "session": row[0],
                    "agent": row[1],
                    "model": row[2],
                    "role": row[3],
                    "item": row[4],
                    "mode": row[5],
                    "state": row[6],
                    "heartbeat": row[7],
                }
                for row in rows
            ]
        })
        return 0
    print("\n".join(dashboard.table(("SESSION", "AGENT", "MODEL", "ROLE", "ITEM", "MODE", "STATE", "HEARTBEAT"), rows)))
    return 0


def cmd_role(args):
    contract = role_contract(args.name)
    if not contract:
        raise Failure(f"no contract for {args.name}")
    print(contract)
    return 0


def holder_cell(header):
    holder = header.get("holder", "")
    if not holder:
        return ""
    return holder if sessions.holder_alive(header) else f"{holder} (stale)"


def plan_cell(header):
    if header.get("kind") == "plan":
        state = "approved" if board.plan_approved(header) else "draft"
        return f"v{header.get('plan_version', '0')} {state}"
    if header.get("plan"):
        return f"{header['plan']}#{header.get('step', '')}"
    return ""


def mr_cell(header):
    number = header.get("mr", "")
    if not number:
        return ""
    return f"{'#' if header.get('forge') == 'github' else '!'}{number}"


def short(text, width):
    return text if len(text) <= width else text[: width - 1] + "…"


def delivered_cell(header, history):
    if header.get("mr"):
        return mr_cell(header)
    return "delivery" if board.keyed_notes(history, "delivery") else ""


def cmd_list(args):
    shown = [
        (slug, name, h, history)
        for slug, name, h, history in store.items(scope(args), warn=True)
        if (not args.role or h.get("next") == args.role)
        and (not args.closed or h.get("closed"))
        and (args.all or args.closed or not h.get("closed"))
    ]
    hidden = [] if args.all or args.closed else [(slug, name) for slug, name, h, _ in shown if plans.finished(h)]
    records = [
        {
            "item": f"{slug}/{name}",
            "repo": slug,
            "name": name,
            "title": h.get("title", ""),
            "turn": h.get("turn", ""),
            "next": h.get("closed") or h.get("next", ""),
            "closed": h.get("closed", ""),
            "holder": holder_cell(h),
            "verdict": h.get("verdict", ""),
            "mr": delivered_cell(h, history),
            "plan": plan_cell(h),
            "updated": h.get("updated", ""),
            "state": item_state(h),
        }
        for slug, name, h, history in shown
        if (slug, name) not in hidden
    ]
    if getattr(args, "json", False):
        emit_json({"items": records, "hidden": len(hidden)})
        return 0
    rows = [
        (
            record["item"],
            short(record["title"], 32),
            record["turn"],
            record["next"],
            record["holder"],
            record["verdict"],
            record["mr"],
            record["plan"],
            record["updated"],
        )
        for record in records
    ]
    print("\n".join(dashboard.table(("ITEM", "TITLE", "TURN", "NEXT", "HOLDER", "VERDICT", "MR", "PLAN", "UPDATED"), rows)))
    if hidden:
        print(f"{len(hidden)} finished item(s) hidden; list --all shows them")
    return 0


def cmd_status(args):
    slug, name = resolve(args.plan, args.repo)
    header, _ = read_existing(slug, name)
    if header.get("kind") != "plan":
        raise Failure(f"{args.plan} is not a plan")
    items = [(n, h, hi) for _, n, h, hi in store.items([slug])]
    print("\n".join(dashboard.report(slug, name, header, items)))
    return 0


def cmd_usage(args):
    """Tokens and estimated cost per item, plan, role, agent:model and UTC day."""
    slugs = scope(args)
    plan = None
    if getattr(args, "plan", None):
        slug, name = resolve(args.plan, args.repo)
        slugs, plan = [slug], name
    model = usage.report(slugs, plan=plan)
    if getattr(args, "json", False):
        emit_json(model)
        return 0
    print("\n".join(usage.render(model)))
    return 0


def mandate_action(args, action):
    """Run one action of the mandate on an item: the orchestrator's session, the lock, and its alert."""
    slug, item = resolve(args.item, args.repo)
    role, record = identity(args)
    if role != "orchestrator":
        raise Failure(f"{args.command} is an action of the orchestrator's mandate")
    with store.locked(slug):
        header, history = read_existing(slug, item)
        board.check_open(header)
        try:
            plan_header = orchestrator.require(slug, header, record)
            header, alert, refused = action(plan_header, header, history)
        except (PermissionError, ValueError) as e:
            raise Failure(e) from e
        store.write(slug, item, header, history)
    orchestrator.alert(slug, item, record, *alert)
    if refused:
        raise Failure(refused)
    print(f"{slug}/{item}: next {header['next']}" + (f" ({header['reason']})" if header.get("reason") else ""))
    return 0


def cmd_relaunch(args):
    def relaunch(plan_header, header, history):
        if not header.get("approved"):
            raise ValueError(f"{header['item']} is not approved; approve it first")
        if header.get("next") == "human":
            raise ValueError(f"{header['item']} waits on the human")
        if sessions.holder_alive(header):
            raise ValueError(f"{header['item']} is held by session {header['holder']}")
        reason = header.get("reason") or "el agente no estaba trabajando"
        role = orchestrator.resume_role(header) if header.get("next") == "orchestrator" else header["next"]
        agent = agents.parse_cast(header.get("cast", "")).get(role, ("?", ""))
        orchestrator.reopen(header, role)
        return header, (f"el turno de {role}", reason, f"relanzar a {role} con {':'.join(agent)}"), None

    return mandate_action(args, relaunch)


def cmd_extra_round(args):
    def extra_round(plan_header, header, history):
        if header.get("extra_round"):
            orchestrator.to_human(header, "el orquestador ya dio su ronda extra")
            return (
                header,
                ("una segunda ronda extra", "solo hay una por paso", "rechazarla y pasar el turno al humano"),
                "only one extra round per step: the item goes to the human",
            )
        reason = header.get("reason") or "el paso necesita otra ronda"
        header["max_rounds"] = str(int(header.get("max_rounds", "3")) + 1)
        header["extra_round"] = "1"
        if header.get("next") == "orchestrator":
            orchestrator.reopen(header, orchestrator.resume_role(header))
        return header, (f"la ronda {header.get('round', '1')}", reason, f"dar una ronda extra (máximo {header['max_rounds']})"), None

    return mandate_action(args, extra_round)


def cmd_escalate(args):
    def escalate(plan_header, header, history):
        if header.get("next") != "orchestrator":
            raise ValueError("the coder moves up a level when the turn failed and came to the orchestrator")
        rule = orchestrator.parse_rule(plan_header["cast_rule"])
        level = orchestrator.item_level(header)
        above = orchestrator.level_above(rule, level)
        reason = header.get("reason") or "el turno falló"
        if not above:
            orchestrator.to_human(header, f"el coder ya está en el escalón más alto de la regla ({level})")
            return (
                header,
                (f"el coder de {level}", reason, "no hay escalón más alto: pasar el turno al humano"),
                f"{level} is the top level of the cast rule: the item goes to the human",
            )
        header["level"] = above
        cast = orchestrator.item_cast(plan_header, header, history)
        header["cast"] = agents.format_cast(cast)
        header["spec"], traced = frozen.refreeze(header["repo"], header["item"], header, cast)
        orchestrator.reopen(header, board.flow_of(header)[0])
        return header, (f"el coder de {level}", reason, f"subir al coder a {above}: {header['cast']}. {traced}"), None

    return mandate_action(args, escalate)


def cmd_batch(args):
    slug, name = resolve(args.plan, args.repo)
    role, record = acting(args)
    header, _ = read_existing(slug, name)
    if header.get("kind") != "plan":
        raise Failure(f"{args.plan} is not a plan")
    if record:
        try:
            orchestrator.require(slug, header, record)
        except PermissionError as e:
            raise Failure(e) from e
    elif role != "human":
        raise Failure("a batch is run by the orchestrator or the human")
    pairs = [(n, h) for _, n, h, _ in store.items([slug])]
    opened = plans.step_items(name, pairs)
    if args.item:
        chosen = [(n, h) for n, h in pairs if n in args.item and h.get("plan") == name]
        missing = sorted(set(args.item) - {n for n, _ in chosen})
        if missing:
            raise Failure(f"{', '.join(missing)}: not a step of {name}")
    else:
        chosen = [opened[step] for step in sorted(opened) if plans.finished(opened[step][1])]
    branches = [(n, h["branch"]) for n, h in chosen if h.get("branch")]
    if not branches:
        raise Failure("no branches to test: no finished step yet, or name them with --item")
    source = store.main_checkout(slug) or os.getcwd()
    passed, text = batch.run(source, header.get("base", ""), branches, args.checks or [])
    with store.locked(slug):
        current, history = read_existing(slug, name)
        current, history = board.apply_note(
            current, history, role, text,
            agent=record["agent"] if record else None, session_id=record["id"] if record else None, key="batch",
        )
        store.write(slug, name, current, history)
    if record:
        tested = ", ".join(item for item, _ in branches)
        orchestrator.alert(
            slug, name, record, f"la tanda {tested} sin probar junta", "hay que ver que sus ramas conviven",
            f"probarlas en un clon temporal: {'pasó' if passed else 'falló'}, detalle en la nota batch",
        )
    print(text)
    return 0 if passed else 1


def cmd_show(args):
    slug, item = resolve(args.item, args.repo)
    header, history = read_existing(slug, item)
    if getattr(args, "json", False):
        payload = {
            "item": f"{slug}/{item}",
            "header": header,
            "history": board.brief_history(history) if args.brief else history,
        }
        context = plan_context(slug, header, brief=args.brief)
        if context:
            payload["plan_context"] = context
        if args.brief and header.get("commit"):
            result = subprocess.run(
                ("git", "show", "--stat", "--oneline", header["commit"], "--"),
                cwd=header.get("worktree") or store.main_checkout(slug), capture_output=True, text=True,
            )
            payload["stat"] = result.stdout if result.returncode == 0 else result.stderr
        emit_json(payload)
        return 0
    print(store.render(header, board.brief_history(history) if args.brief else history), end="")
    if args.brief and header.get("commit"):
        result = subprocess.run(
            ("git", "show", "--stat", "--oneline", header["commit"], "--"),
            cwd=header.get("worktree") or store.main_checkout(slug), capture_output=True, text=True,
        )
        print(result.stdout if result.returncode == 0 else result.stderr, end="")
    context = plan_context(slug, header, brief=args.brief)
    if context:
        print()
        print(context, end="")
    return 0


def cmd_ready(args):
    if args.plan:
        slug, name = resolve(args.plan, args.repo)
        targets = [(slug, name, read_existing(slug, name)[0])]
        if targets[0][2].get("kind") != "plan":
            raise Failure(f"{args.plan} is not a plan")
    else:
        targets = [(s, n, h) for s, n, h, _ in store.items(scope(args)) if h.get("kind") == "plan"]
    plans_data = []
    for slug, name, header in targets:
        if header.get("closed"):
            continue
        state = "approved" if board.plan_approved(header) else "not approved"
        try:
            titles = {n: t for n, (t, _) in plans.parse_steps(store.read_plan(slug, name)).items()}
        except (OSError, ValueError):
            titles = {}
        pairs = [(n, h) for _, n, h, _ in store.items([slug])]
        plans_data.append(
            (slug, name, header, state, titles, plans.step_states(header, pairs))
        )
    if getattr(args, "json", False):
        emit_json({
            "plans": [
                {
                    "plan": f"{slug}/{name}",
                    "version": header.get("plan_version", "0"),
                    "state": state,
                    "steps": [
                        {
                            "step": step,
                            "title": titles.get(step, ""),
                            "needs": list(needs),
                            "item": item_name,
                            "state": step_state,
                            "detail": detail,
                        }
                        for step, needs, item_name, step_state, detail in steps
                    ],
                }
                for slug, name, header, state, titles, steps in plans_data
            ]
        })
        return 0
    for index, (slug, name, header, state, titles, steps) in enumerate(plans_data):
        if index:
            print()
        print(f"===== plan {slug}/{name} v{header.get('plan_version', '0')} ({state}) =====")
        rows = [
            (str(step), short(titles.get(step, ""), 40), ",".join(map(str, needs)), item_name, step_state, detail)
            for step, needs, item_name, step_state, detail in steps
        ]
        if not rows:
            print("no steps: write them as a numbered list under ## Steps")
            continue
        print("\n".join(dashboard.table(("STEP", "TITLE", "NEEDS", "ITEM", "STATE", "DETAIL"), rows)))
    if not targets:
        print("no plans")
    return 0


def cmd_repos(args):
    for slug in store.repos():
        try:
            with open(os.path.join(store.boards_root(), slug, ".repo"), encoding="utf-8") as source:
                bound = source.read().strip()
        except FileNotFoundError:
            bound = ""
        print(f"{slug}  {bound}".rstrip())
    return 0


def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", help="the repo's board, instead of the repo around the current directory")
    actor = argparse.ArgumentParser(add_help=False)
    actor.add_argument("--session", help="your session (or PANTHEON_SESSION); it fixes your role")
    actor.add_argument("--role", choices=board.ROLES, help="without a session: only human")

    root = argparse.ArgumentParser(prog="pantheon", description="Shared turn board for agents and the human.")
    commands = root.add_subparsers(dest="command", required=True)

    benchmark = commands.add_parser("bench", help="run and report historical verification cases")
    benchmark_commands = benchmark.add_subparsers(dest="bench_command", required=True)
    benchmark_run = benchmark_commands.add_parser("run", parents=[common])
    benchmark_run.add_argument("--cast", required=True, metavar="ROLE=AGENT[:MODEL]")
    benchmark_run.add_argument("--case", action="append")
    benchmark_run.set_defaults(run=lambda args: bench.run(args, sys.modules[__name__]))
    benchmark_report = benchmark_commands.add_parser("report", parents=[common])
    benchmark_report.add_argument("--json", action="store_true")
    benchmark_report.set_defaults(run=lambda args: bench.report(args, sys.modules[__name__]))

    init = commands.add_parser("init", parents=[common], help="open an item or a plan")
    init.add_argument("item")
    init.add_argument("--kind", choices=("change", "plan"), default="change")
    init.add_argument("--title")
    init.add_argument("--branch")
    init.add_argument("--worktree")
    init.add_argument("--mr", help="MR (GitLab) or PR (GitHub) number")
    init.add_argument("--max-rounds", type=int, default=3)
    init.add_argument("--plan")
    init.add_argument("--step", type=int)
    init.add_argument("--session", help="an orchestrator opening a step of its plan (or PANTHEON_SESSION)")
    init.add_argument(
        "--new-worktree", action="store_true",
        help="create the worktree at [worktrees] path of the config (a step of a plan with a mandate always does)",
    )
    init.add_argument("--base", help="the commit the new worktree branches from (default: the plan's base, or HEAD)")
    init.add_argument("--ignore-needs", action="store_true", help="open a step before the steps it needs are done")
    init.add_argument("--flow", help="roles in order, e.g. coder,reviewer (default: coder,reviewer,qa; plans planner,reviewer)")
    init.set_defaults(run=cmd_init)

    close = commands.add_parser("close", parents=[common], help="close items with a reason")
    close.add_argument("items", nargs="+")
    close.add_argument("--reason", required=True, choices=("done", "superseded", "abandoned"))
    close.add_argument("-m", "--message")
    close.set_defaults(run=cmd_close)

    reopen = commands.add_parser("reopen", parents=[common, actor], help="reopen a closed item")
    reopen.add_argument("item")
    reopen.add_argument("--next", choices=board.ROLES)
    reopen.add_argument("--expect-turn", type=int)
    reopen.add_argument("-m", "--message", required=True)
    reopen.set_defaults(run=cmd_reopen)

    plan = commands.add_parser("plan", parents=[common, actor], help="write or revise a plan's text")
    plan.add_argument("item")
    plan.add_argument("--file", required=True)
    plan.set_defaults(run=cmd_plan)

    post = commands.add_parser("post", parents=[common, actor], help="take a turn and hand it over")
    post.add_argument("item")
    post.add_argument("--next", choices=board.ROLES, help="default: the flow; agents may only escalate to human")
    post.add_argument("--commit")
    post.add_argument(
        "--stage", action="append",
        help="a changed path for the commit Pantheon makes (repeatable; the alternative to --commit)",
    )
    post.add_argument("--commit-message", help="the message of the commit Pantheon makes, with --stage")
    post.add_argument("--helper", action="append", help="coder helper agent:model, repeatable")
    post.add_argument("--verdict", choices=board.VERDICTS)
    post.add_argument("--findings")
    post.add_argument("--mr", help="record the MR or PR number")
    post.add_argument("-m", "--message")
    post.add_argument("--file")
    post.add_argument("--expect-turn", type=int, help="refuse the action if the item's turn is not this number")
    post.set_defaults(run=cmd_post)

    wait = commands.add_parser("wait", parents=[common, actor], help="block until the turn is yours")
    wait.add_argument("item")
    wait.add_argument("--after-turn", type=int, required=True)
    wait.add_argument("--timeout", type=float)
    wait.add_argument("--interval", type=float, default=2.0)
    wait.set_defaults(run=cmd_wait)

    show = commands.add_parser("show", parents=[common], help="print an item with its history")
    show.add_argument("item")
    show.add_argument("--brief", action="store_true")
    show.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    show.set_defaults(run=cmd_show)

    inbox = commands.add_parser("inbox", parents=[common, actor], help="block until any item is yours")
    inbox.add_argument("--agent", help="wait for any free turn assigned to this agent")
    inbox.add_argument("--handed-to", action="append", choices=board.ROLES)
    inbox.add_argument("--all", action="store_true", help="every repo")
    inbox.add_argument("--timeout", type=float)
    inbox.add_argument("--interval", type=float, default=2.0)
    inbox.set_defaults(run=cmd_inbox)

    listing = commands.add_parser("list", parents=[common], help="every item's turn without waiting")
    listing.add_argument("--role", choices=board.ROLES)
    listing.add_argument("--all", action="store_true", help="every repo, and the finished items it hides otherwise")
    listing.add_argument("--closed", action="store_true", help="show only closed items")
    listing.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    listing.set_defaults(run=cmd_list)

    ready = commands.add_parser("ready", parents=[common], help="the steps of each approved plan and which can start")
    ready.add_argument("plan", nargs="?", help="one plan; default: every plan in scope")
    ready.add_argument("--all", action="store_true", help="every repo")
    ready.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    ready.set_defaults(run=cmd_ready)

    repos = commands.add_parser("repos", help="every repo with a board")
    repos.set_defaults(run=cmd_repos, repo=None)

    join = commands.add_parser("join", parents=[common], help="start a session: an agent taking a role")
    join.add_argument("item", nargs="?", help="the item to work on; without it, wait with inbox")
    join.add_argument("--role", required=True, choices=AGENT_ROLES)
    join.add_argument("--agent", required=True)
    join.add_argument("--model", required=True, help="the model the agent runs, e.g. claude-opus-5-5")
    join.add_argument("--mode", choices=sessions.MODES, default="interactive")
    join.add_argument("--harness-session", help="the CLI's own session id, to resume it later")
    join.add_argument("--pid", type=int, help="the agent's process, when Pantheon launched it")
    join.set_defaults(run=cmd_join)

    note = commands.add_parser("note", parents=[common, actor], help="add a note without taking the turn")
    note.add_argument("item")
    note.add_argument("-m", "--message")
    note.add_argument("--file")
    note.add_argument("--key", choices=("delivery",), help="the human records the delivery of a finished item")
    note.add_argument("--expect-turn", type=int, help="refuse the action if the item's turn is not this number")
    note.set_defaults(run=cmd_note)

    approve = commands.add_parser(
        "approve", parents=[common],
        help="approve an item for dispatch with its cast, or a plan with its orchestrator and cast rule",
    )
    approve.add_argument("item")
    approve.add_argument("--session", help="an orchestrator approving a step of its plan (or PANTHEON_SESSION)")
    approve.add_argument("--cast", action="append", metavar="ROLE=AGENT[:MODEL]", help="repeat per role; defaults come from [defaults.cast] or the plan's cast rule")
    approve.add_argument("--dispatch", action="store_true", help="launch the current turn right away")
    approve.add_argument("--orchestrator", metavar="AGENT:MODEL", help="a plan: the orchestrator its mandate names")
    approve.add_argument(
        "--cast-rule", metavar="RULE",
        help="a plan: 'baja=a:m media=a:m alta=a:m muy-alta=a:m checkers=a:m,a:m'",
    )
    approve.add_argument("--base", help="a plan: the commit its steps start from (default HEAD of the main checkout)")
    approve.add_argument("--expect-turn", type=int, help="refuse the action if the item's turn is not this number")
    approve.set_defaults(run=cmd_approve)

    status = commands.add_parser("status", parents=[common], help="a plan's dashboard: steps, cast, rounds, verdicts, alerts, tokens")
    status.add_argument("plan")
    status.set_defaults(run=cmd_status)

    spending = commands.add_parser(
        "usage", parents=[common],
        help="tokens and estimated cost per item, plan, role, agent:model and UTC day, with prices from [prices]",
    )
    spending.add_argument("plan", nargs="?", help="one plan's items; default: every item in scope")
    spending.add_argument("--all", action="store_true", help="every repo")
    spending.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    spending.set_defaults(run=cmd_usage)

    mandate = argparse.ArgumentParser(add_help=False)
    mandate.add_argument("item")
    mandate.add_argument("--session", help="the orchestrator's session (or PANTHEON_SESSION)")
    relaunch = commands.add_parser("relaunch", parents=[common, mandate], help="orchestrator: launch the turn's agent again")
    relaunch.set_defaults(run=cmd_relaunch)
    extra = commands.add_parser("extra-round", parents=[common, mandate], help="orchestrator: one extra round per step")
    extra.set_defaults(run=cmd_extra_round)
    escalate = commands.add_parser("escalate", parents=[common, mandate], help="orchestrator: move the coder one level up the rule")
    escalate.set_defaults(run=cmd_escalate)

    tanda = commands.add_parser("batch", parents=[common], help="test the branches of a batch together in a temporary clone")
    tanda.add_argument("plan")
    tanda.add_argument("--session", help="the orchestrator's session (or PANTHEON_SESSION)")
    tanda.add_argument("--item", action="append", help="an item to include; default: the finished steps")
    tanda.add_argument("--run", action="append", dest="checks", metavar="COMMAND", help="a check command, repeatable")
    tanda.set_defaults(run=cmd_batch)

    revoke = commands.add_parser("revoke", parents=[common], help="withdraw an item's dispatch approval")
    revoke.add_argument("item")
    revoke.add_argument("--expect-turn", type=int, help="refuse the action if the item's turn is not this number")
    revoke.set_defaults(run=cmd_revoke)

    launch = commands.add_parser("dispatch", parents=[common], help="launch the agent whose turn it is (needs approve)")
    launch.add_argument("item")
    launch.add_argument("--dry-run", action="store_true", help="print the command instead of running it")
    launch.add_argument("--expect-turn", type=int, help="refuse the action if the item's turn is not this number")
    launch.set_defaults(run=cmd_dispatch)

    watcher = commands.add_parser("elios", help="watch every board: launch approved turns, free dead sessions' items, notify")
    watcher.add_argument("action", nargs="?", choices=("status",), help="read watcher and systemd status")
    watcher.add_argument("--json", action="store_true", help="print status as JSON with schema: 1")
    watcher.add_argument("--once", action="store_true", help="look once and exit")
    watcher.add_argument("--interval", type=float, help="seconds between looks (default: [elios] interval_seconds, 5)")
    watcher.add_argument("--dry-run", action="store_true", help="print the turns it would launch now, and change nothing")
    watcher.add_argument("--install", action="store_true", help="write the systemd user unit with this PATH and enable it")
    watcher.set_defaults(run=cmd_elios)

    alerts = commands.add_parser("alerts", parents=[common], help="what Elios and the orchestrator did and why: their `alert` notes")
    alerts.add_argument("item", nargs="?", help="one item; default: every item in scope")
    alerts.add_argument("--all", action="store_true", help="every repo")
    alerts.add_argument("--failures", action="store_true", help="show only failure alerts")
    alerts.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    alerts.set_defaults(run=cmd_alerts)

    claim = commands.add_parser("claim", parents=[common, actor], help="hold an item whose turn is yours")
    claim.add_argument("item")
    claim.set_defaults(run=cmd_claim)

    release = commands.add_parser("release", parents=[common, actor], help="stop holding an item")
    release.add_argument("item")
    release.set_defaults(run=cmd_release)

    heartbeat = commands.add_parser("heartbeat", help="keep a session alive during long work")
    heartbeat.add_argument("session")
    heartbeat.set_defaults(run=cmd_heartbeat)

    leave = commands.add_parser("leave", help="end a session and release its items")
    leave.add_argument("session")
    leave.set_defaults(run=cmd_leave)

    listing_sessions = commands.add_parser("sessions", help="every live or stale session")
    listing_sessions.add_argument("--all", action="store_true", help="also the sessions that left")
    listing_sessions.add_argument("--json", action="store_true", help="print the result as JSON with schema: 1")
    listing_sessions.set_defaults(run=cmd_sessions)

    author = commands.add_parser("authorship", help="check a text or a commit for agent attribution")
    source = author.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="an MR or PR description, or a comment")
    source.add_argument("-m", "--message")
    source.add_argument("--commit", help="a commit of the repo in the current directory")
    author.set_defaults(run=cmd_authorship)

    role = commands.add_parser("role", help="print a role's contract")
    role.add_argument("name", choices=board.ROLES)
    role.set_defaults(run=cmd_role)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if (
            args.run not in (cmd_elios, cmd_role, cmd_authorship, cmd_heartbeat, cmd_leave)
            and not os.environ.get("PANTHEON_SESSION")
            and not getattr(args, "session", None)
            and getattr(args, "role", None) in (None, "human")
            and not elios.lock_status()[0]
        ):
            print("warning: Elios is not running; start it with `systemctl --user start pantheon-elios`", file=sys.stderr)
        return args.run(args) or 0
    except (Failure, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
