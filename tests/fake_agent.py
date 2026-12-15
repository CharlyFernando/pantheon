"""A stand-in for a headless agent, launched by dispatch in the tests.

argv: fake_agent.py launch|resume <conversation id> [--model M] <prompt>

It reads its role and item from the prompt, takes its turn through the real
CLI, and appends `mode conversation model role cwd` to $FAKE_RECORD and a JSON
line about how it was launched (its permissions, sandbox, stdin, process
group, CODEX_HOME, prompt) to $FAKE_RECORD.extra. With $FAKE_CRASH set, the
first run of a role exits without posting. A reviewer or
QA posts the verdicts listed in $FAKE_<ROLE> (comma separated, one per run,
the last one repeating).
"""

import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "pantheon.py")


def main():
    args = sys.argv[1:]
    mode, conversation = args[0], args[1]
    model = args[args.index("--model") + 1] if "--model" in args else ""
    text = args[-1]
    role = re.search(r"Eres el (\w+) del ítem", text).group(1)
    item = re.search(r"ítem (\S+) en Pantheon", text).group(1)
    record = os.environ["FAKE_RECORD"]
    with open(record, "a", encoding="utf-8") as target:
        target.write(f"{mode} {conversation} {model} {role} {os.getcwd()}\n")
    runs = sum(1 for line in open(record, encoding="utf-8") if f" {role} " in line)
    settings = args[args.index("--settings") + 1] if "--settings" in args else ""
    with open(record + ".extra", "a", encoding="utf-8") as target:
        extra = {
            "role": role,
            "settings": json.load(open(settings, encoding="utf-8")) if settings else None,
            "sandbox": args[args.index("--sandbox") + 1] if "--sandbox" in args else "",
            "add_dir": args[args.index("--add-dir") + 1] if "--add-dir" in args else "",
            "stdin": sys.stdin.read() if not sys.stdin.isatty() else "tty",
            "group_leader": os.getpgrp() == os.getpid(),
            "codex_home": os.environ.get("CODEX_HOME", ""),
            "prompt": text,
        }
        target.write(json.dumps(extra) + "\n")
    if os.environ.get("FAKE_CRASH") and runs == 1:
        sys.exit(0)
    command = [sys.executable, "-I", SCRIPT, "post", item]
    if role in ("coder", "designer"):
        staged = [path for path in os.environ.get("FAKE_STAGE", "").split(",") if path]
        if staged:
            for path in staged:
                with open(path, "w", encoding="utf-8") as target:
                    target.write(f"round {runs}\n")
            command += ["--commit-message", f"round {runs}", "-m", f"round {runs}"]
            for path in staged:
                command += ["--stage", path]
        else:
            subprocess.run(
                ("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", f"round {runs}"),
                check=True, capture_output=True,
            )
            commit = subprocess.check_output(("git", "rev-parse", "HEAD"), text=True).strip()
            command += ["--commit", commit, "-m", f"round {runs}"]
    else:
        verdicts = os.environ.get(f"FAKE_{role.upper()}", "APPROVED" if role == "reviewer" else "PASSED").split(",")
        verdict = verdicts[min(runs, len(verdicts)) - 1]
        command += ["--verdict", verdict, "-m", f"{role} says {verdict}"]
        if verdict in ("CHANGES_REQUESTED", "FAILED"):
            command += ["--findings", "fix"]
    at = command.index("-m") + 1
    message = command[at]
    command[at] = f"## Qué hice\n{message}\n## Por qué\nFixture\n## Cómo lo probé\nTests\n## Fallos\nfix: {message}\n## Observaciones\nTests"
    result = subprocess.run(command).returncode
    if os.environ.get("FAKE_USAGE"):
        with open(os.environ["FAKE_USAGE"], encoding="utf-8") as source:
            print(source.read(), end="", flush=True)
    sys.exit(result)


if __name__ == "__main__":
    main()
