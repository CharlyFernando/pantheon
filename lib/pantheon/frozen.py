"""The effective configuration of an approval, frozen when the human approves.

`approve` resolves, for every role of the cast, the agent definition (built-in
defaults, `[agents.<name>]`, then `[repos.<repo>.agents.<name>]`), its model,
launch and resume templates, `effort` and `profile` when the config sets
them, the sandbox, the writable roots and the extra command rules of the
repo. That specification is written next to the board as
`<item>.spec.<hash16>.json` and the header keeps `spec: <version>:<sha256>`.
Dispatch, Elios, launch and resume read only that file, never the live
config, so changing the global or the local config afterwards changes
nothing for an approved item; a new approval resolves again. An item
approved before this existed has no `spec` and must be approved again.

Nothing secret is copied: a template that carries a key, token or password is
refused, and the environment kept is only what Pantheon itself sets
(`CODEX_HOME`). The snapshot is checked, together with the permission policy
(never `danger-full-access`), before anything is launched.
"""

import hashlib
import json
import os
import re

from . import agents, contracts, permissions, store

VERSION = 1
SECRET = re.compile(r"(?i)(?:api[_-]?key|token|secret|passw(?:or)?d|credential)\s*=\s*\S|\bsk-[A-Za-z0-9_-]{16,}|\bBearer\s+\S{8,}")
ROLE_KEYS = (
    "agent", "model", "enabled", "headless", "launch", "resume", "codex_home", "effort", "profile",
    "sandbox", "writable_roots", "allow", "pantheon", "env", "prefix", "prefix_version", "prefix_hash",
)


class Invalid(ValueError):
    """The snapshot of an approval is missing or cannot be trusted."""


def canonical(spec):
    return json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()


def reference(spec):
    """The header value that names a snapshot: `<version>:<sha256>`."""
    return f"{VERSION}:{digest(spec)}"


def path_for(slug, item, ref):
    version, _, sha = ref.partition(":")
    if version != str(VERSION) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise Invalid(f"{slug}/{item}: the spec reference {ref!r} is not <version>:<sha256> of version {VERSION}")
    return os.path.join(store.boards_root(), store.check_name("repo", slug), f"{store.check_name('item', item)}.spec.{sha[:16]}.json")


def check_template_safe(template, name):
    for part in template:
        if SECRET.search(part):
            raise ValueError(f"{name} carries what looks like a secret; keep secrets in the environment, not in a template")
        if permissions.OPENS_SANDBOX.search(part):
            raise ValueError(f"{name}: {part!r} opens the sandbox; Pantheon launches Codex with workspace-write at most")


def role_spec(slug, role, agent, model):
    """The frozen entry of one role; ValueError when the config cannot be launched."""
    definition = agents.definition(agent, slug)
    if not definition.get("enabled", True):
        raise ValueError(f"agent {agent} is disabled in the config")
    prefix = contracts.prefix(role)
    entry = {
        "agent": agent,
        "model": model,
        "enabled": True,
        "headless": bool(definition.get("headless", True)),
        "launch": list(definition.get("launch") or []),
        "resume": list(definition.get("resume") or []),
        "codex_home": "",
        "effort": str(definition.get("effort", "")),
        "profile": str(definition.get("profile", "")),
        "sandbox": permissions.sandbox(role),
        "writable_roots": [permissions.board_dir(role)],
        "allow": list(permissions.extra_rules(slug)),
        "pantheon": permissions.command(),
        "env": {},
        "prefix": prefix,
        "prefix_version": contracts.VERSION,
        "prefix_hash": contracts.digest(prefix),
    }
    if definition.get("codex_home"):
        entry["codex_home"] = os.path.abspath(os.path.expanduser(str(definition["codex_home"])))
        entry["env"]["CODEX_HOME"] = entry["codex_home"]
    if entry["headless"]:
        for kind in ("launch", "resume"):
            template = entry[kind]
            if kind == "resume" and not template:
                continue
            agents.check_template(template, f"[agents.{agent}] {kind}")
            check_template_safe(template, f"[agents.{agent}] {kind}")
    permissions.profile(role, slug, entry["pantheon"], extra=entry["allow"])
    return entry


def resolve(slug, cast):
    """The specification of an approval for `cast` ({role: (agent, model)}) in repo `slug`."""
    agents.validate_config(slug)
    return {
        "version": VERSION,
        "repo": slug,
        "home": store.home(),
        "roles": {role: role_spec(slug, role, agent, model) for role, (agent, model) in cast.items()},
    }


def freeze(slug, item, cast):
    """Resolve, write the snapshot and return (reference, spec). Idempotent for the same content."""
    spec = resolve(slug, cast)
    ref = reference(spec)
    path = path_for(slug, item, ref)
    if not os.path.exists(path):
        store.write_text(path, json.dumps(spec, indent=2, sort_keys=True) + "\n")
    return ref, spec


def refreeze(slug, item, header, cast):
    """The snapshot after the cast changed by a mandate action (an escalation), as (reference, note).

    Roles whose agent and model did not change keep their approved entry, so the
    live config never reaches them; only a role that now has another agent is
    resolved again. An item without a valid snapshot cannot be refrozen: the
    human approves it again.
    """
    try:
        current = load(slug, item, header)
    except Invalid as e:
        raise ValueError(str(e)) from e
    roles = dict(current["roles"])
    fresh = {role: pair for role, pair in cast.items() if role not in roles or (roles[role]["agent"], roles[role]["model"]) != pair}
    if fresh:
        agents.validate_config(slug)
    for role, (agent, model) in fresh.items():
        roles[role] = role_spec(slug, role, agent, model)
    spec = {**current, "roles": {role: roles[role] for role in cast}}
    ref = reference(spec)
    path = path_for(slug, item, ref)
    if not os.path.exists(path):
        store.write_text(path, json.dumps(spec, indent=2, sort_keys=True) + "\n")
    return ref, note(ref, header.get("spec", ""), current, spec)


def load(slug, item, header):
    """The snapshot the header names, verified; Invalid when absent, altered or against the policy."""
    ref = header.get("spec", "")
    if not ref:
        raise Invalid(
            f"{slug}/{item} was approved before the configuration was frozen: "
            f"the human approves it again (`approve {slug}/{item} --cast …`) to use the current config"
        )
    path = path_for(slug, item, ref)
    try:
        with open(path, encoding="utf-8") as source:
            spec = json.load(source)
    except FileNotFoundError as e:
        raise Invalid(f"{slug}/{item}: the approved spec {path} is missing; approve it again") from e
    except (OSError, ValueError) as e:
        raise Invalid(f"{slug}/{item}: the approved spec {path} cannot be read: {e}") from e
    if not isinstance(spec, dict) or reference(spec) != ref:
        raise Invalid(f"{slug}/{item}: the approved spec {path} does not match its hash {ref}; approve it again")
    validate(spec, slug)
    return spec


def validate(spec, slug):
    """Shape and policy of a snapshot; Invalid on anything a launch must not trust."""
    roles = spec.get("roles")
    if spec.get("version") != VERSION or spec.get("repo") != slug or not isinstance(roles, dict) or not roles:
        raise Invalid(f"the approved spec is not a version {VERSION} spec of {slug}")
    for role, entry in roles.items():
        if isinstance(entry, dict) and not {"prefix", "prefix_version", "prefix_hash"} <= set(entry):
            raise Invalid(f"the approved spec of {role} has no frozen role prefix; approve the item again")
        if not isinstance(entry, dict) or set(entry) != set(ROLE_KEYS):
            raise Invalid(f"the approved spec of {role} does not have exactly {', '.join(ROLE_KEYS)}")
        try:
            if not isinstance(entry["prefix"], str) or not entry["prefix"] or not isinstance(entry["prefix_version"], int) or entry["prefix_version"] < 1 or entry["prefix_hash"] != contracts.digest(entry["prefix"]):
                raise ValueError("invalid frozen role prefix or hash")
            if role not in permissions.PANTHEON_COMMANDS:
                raise ValueError(f"no permissions for the role {role!r}")
            for kind in ("launch", "resume"):
                template = entry[kind]
                if not isinstance(template, list) or not all(isinstance(part, str) for part in template):
                    raise ValueError(f"{kind} is a list of strings")
                if entry["headless"] and (template or kind == "launch"):
                    agents.check_template(template, f"{role} {kind}")
                    check_template_safe(template, f"{role} {kind}")
            permissions.check_frozen(role, entry, spec.get("home", ""))
        except ValueError as e:
            raise Invalid(f"the approved spec of {role} is invalid: {e}") from e


def role_of(spec, role, agent, model):
    """The frozen entry of `role`, which must be the agent and model the header casts."""
    entry = spec["roles"].get(role)
    if not entry or (entry["agent"], entry["model"]) != (agent, model):
        raise Invalid(f"the approved spec does not match the cast for {role}: approve it again")
    return entry


def changes(before, after):
    """Short lines naming what an approval changed against the previous one."""
    lines = []
    old, new = (before or {}).get("roles", {}), after["roles"]
    for role in sorted(set(old) | set(new)):
        if role not in old:
            lines.append(f"{role}: added")
        elif role not in new:
            lines.append(f"{role}: removed")
        else:
            changed = [key for key in ROLE_KEYS if old[role].get(key) != new[role].get(key)]
            if changed:
                lines.append(f"{role}: {', '.join(changed)}")
    return lines


def note(ref, previous_ref, before, after):
    """The text an approval adds to the history about its spec."""
    text = f"Spec: {ref}"
    if previous_ref and previous_ref != ref:
        diff = "; ".join(changes(before, after)) or "no role fields"
        text += f" (replaces {previous_ref}: {diff})"
    elif previous_ref:
        text += " (unchanged)"
    return text
