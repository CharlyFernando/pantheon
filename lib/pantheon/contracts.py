"""Versioned role prefixes frozen into an approval."""

import hashlib
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VERSION = 1


def role_contract(role):
    try:
        with open(os.path.join(ROOT, "roles", f"{role}.md"), encoding="utf-8") as source:
            contract = source.read().strip()
    except FileNotFoundError:
        return ""
    if role == "human":
        return contract
    with open(os.path.join(ROOT, "rules", "autoria.md"), encoding="utf-8") as source:
        return f"{contract}\n\n{source.read().strip()}"


def prefix(role):
    contract = role_contract(role)
    if not contract:
        raise ValueError(f"no contract for {role}")
    return f"# Pantheon · contrato headless v{VERSION}\n\n{contract}\n\n"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
