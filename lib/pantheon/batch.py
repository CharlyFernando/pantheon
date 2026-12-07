"""`batch PLAN`: the branches of a batch of steps tested together in a temporary clone.

The clone starts from the plan's base (or the repo's HEAD), merges the branch
of each item with `git merge --no-ff`, and runs each check command there. The
commands and their output become a `batch` note on the plan; the clone is
deleted afterwards. A failed merge stops the batch before the checks.
"""

import os
import subprocess
import tempfile

OUTPUT_LINES = 200
CHECK_TIMEOUT = 1800


def shown(output):
    lines = output.rstrip().splitlines()
    if len(lines) > OUTPUT_LINES:
        lines = [f"… ({len(lines) - OUTPUT_LINES} líneas antes)"] + lines[-OUTPUT_LINES:]
    return "\n".join("    " + line for line in lines)


def execute(argv, cwd, shell=False, timeout=CHECK_TIMEOUT):
    """(exit status, output) of a command; a timeout or a missing program is a failure, not an exception."""
    try:
        result = subprocess.run(
            argv, cwd=cwd, shell=shell, capture_output=True, text=True, errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as e:
        return 124, f"{e.stdout or ''}{e.stderr or ''}\n(timeout after {timeout} s)"
    except OSError as e:
        return 127, str(e)
    return result.returncode, result.stdout + result.stderr


def run(source, base, branches, commands, timeout=CHECK_TIMEOUT):
    """(passed, note text) of testing `branches` [(item, branch)] together with `commands` on a clone of `source`."""
    log = []
    passed = True
    with tempfile.TemporaryDirectory(prefix="pantheon-batch-") as scratch:
        clone = os.path.join(scratch, "repo")
        steps = [(("git", "clone", "--quiet", source, clone), scratch, f"git clone {source} <clon temporal>")]
        steps.append((("git", "checkout", "--quiet", "-b", "pantheon-batch", base or "HEAD"), clone, None))
        for item, branch in branches:
            steps.append((("git", "merge", "--no-ff", "--no-edit", "-m", f"batch: {item}", f"origin/{branch}"), clone, None))
        for argv, cwd, label in steps:
            code, output = execute(argv, cwd, timeout=timeout)
            log.append((label or " ".join(argv), code, output))
            if code:
                passed = False
                break
        if passed:
            for command in commands:
                code, output = execute(command, clone, shell=True, timeout=timeout)
                log.append((command, code, output))
                passed = passed and code == 0
    items = ", ".join(f"{item} ({branch})" for item, branch in branches) or "(ninguna rama)"
    lines = [f"Tanda {'OK' if passed else 'FALLÓ'}: {items}, desde {base or 'HEAD'}.", ""]
    for label, code, output in log:
        lines += [f"$ {label}", "", shown(output) or "    (sin salida)", "", f"exit {code}", ""]
    return passed, "\n".join(lines).rstrip()
