"""The worktree of an item: `[worktrees] path` of the config, branch `pantheon/<item>`.

A step of a plan starts from the base fixed when the plan was approved and
adds, with `git merge --no-ff`, the branch of every step it depends on, which
may be finished and not merged yet. A branch or a folder that already exists,
or a merge with conflicts, is refused and leaves nothing behind: no worktree,
no branch, no folder.
"""

import os
import shutil
import subprocess

from . import store

DEFAULT_PATH = "~/code/{repo}-worktrees/{item}"


class Refused(ValueError):
    """The worktree cannot be created; nothing was left behind."""


def path_for(slug, item):
    template = store.load_config().get("worktrees", {}).get("path", DEFAULT_PATH)
    return os.path.abspath(os.path.expanduser(template.format(repo=slug, item=item)))


def branch_for(item):
    return f"pantheon/{item.lower()}"


def run(cwd, *args):
    return subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True, check=False)


def check_free(repo, path, branch):
    """Refuse before creating anything when the folder or the branch already exists."""
    if os.path.exists(path):
        raise Refused(f"{path} already exists")
    if run(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        raise Refused(f"the branch {branch} already exists")


def remove(repo, path, branch):
    """Undo a partial creation: the worktree, its folder and its branch."""
    run(repo, "worktree", "remove", "--force", path)
    if os.path.exists(path):
        shutil.rmtree(path, ignore_errors=True)
    run(repo, "worktree", "prune")
    run(repo, "branch", "-D", branch)


def create(repo, path, branch, base="HEAD", merges=()):
    """Create the worktree on a new branch from `base` and merge each (ref, label) of `merges` into it.

    `repo` is a checkout of the repository. Returns the merged labels;
    Refused, with nothing left behind, when anything fails.
    """
    check_free(repo, path, branch)
    result = run(repo, "worktree", "add", "-b", branch, path, base or "HEAD")
    if result.returncode:
        remove(repo, path, branch)
        raise Refused(f"git worktree add failed: {result.stderr.strip()}")
    for ref, label in merges:
        merged = run(path, "merge", "--no-ff", "--no-edit", "-m", f"Merge {label} ({ref})", ref)
        if merged.returncode:
            run(path, "merge", "--abort")
            remove(repo, path, branch)
            detail = (merged.stdout + merged.stderr).strip().splitlines()
            raise Refused(f"merging {label} ({ref}) failed: {detail[-1] if detail else 'conflict'}")
    return [label for _, label in merges]
