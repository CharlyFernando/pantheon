"""Deterministic pointers into a change and related code."""

import re
import subprocess

from . import permissions, store

LIMIT = 30


def git(path, *args):
    result = subprocess.run(("git", *args), cwd=path, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def section(title, lines):
    lines = list(dict.fromkeys(lines))
    print(title)
    print("\n".join(lines[:LIMIT]) or "(none)")
    if len(lines) > LIMIT:
        print(f"… {len(lines) - LIMIT} más")
    print()


def show(slug, header):
    path = header.get("worktree")
    if not path:
        raise ValueError("item has no worktree")
    plan = header.get("plan")
    plan_header = store.read(slug, plan)[0] if plan else {}
    base = plan_header.get("base") or git(store.main_checkout(slug), "rev-parse", "HEAD").strip()
    base = git(path, "merge-base", base, "HEAD").strip()
    diff = git(path, "diff", "--no-ext-diff", "--unified=3", base, "HEAD", "--")
    files = git(path, "diff", "--name-only", base, "HEAD", "--").splitlines()
    section("Diff stat", git(path, "diff", "--stat", base, "HEAD", "--").splitlines())
    functions = []
    terms = set()
    filename = ""
    number = 0
    for line in diff.splitlines():
        if line.startswith("--- a/"):
            filename = line[6:]
        elif line.startswith("+++ b/"):
            filename = line[6:]
        elif line.startswith("@@"):
            hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)", line)
            if hunk:
                number = int(hunk.group(1))
                if hunk.group(2).strip():
                    functions.append(f"{filename}:{number}: {hunk.group(2).strip()}")
        elif line.startswith(("+", "-", " ")) and not line.startswith(("+++", "---")):
            code = line[1:]
            match = re.search(r"\b(?:def|function|class)\s+([A-Za-z_]\w*)", code)
            if match:
                functions.append(f"{filename}:{number}: {match.group(1)}")
            if line[0] in "+-" and not re.search(r"(^|/)(tests?|specs?)(/|[_.-])|(^|/)(test_|.*_test\.)", filename, re.I):
                code = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "", code)
                if match:
                    terms.add(match.group(1))
                terms.update(a or b for a, b in re.findall(
                    r"\.([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+)\b|\b([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+)\s*\(", code
                ))
            if not line.startswith("-"):
                number += 1
    section("Archivos y funciones", files + functions)
    words = sorted(terms)
    pointers = []
    if words:
        args = ["git", "grep", "-n", "-I", "-F", "-w"]
        for word in words:
            args.extend(("-e", word))
        args.extend(("HEAD", "--", "."))
        found = subprocess.run(args, cwd=path, capture_output=True, text=True)
        if found.returncode not in (0, 1):
            raise ValueError(found.stderr.strip())
        locations = set()
        patterns = [re.compile(r"\b" + re.escape(word) + (r"\b" if "_" in word else r"\s*\(")) for word in words]
        for line in found.stdout.splitlines():
            match = re.match(r"HEAD:(.*?):(\d+):(.*)", line)
            if (match and match.group(1) not in files
                    and not match.group(1).lower().endswith((".md", ".rst", ".txt"))
                    and not re.search(r"(^|/)(tests?|specs?)(/|[_.-])|(^|/)(test_|.*_test\.)", match.group(1), re.I)
                    and any(pattern.search(match.group(3)) for pattern in patterns)):
                locations.add((match.group(1), int(match.group(2))))
        names = sorted({name for name, _ in locations})
        guards = set()
        if names:
            args = ["git", "grep", "-n", "-I", "-E", "-e", r"\b(pending_commit|holder|lock)\b|_lock|\block_", "HEAD", "--"]
            args.extend(f":(literal){name}" for name in names)
            found = subprocess.run(args, cwd=path, capture_output=True, text=True)
            if found.returncode not in (0, 1):
                raise ValueError(found.stderr.strip())
            for line in found.stdout.splitlines():
                match = re.match(r"HEAD:(.*?):(\d+):", line)
                if match:
                    guards.add((match.group(1), int(match.group(2))))
        nearby = {}
        for name, number in locations:
            close = sorted(guard for file, guard in guards if file == name and abs(guard - number) <= 10)
            nearby[(name, number)] = close
        ordered = sorted(locations, key=lambda location: (not nearby[location], location))
        for name, number in ordered:
            if nearby[(name, number)]:
                pointers.extend(f"{name}:{guard}" for guard in nearby[(name, number)])
                pointers.append(f"{name}:{number}")
        pointers.extend(f"{name}:{number}" for name, number in ordered if not nearby[(name, number)])
    section("Caminos parecidos y guardas", pointers)
    section("Commits de la base", git(path, "log", "--oneline", "-15", base).splitlines())
    tests = [name for name in files if re.search(r"(^|/)(tests?|specs?)(/|[_.-])|(^|/)(test_|.*_test\.)", name, re.I)]
    section("Tests modificados y checks configurados", tests + permissions.extra_rules(slug))
