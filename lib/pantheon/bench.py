"""Run fixed historical checks and summarize their board results."""

import os
import re
import contextlib
import sys
import tomllib

from . import agents, board, store, usage

CASES = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "bench", "cases.toml")


def cases():
    with open(CASES, "rb") as source:
        return tomllib.load(source)["case"]


def run(args, cli):
    cli.human_only("bench run")
    slug, common = store.current_repo(args.repo)
    if not slug or not common:
        raise ValueError("bench run needs a git repo")
    cast = agents.parse_cast([args.cast])
    if len(cast) != 1:
        raise ValueError("provide one cast ROLE=AGENT[:MODEL]")
    role = next(iter(cast))
    if role not in board.CHECKERS:
        raise ValueError("bench cast must be reviewer or qa")
    available = cases()
    unknown = set(args.case or ()) - {case["id"] for case in available}
    if unknown:
        raise ValueError(f"unknown cases: {', '.join(sorted(unknown))}")
    selected = [case for case in available if case["role"] == role and (not args.case or case["id"] in args.case)]
    if args.case and len(selected) != len(set(args.case)):
        raise ValueError("selected cases must match the cast role")
    agents.complete_cast((role,), cast)
    existing = {name for _, name, _, _ in store.items([slug])}
    for case in selected:
        number = 1
        while f"BENCH-{case['id']}-{number}" in existing:
            number += 1
        name = f"BENCH-{case['id']}-{number}"
        existing.add(name)
        init = cli.parser().parse_args(["init", name, "--repo", slug, "--title", f"Benchmark: {case['id']}", "--new-worktree", "--base", case["commit"], "--flow", role, "--max-rounds", "1"])
        cli.cmd_init(init)
        with store.locked(slug):
            header, history = store.read(slug, name)
            header["commit"] = case["commit"]
            header["bench_case"] = case["id"]
            header, history = board.apply_note(header, history, "human", case["spec"])
            store.write(slug, name, header, history)
        approve = cli.parser().parse_args(["approve", name, "--repo", slug, "--cast", args.cast])
        cli.cmd_approve(approve)
    return 0


def report(args, cli):
    slug, _ = store.current_repo(args.repo)
    if not slug:
        raise ValueError("bench report needs a repo or --repo")
    case_map = {case["id"]: case for case in cases()}
    costs = {item["item"]: item["cost"] for item in usage.report([slug])["items"]}
    rows = []
    for _, name, header, history in store.items([slug]):
        match = re.fullmatch(r"BENCH-(.+)-(\d+)", name)
        if not match or match.group(1) not in case_map or header.get("bench_case") != match.group(1):
            continue
        case = case_map[match.group(1)]
        role = case["role"]
        cast = agents.parse_cast(header.get("cast", ""))
        if header.get("flow") != role or role not in cast:
            continue
        verdict = header.get(f"{role}_verdict", "") or header.get("verdict", "")
        outcome = "fail" if verdict in ("FAILED", "CHANGES_REQUESTED") else "pass" if verdict in ("PASSED", "APPROVED") else None
        sections = re.split(r"(?m)^## (?=turn \d+ · )", history)
        notes = header.get("findings", "") + "\n" + "\n".join(section for section in sections[1:] if re.match(rf"turn \d+ · {role}(?:@| |$)", section))
        matched = [word for word in case["keywords"] if word.casefold() in notes.casefold()]
        rows.append({"item": f"{slug}/{name}", "case": case["id"], "cast": agents.format_cast({role: cast[role]}), "verdict": verdict, "expect": case["expect"], "match": outcome == case["expect"] if outcome else None, "keywords": matched, "keyword_status": "a confirmar" if matched else "", "cost": costs.get(f"{slug}/{name}")})
        if notes.strip() and header.get("next") == "human" and not header.get("closed"):
            close = cli.parser().parse_args(["close", f"{slug}/{name}", "--reason", "done"])
            with contextlib.redirect_stdout(sys.stderr):
                cli.cmd_close(close)
    if args.json:
        cli.emit_json({"schema": 1, "results": rows})
    else:
        print("CASO\tCAST\tVEREDICTO\tCOINCIDE\tPALABRAS (a confirmar)\tCOSTO")
        for row in rows:
            cost = usage.cost_text(row["cost"]) if row["cost"] else "sin datos"
            print(f"{row['case']}\t{row['cast']}\t{row['verdict'] or 'pendiente'}\t{row['match']}\t{', '.join(row['keywords'])}\t{cost}")
    return 0
