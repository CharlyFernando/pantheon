"""The commit a coder asks Pantheon to make when its sandbox keeps `.git` read-only.

A coder under Codex `workspace-write` cannot write the index of a linked
worktree, so it posts the paths it changed and the message instead of the
commit. Pantheon, which runs outside that sandbox, performs the commit with
the repository's own identity, adds only the named files, and records the
resulting SHA. The request travels in the header until then.
"""

import json
import os
import subprocess

from . import authorship, store

DIRECTORIES = (".", "..")
GLOBS = ("*", "?", "[", "]", "{", "}", "~")


class Failed(Exception):
    """The commit did not happen; the text is the reason to show the human."""


def check_path(worktree, path):
    """`path` as a changed file of `worktree`, or ValueError saying why not.

    A tracked file that no longer exists is a change too: the request names it
    and the commit removes it, which is what `git add -- <path>` stages.
    """
    if not path or path != path.strip():
        raise ValueError("a staged path cannot be empty or padded with spaces")
    if os.path.isabs(path) or path.startswith("~"):
        raise ValueError(f"{path}: the path must be relative to the worktree")
    if path in DIRECTORIES or path.lower() in ("-a", "-all") or any(c in path for c in GLOBS):
        raise ValueError(f"{path}: name the file itself, without -A, . or globs")
    root = os.path.realpath(worktree)
    full = os.path.realpath(os.path.join(root, path))
    if not full.startswith(root + os.sep):
        raise ValueError(f"{path}: the path leaves the worktree")
    if os.path.isdir(full):
        raise ValueError(f"{path}: name the file itself, without -A, . or globs")
    status = store.git(worktree, "status", "--porcelain", "--", path) or ""
    if not os.path.lexists(full):
        if not any("D" in line[:2] for line in status.splitlines()):
            raise ValueError(f"{path}: no such file")
        return path
    if not status:
        raise ValueError(f"{path}: nothing changed there")
    return path


def check_message(message):
    """`message` as a one-line commit message with no agent signature, or ValueError."""
    text = (message or "").strip()
    if not text:
        raise ValueError("a staged commit needs --commit-message")
    if len(text.splitlines()) > 1:
        raise ValueError("--commit-message must be a single line")
    found = authorship.find(text)
    if found:
        raise ValueError("the commit message credits an agent: " + "; ".join(found))
    return text


def check(worktree, paths, message):
    """The validated (paths, message) of a request, or ValueError naming the problem."""
    if not worktree or not os.path.isdir(worktree):
        raise ValueError("the item has no worktree to commit in")
    if not paths:
        raise ValueError("a staged commit needs at least one --stage path")
    checked = []
    for path in paths:
        if path not in checked:
            checked.append(check_path(worktree, path))
    return checked, check_message(message)


def store_pending(header, paths, message):
    """The header with the request kept as a single-line pending commit."""
    header = dict(header)
    header["pending_commit"] = json.dumps(list(paths))
    header["pending_message"] = message
    return header


def pending(header):
    """(paths, message) of the request waiting in `header`, or ([], "") without one."""
    raw = header.get("pending_commit") or ""
    if not raw:
        return [], ""
    try:
        paths = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"the pending commit is unreadable: {e}") from e
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ValueError("the pending commit does not name a list of paths")
    return paths, header.get("pending_message", "")


def _reason(done):
    text = (done.stderr or "").strip() or (done.stdout or "").strip()
    return " ".join(text.split()) or f"git exited with {done.returncode}"


def make(worktree, paths, message):
    """Commit the named files in `worktree`; return the full SHA, or raise Failed with the reason."""
    paths, message = check(worktree, paths, message)
    for arguments in (("add", "--", *paths), ("commit", "--only", "-m", message, "--", *paths)):
        done = subprocess.run(("git", *arguments), cwd=worktree, capture_output=True, text=True)
        if done.returncode:
            raise Failed(_reason(done))
    sha = store.git(worktree, "rev-parse", "--verify", "HEAD^{commit}") or ""
    if len(sha) not in (40, 64):
        raise Failed("git left no commit behind")
    return sha
