"""Find agent attribution in commits and in text meant for the forge.

Only signatures count: a trailer that credits an agent, a "Generated with"
line, a session link trailer, or an agent as author or committer. A signature
names a concrete identity: an agent name or an agent mailbox, never a whole
vendor domain, so a person writing from `@openai.com` stays a person. Human
co-authors and plain mentions of a product are fine. Nothing is rewritten:
the caller reports the lines and their author fixes them.
"""

import os
import re

from . import store

AGENT = (
    r"(?:claude(?:[ -](?:code|opus|sonnet|haiku|fable)\b[^<]*)?"
    r"|anthropic|(?:openai )?codex(?: cli)?|openai|chatgpt|gpt(?:-[\w.]+)?"
    r"|(?:github )?copilot|gemini(?: cli| code assist)?|(?:google )?antigravity"
    r"|opencode|gentle[ -]shell|cursor(?: agent)?|deepseek[\w .-]*)"
)
AGENT_MAILBOX = (
    r"(?:(?:noreply|no-reply|bot|agent)(?:\+[\w.+-]+)?@(?:anthropic|openai)\.com"
    r"|cursoragent@cursor\.com"
    r"|(?:\d+\+)?copilot(?:\[bot\])?@users\.noreply\.github\.com)"
)
WHOLE_IDENTITY = rf"(?:{AGENT}\s*(?:<[^>]*>)?\s*$|[^<]*<{AGENT_MAILBOX}>|{AGENT_MAILBOX}\s*$)"
SIGNATURES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"^\s*(?:co-authored|assisted|generated|signed-off)-by:\s*{WHOLE_IDENTITY}",
        r"^\s*assisted-by:\s*[\w.-]+/(?:claude|gpt|gemini|deepseek|codex)[\w.-]*\s*$",
        rf"^\W*(?:(?:generated|created|written|made) (?:with|by|using)|(?:generado|creado|escrito|hecho) (?:con|por))\s+\[?{AGENT}\]?(?:\([^)]*\))?\W*$",
        r"^\s*claude-session:\s*\S",
    )
)
AUTHOR = re.compile(rf"^{WHOLE_IDENTITY}", re.IGNORECASE)


def find(text):
    """The lines of `text` that sign for an agent."""
    return [line.strip() for line in text.splitlines() if any(p.search(line) for p in SIGNATURES)]


def commits_to_check(cwd, commit, branch=""):
    """`commit` and the commits that only its branch has, or [] when git does not know it.

    Neither the local branch nor its pushed copy counts as another branch, so
    pushing does not hide a commit. History shared with any other branch is
    left alone.
    """
    sha = store.git(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}")
    if not sha:
        return []
    own = ""
    if branch:
        others = (f"--exclude={branch}", "--branches", f"--exclude=*/{branch}", "--remotes")
        own = store.git(cwd, "rev-list", sha, "--not", *others)
    return list(dict.fromkeys([sha] + (own or "").split()))


def check_commit(cwd, commit, branch=""):
    """[(short sha, offending line)] for `commit` and the rest of its branch."""
    if not cwd or not os.path.isdir(cwd):
        cwd = None
    found = []
    for sha in commits_to_check(cwd, commit, branch):
        shown = store.git(cwd, "show", "-s", "--format=%an <%ae>%n%cn <%ce>%n%B", sha) or ""
        author, _, rest = shown.partition("\n")
        committer, _, message = rest.partition("\n")
        lines = [f"author: {author}"] if AUTHOR.search(author) else []
        if AUTHOR.search(committer):
            lines.append(f"committer: {committer}")
        found += [(sha[:10], line) for line in lines + find(message)]
    return found
