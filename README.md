# Pantheon

**Turn-based coordination between coding agents and a human, on any
repository on your machine.**

[English](README.md) · [Español](README.es.md)

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS-lightgrey)

Pantheon is a shared work board for teams of AI agents (Claude Code, Gentle
Shell, opencode, Codex, Antigravity, or any tool that can run a shell
command) and the person who directs them. Every change or plan is an item
with an explicit flow of roles: one agent implements, another reviews the
code, another verifies the behavior, and the human keeps the final word.

Agents never talk to each other directly. They post their work on the item,
and Pantheon decides, from the flow and the verdict, who acts next. The rules
(turns, rounds, approvals, cross-model review) are enforced by the tool, not
by each agent's good will.

## Why Pantheon

Working with several coding agents at once has three recurring problems:

- **Scattered context.** Each session only knows its own conversation.
  Handing work from one session to another means copying context by hand,
  and that context gets noisy.
- **Weak self-review.** A session that wrote the code tends to approve it.
  A review is more useful when it comes from a session that does not share
  the coder's conversation and runs a different model.
- **Different models, different strengths.** Some models are better at
  writing code, others at finding problems. Using them together needs a
  clear protocol.

Pantheon gives each session only what its turn needs (the item, the commit,
the previous findings and its role contract), forces cross-model review, and
leaves every decision that matters to the human.

## Contents

- [Why Pantheon](#why-pantheon)
- [Features](#features)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Concepts](#concepts)
- [Dispatch](#dispatch)
- [Elios](#elios)
- [Command reference](#command-reference)
- [Configuration](#configuration)
- [Design](#design)
- [Project structure](#project-structure)
- [Development](#development)
- [Roadmap](#roadmap)

## Features

- **Agent-agnostic.** Any tool that runs shell commands can take part, and
  every turn is signed with the agent, the session and the model.
- **Assigned roles, not fixed ones.** The same agent can be the coder on one
  item and the reviewer on another. When it joins, it receives its role
  contract.
- **Declarative flows.** `coder → reviewer → qa → human` by default,
  configurable per item. Verdicts move the turn.
- **Mandatory cross-model review.** The reviewer and QA must run a different
  model from the coder's.
- **Human control.** Plan approval, round limits, detection of repeated
  findings and explicit escalation.
- **Headless launch.** After human approval, Pantheon launches the right
  agent in the item's worktree and resumes its conversation in each round.
- **Continuous watch.** Elios, an optional service, launches approved turns,
  recovers crashed or stuck agents, and notifies the human.
- **Plans with dependencies.** A plan is split into steps, one per MR or PR,
  with validated dependencies. A step does not open until what it needs is
  done.
- **Multi-repository.** One board per repository, shared by all its
  worktrees, plus views across every repository.
- **No dependencies.** Python standard library only. Data is plain readable
  text, with atomic writes and per-repository locking.

## How it works

```mermaid
flowchart LR
    C[coder] -- commit --> R[reviewer]
    R -- APPROVED --> Q[qa]
    Q -- PASSED --> H((human))
    R -- CHANGES_REQUESTED --> C
    Q -- FAILED --> C
    R -- NEEDS_DECISION --> H
    Q -- NEEDS_DECISION --> H
```

1. The human opens an item and assigns roles to agents.
2. Each agent enters with `join`, receives its contract and claims the item
   when it is its turn.
3. The agent posts its work with `post`. The flow picks the next role, and
   the agent waits with `wait` or `inbox` without active polling.
4. The cycle ends with the human, who merges or redirects.

## Installation

Requirements: Python 3.11 or later, git, and a Unix-like system.

```bash
git clone https://github.com/CharlyFernando/pantheon ~/.agents/skills/pantheon
```

Add the command to your shell (bash or zsh):

```bash
pantheon() { python3 -I "$HOME/.agents/skills/pantheon/pantheon.py" "$@"; }
```

So your agents can discover the skill, link the directory into each agent's
skills folder:

```bash
ln -s ~/.agents/skills/pantheon ~/.claude/skills/pantheon
```

## Quick start

```bash
cd ~/code/myrepo

# Open an item. Branch and worktree are taken from the current directory.
pantheon init TASK-42 --title "Fix session refresh"

# The coder joins, implements and posts the commit.
pantheon join TASK-42 --role coder --agent claude --model claude-opus-5-5
pantheon post TASK-42 --session s-1a2b3c --commit 9f3c2e1 --file note.md

# The reviewer, on another model, reviews the diff.
pantheon join TASK-42 --role reviewer --agent gentle --model deepseek-v4-pro
pantheon post TASK-42 --session s-4d5e6f --verdict APPROVED -m "No findings."

# Status across all repositories.
pantheon list --all
```

## Concepts

### Items

An item is a unit of work: a change (`change`) or a plan (`plan`). It is
stored as a Markdown file with a metadata header and an append-only history
of turns.

| Field | Description |
|---|---|
| `item`, `repo`, `kind`, `title` | Item identity |
| `flow` | Roles that act, in order |
| `turn`, `next`, `round`, `max_rounds` | Current turn, role that must act, and review rounds |
| `holder` | Session working on the item right now |
| `branch`, `worktree`, `commit` | Where the code lives and the commit under review |
| `coder_model` | The coder's model, used by the cross-model review rule |
| `forge`, `mr` | `gitlab` or `github`, and MR or PR number |
| `verdict`, `findings`, `reason` | Last verdict, findings and escalation reason |
| `plan`, `step`, `needs` | Plan the step belongs to, and its dependencies |
| `steps`, `plan_version`, `approved_version` | In a plan: steps, current version and approved version |
| `created`, `updated` | Timestamps |

### Sessions

A session is an agent playing a role. It is created with `join`, signs every
turn as `role@agent [session]` and stays alive with a heartbeat. While a live
session holds an item, no other session can post on it. If it stops
responding, the item is released.

### Roles

| Role | Responsibility | Verdicts |
|---|---|---|
| `human` | Approves, decides, merges and runs external changes | All |
| `orchestrator` | Watches the board and proposes actions | None; leaves notes |
| `planner` | Writes plans | None |
| `coder` | Implements | None |
| `reviewer` | Reviews code | `APPROVED`, `CHANGES_REQUESTED`, `NEEDS_DECISION` |
| `qa` | Verifies behavior | `PASSED`, `FAILED`, `NEEDS_DECISION` |

Each role's full contract is in [`roles/`](roles) (in Spanish).

### Flows

| Verdict | Next turn |
|---|---|
| none, `APPROVED`, `PASSED` | Next role in the flow; at the end, the human |
| `CHANGES_REQUESTED`, `FAILED` | The producer (coder or planner), in a new round |
| `NEEDS_DECISION` | The human |

An agent can only leave the flow to escalate to the human. The human can
give the turn to any role. When the round limit is reached, or when a review
repeats the previous one's findings, the turn goes to the human.

### Plans

A plan describes a large change in three sections: **Goal**, **Decisions**
and **Steps**. Each step declares its dependencies:

```markdown
## Steps

1. **Data model.** Tables and migrations. Depends on: nothing.
2. **API.** Read and write endpoints. Depends on: 1.
3. **UI.** Forms and validation. Depends on: 2.
```

Pantheon validates the dependencies (they exist, no cycles), requires human
approval of the plan, and opens each step as its own item only when the
steps it needs are done.

```bash
pantheon ready PLAN-AUTH
```

```
STEP  TITLE       NEEDS  ITEM    STATE    DETAIL
1     Data model         AUTH-1  done
2     API         1      AUTH-2  active   next reviewer
3     UI          2              blocked  needs 2
```

## Dispatch

The human approves an item together with its cast: which agent and which
model plays each role. From then on, Pantheon launches the agent whose turn
it is, headless, in the item's worktree.

```bash
pantheon init TASK-42 --new-worktree --base origin/main
pantheon approve TASK-42 \
    --cast coder=claude:claude-opus-5-5 \
    --cast reviewer=gentle:deepseek/deepseek-v4-pro \
    --cast qa=opencode:openai/gpt-5 \
    --dispatch
pantheon dispatch TASK-42      # next turn; --dry-run prints the command
pantheon revoke TASK-42        # withdraws the approval
```

- The approval covers every round of the item. Each new item needs its own.
- In each round the agent resumes its own conversation, if its CLI supports
  it, and keeps the context of earlier rounds.
- Each agent's output is kept in `~/.local/share/pantheon/logs/`.
- Agents with their own interface (such as an IDE) are not launched:
  Pantheon prints the `join` command to join manually.

### Per-role permissions

`dispatch` generates the permissions for each launch from
`lib/pantheon/permissions.py`, whichever agent plays the role: everyone can
run their role's Pantheon commands, read-only git, and read files; the coder
can also edit, `git add` and `git commit`; nobody pushes, uses `gh` or
`glab`, or reads `.env`. For Claude, `<home>/agents/<session>.json` is
written and passed in `{settings}`; it is deleted when the session closes.
For Codex, the coder runs in `danger-full-access` (with `workspace-write` it
could not write to `.git`) and the other roles run in `workspace-write` with
Pantheon's home (boards and sessions). These permissions protect against
mistakes, not against a malicious agent: every agent runs as the same user.

Each agent runs in its own process group with stdin closed. When the process
exits, the session ends as `finished` (it posted) or `died`. A retry of the
same turn is flagged in the prompt, separately from a new round.

## Elios

Elios checks every board every few seconds and does the mechanical work:

- Launches the agent whose turn it is on every approved, free item, **once
  per turn and approval**.
- Keeps the session of a headless agent alive while it holds the item and
  its process is running, even during a long turn.
- Closes an agent's session when its process ends (`finished` or `died`) and
  records its tokens in the same pass.
- If an attempt ends without posting, it leaves a report on the item (last
  log lines, `git status --short`, duration and cause) and relaunches it
  **once**, resuming the conversation if the agent saved it. If the second
  attempt also fails, the turn goes to the human.
- An attempt that exceeds `[sessions] max_turn_minutes` (60) is stopped:
  SIGTERM to the group, SIGKILL after 10 s, and only when no process of the
  group is left does the session become `died` and the item free.
- A launch that could not save its pid leaves a marker; Elios stops whatever
  is left of the group, clears the marker and relaunches, with no human
  command.
- If an attempt exits with a balance, quota or usage-limit message, Elios
  marks that agent unavailable in `<home>/agents-state.json`, notifies, and
  hands the turn to the human without spending the retry. Nothing is
  launched to a marked agent: its turns wait with a single notice. Elios
  tests it (a one-word prompt, no tools) at the reset time or every
  `[elios] recheck_minutes` (30), and also re-enables it if another of its
  sessions finishes well. The patterns live in `agents.py`, based on
  documented messages rather than ones captured from a real account.
- Every action leaves an `alert` note ("X failed because Y; I decided Z;
  continuing") and a desktop notification; `pantheon alerts` lists them.
- Notifies when a turn goes to the human, when an agent must join manually
  (and, in `notify_only`, when it is an agent's turn), and when a step of an
  approved plan becomes ready. On startup it does not notify about what was
  already pending.
- An unreadable `elios.json` stops Elios (exit code 5) instead of falling
  back to a first start. Each approval has its own id (`approval`).

Elios never approves, posts or opens items. On its first run it records the
turns and steps already pending without notifying about them, but it **does
launch approved turns**. Check them first:

```bash
pantheon elios --dry-run       # what it would launch now, without changing anything
```

If approved turns in a repository are taken by interactive sessions, add it
to `[elios] notify_only`: Elios watches it and notifies, but does not launch
agents there.

To install it as a systemd user service:

```bash
pantheon elios --install       # once: writes the unit with your PATH and enables it
journalctl --user -u pantheon-elios -f
```

The unit carries the `PATH` of the shell that installs it, so the service can
find the agents' executables.

Stopping or restarting the service does not stop agents already launched. To
keep an item from launching more turns, use `pantheon revoke ITEM`. Only one
Elios can run per data directory; a second one exits with code 4.

## Command reference

| Command | Description |
|---|---|
| `init ITEM` | Opens an item (`--kind plan` for a plan, `--flow`, `--plan`/`--step`) |
| `plan PLAN --file F` | Writes or revises a plan's text |
| `post ITEM` | Posts a turn (`--commit`, `--verdict`, `--findings`) |
| `note ITEM` | Adds a note without using the turn |
| `wait ITEM` | Blocks until it is your turn |
| `inbox` | Blocks until any item needs the role |
| `show ITEM` | Shows an item with its history |
| `list` | Item status (`--all` for every repository) |
| `ready [PLAN]` | Status of each plan's steps |
| `approve ITEM` | Approves the item for dispatch with its cast (`--cast`, `--dispatch`) |
| `dispatch ITEM` | Launches the agent for the current turn (`--dry-run`) |
| `revoke ITEM` | Withdraws the approval |
| `elios` | Watches the boards (`--once`, `--interval`, `--dry-run`, `--install`) |
| `alerts [ITEM]` | Lists Elios's `alert` notes |
| `join [ITEM]` | Starts a session with a role, an agent and a model |
| `claim` / `release ITEM` | Claims or releases an item |
| `heartbeat` / `leave SESSION` | Keeps a session alive or closes it |
| `sessions` | Active and expired sessions |
| `role ROLE` | Shows a role's contract |
| `authorship` | Looks for agent attribution in a text or commit (`--file`, `-m`, `--commit`) |
| `repos` | Repositories with a board |

An item is referenced as `ITEM` inside its repository or as `repo/ITEM` from
anywhere. `pantheon <command> --help` documents every option.

## Configuration

Optional file at `~/.config/pantheon/config.toml`:

```toml
# Host of the origin remote and its forge. github.com and gitlab.com are detected automatically.
[forges]
"git.example.org" = "gitlab"

# Time without a heartbeat after which a session is considered expired.
[sessions]
lease_minutes = 30
# An attempt that runs longer than this is stopped and relaunched once.
max_turn_minutes = 60

# Where `init --new-worktree` creates each item's worktree.
[worktrees]
path = "~/code/{repo}-worktrees/{item}"

# Default agent for each role in the cast.
[defaults.cast]
planner = "claude"
coder = "claude"

# How an agent is launched and resumed. Placeholders: {prompt} {session} {model}
# {skill} {settings} {sandbox} {board} {writable}. Without `resume`, it is derived
# from `launch` (in Codex, --sandbox and --add-dir become `-c`); `resume = []` means
# it cannot be resumed. {settings} also carries the empty attribution.
[agents.claude]
launch = ["claude", "-p", "--session-id", "{session}", "--settings", "{settings}", "--model", "{model}", "{prompt}"]

[agents.codex]
enabled = false
# This agent's own CODEX_HOME.
# codex_home = "~/.codex-coder"

# Stable Pantheon path given to launched agents.
[pantheon]
# command = "python3 -I ~/.agents/skills/pantheon/pantheon.py"

# Check commands each role may run in a repo (Claude Code rules).
[permissions.alpha]
allow = ["Bash(make test *)"]

[elios]
interval_seconds = 5
# How often (minutes) to test an out-of-balance agent whose notice gave no reset time.
recheck_minutes = 30
# Notification command. Placeholders: {title} {body}. An empty list disables it.
notify = ["notify-send", "-a", "Pantheon", "{title}", "{body}"]
# Repositories where Elios watches and notifies, but does not launch agents.
notify_only = []
```

Pantheon ships definitions for `claude`, `gentle`, `opencode`, `codex` and
`antigravity`; any other agent is added with its own `[agents.<name>]`
section.

| Environment variable | Use |
|---|---|
| `PANTHEON_HOME` | Data directory (default `~/.local/share/pantheon`) |
| `PANTHEON_CONFIG` | Configuration file |
| `PANTHEON_SESSION` | Default session for `post`, `wait`, `inbox`, etc. |

## Design

- **State is text.** Each item is a readable, auditable Markdown file. There
  is no database and no server.
- **Safe writes.** Every write is atomic (temporary file plus `rename`) and
  serialized with a per-repository lock. A reader never sees half a turn.
- **Minimal metadata.** Every header field is read by some component; none
  exists just in case.
- **The human decides.** The tool never approves plans, merges or changes
  external systems; those actions go back to the human.
- **No agent attribution.** Commits, MRs, PRs and documentation carry no
  agent signatures. The rule is part of every contract, and `post --commit`
  rejects an agent's commits that contain known signatures.
- **Wait without polling.** `wait` and `inbox` are meant to run in the
  background and wake the agent when it is its turn.

## Project structure

```
pantheon/
├── pantheon.py          Entry point
├── SKILL.md             Operating guide for agents
├── PLAN.md              Development plan
├── lib/pantheon/
│   ├── store.py         Paths, repository identity, format and writes
│   ├── board.py         Turn, flow and verdict rules
│   ├── sessions.py      Sessions, heartbeat and expiry
│   ├── plans.py         Plan steps and their dependencies
│   ├── agents.py        Agent definitions and per-role cast
│   ├── authorship.py    Agent attribution detection
│   ├── dispatch.py      Agent launch and resume
│   ├── elios.py         Watching, automatic launch and notifications
│   └── cli.py           Command-line interface
├── roles/               Contract for each role
├── rules/               Rules shared by every agent
├── systemd/             Elios user service
└── tests/               Test suite
```

## Development

```bash
python3 -I tests/run.py
```

The suite creates temporary git repositories and runs the real CLI, without
touching the user's data.

## Roadmap

- [x] Per-repository board, turns, rounds and plans
- [x] Sessions, role contracts and per-turn identity
- [x] Roles, flows and cross-model review
- [x] Dependencies between plan steps
- [x] Dispatch: per-role agent cast and headless launch after human approval
- [x] Elios: service that launches approved turns, recovers failed agents and sends notifications
- [ ] Global status view with MR or PR state (GitLab and GitHub) and archiving
- [ ] Automatic installation into each agent's skills folder
- [ ] Cross-platform support: any Linux distribution, macOS and Windows
