"""Open a change request after the final successful verdict."""

import json
import re
import shlex
import subprocess

from . import authorship


class Failed(Exception):
    """A forge operation failed and needs human attention."""


def run(cwd, command):
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Failed(f"{error}\n! {shlex.join(command)}") from error
    if done.returncode:
        raise Failed(f"{(done.stderr or done.stdout).strip()}\n! {shlex.join(command)}")
    return done.stdout.strip()


def open_request(slug, item, header, history):
    cwd = header.get('worktree', '')
    branch = header.get('branch', '')
    forge = header.get('forge', '')
    if forge not in ('github', 'gitlab') or not cwd or not branch:
        raise Failed(f"forge, worktree o rama desconocidos para {slug}/{item}\n! pantheon show {slug}/{item} --brief")
    tool = 'gh' if forge == 'github' else 'glab'
    kind = 'pr' if forge == 'github' else 'mr'
    listing = ([tool, kind, 'list', '--head', branch, '--state', 'open', '--json', 'number,url']
               if forge == 'github' else
               [tool, kind, 'list', '--source-branch', branch, '--opened', '--output', 'json'])
    raw = run(cwd, listing)
    try:
        found = json.loads(raw)
        if not isinstance(found, list):
            raise ValueError('se esperaba una lista')
        if found:
            first = found[0]
            return str(first['number'] if forge == 'github' else first['iid']), first['url' if forge == 'github' else 'web_url']
    except (ValueError, KeyError, TypeError, IndexError) as error:
        raise Failed(f"respuesta inválida: {error}\n! {shlex.join(listing)}") from error
    if not run(cwd, ['git', 'ls-remote', '--heads', 'origin', f'refs/heads/{branch}']):
        run(cwd, ['git', 'push', 'origin', branch])
    remote_head = run(cwd, ['git', 'ls-remote', '--symref', 'origin', 'HEAD'])
    match = re.search(r'(?m)^ref: refs/heads/(.+)\s+HEAD$', remote_head)
    if not match:
        raise Failed('no se pudo determinar la rama base\n! git ls-remote --symref origin HEAD')
    base = match.group(1)
    note = re.search(r'(?ms)^## note · human · [^\n]*\n\n(.*?)(?=^## (?:turn \d+ ·|note ·)|\Z)', history)
    paragraphs = re.split(r'\n\s*\n', note.group(1)) if note else []
    summary = next((p.strip() for p in paragraphs if p.strip() and not p.lstrip().startswith('#')), header['title'])
    summary = re.sub(r'file://[^\s`)\]>,;]*|(?<![\w:/])~?/(?:[^\s`)\]>,;]+)', '[ruta local]', summary, flags=re.IGNORECASE)[:500]
    body = (f"Resumen:\n{summary}\n\nReviewer: {header.get('reviewer_verdict') or 'no aplica'}\n"
            f"QA: {header.get('qa_verdict') or 'no aplica'}\n\nÍtem: {slug}/{item}")
    command = ([tool, kind, 'create', '--head', branch, '--base', base, '--title', header['title'], '--body', body]
               if forge == 'github' else
               [tool, kind, 'create', '--source-branch', branch, '--target-branch', base,
                '--title', header['title'], '--description', body, '--yes'])
    if authorship.find(header['title'] + '\n\n' + body):
        raise Failed(f"la descripción contiene atribución a agentes\n! {shlex.join(command)}")
    output = run(cwd, command).splitlines()
    url = output[-1] if output else ''
    match = re.search(r'/(?:pull|merge_requests)/(\d+)(?:[/?#]|$)', url)
    if not match:
        raise Failed(f"respuesta inválida: {url}\n! {shlex.join(listing)}")
    return match.group(1), url
