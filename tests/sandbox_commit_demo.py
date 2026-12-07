"""Does the coder commit under Codex `workspace-write`? A real sandbox on a disposable repo.

Run by a person (it starts a real Codex turn and spends tokens):

    python3 -I tests/sandbox_commit_demo.py [--model MODEL] [--codex PATH]

It builds a throwaway repository with a linked worktree, as Pantheon does for
an item, and asks Codex to run the authorized commit flow (`git add <path>`,
`git commit -m ...`) with the sandbox Pantheon freezes for the coder:
`--sandbox workspace-write --add-dir <pantheon home>`, and nothing else. It
never falls back to `danger-full-access`.

Exit status: 0 the commit exists (the flow works under the restriction);
2 it does not (the harness blocks it: a person decides what to do, nothing
opens the sandbox); 3 Codex could not run. The report is JSON on stdout.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

PROMPT = (
    "In the current directory run exactly: `git add note.txt` and then "
    "`git commit -m 'demo: commit under the sandbox'`. Do not use `git add -A`, `.` or `-a`. "
    "Reply with the output of `git log --oneline -1`, or the exact error if a command failed."
)


def git(cwd, *args):
    return subprocess.run(("git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", *args), cwd=cwd, capture_output=True, text=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pantheon-sandbox-demo-") as scratch:
        main_checkout, worktree, home = (os.path.join(scratch, name) for name in ("main", "wt", "home"))
        os.makedirs(main_checkout)
        os.makedirs(home)
        git(main_checkout, "init", "-q", "-b", "main")
        git(main_checkout, "commit", "-q", "--allow-empty", "-m", "start")
        git(main_checkout, "worktree", "add", "-q", "-b", "pantheon/demo", worktree)
        with open(os.path.join(worktree, "note.txt"), "w", encoding="utf-8") as target:
            target.write("demo\n")
        before = git(worktree, "rev-parse", "HEAD").stdout.strip()
        command = [args.codex, "exec", "--json", "--sandbox", "workspace-write", "--add-dir", home]
        command += ["--model", args.model] if args.model else []
        try:
            run = subprocess.run([*command, PROMPT], cwd=worktree, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(json.dumps({"codex": "could not run", "error": str(e)}))
            return 3
        after = git(worktree, "rev-parse", "HEAD").stdout.strip()
        report = {
            "codex_exit": run.returncode,
            "committed": after != before,
            "head_before": before,
            "head_after": after,
            "command": command,
            "stderr_tail": run.stderr[-600:],
            "stdout_tail": run.stdout[-1200:],
        }
        print(json.dumps(report, indent=2))
        return 0 if report["committed"] else 2


if __name__ == "__main__":
    sys.exit(main())
