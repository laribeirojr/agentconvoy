"""Hands a task to an agent: a new worktree, a terminal opened in it and the text already sent."""

from __future__ import annotations

import re
import shlex
import unicodedata
from pathlib import Path

from .config import PROJECT_DIR, Agent
from .hooks import HOOK_FILES, IGNORED, MARKER
from .i18n import t
from .machine import Machine
from .state import ACTIVE, IDLE, OPENING

# The task goes on the agent's command line, and tmux refuses commands over 16 KB.
MAX_TEXT_BYTES = 6000
WORKTREES = f"{PROJECT_DIR}/worktrees"
BRANCH_PREFIX = "task/"

# Runs on the agent's machine. Prints the chosen name and the folder the agent opens in.
CREATE = f"""
git rev-parse --git-dir >/dev/null || exit 1
git rev-parse --verify -q 'HEAD^{{commit}}' >/dev/null || {{ echo "$2" >&2; exit 1; }}
mkdir -p {WORKTREES} || exit 1
for line in {" ".join(IGNORED)}; do
  grep -qxF "$line" {PROJECT_DIR}/.gitignore 2>/dev/null || echo "$line" >> {PROJECT_DIR}/.gitignore
done
name=$1 n=1
while [ -e "{WORKTREES}/$name" ] || git show-ref -q --verify "refs/heads/{BRANCH_PREFIX}$name"; do
  n=$((n + 1)); name=$1-$n
done
git worktree add -q -b "{BRANCH_PREFIX}$name" "{WORKTREES}/$name" HEAD >&2 || exit 1
folder=$(pwd -P)/{WORKTREES}/$name/$(git rev-parse --show-prefix)
# The project may be a folder of the repository that is not committed yet.
mkdir -p "$folder"
# In a worktree, Codex only uses the main project's hooks if a .codex folder exists.
[ ! -f .codex/hooks.json ] || mkdir -p "$folder/.codex"
# Antigravity reads its hooks from the folder it opens in, which is new.
[ ! -f .agents/hooks.json ] || [ -e "$folder/.agents/hooks.json" ] || {{
  mkdir -p "$folder/.agents" && cp .agents/hooks.json "$folder/.agents/hooks.json"
}}
printf '%s\\n%s\\n' "$name" "${{folder%/}}"
"""
UNDO = f'git worktree remove --force "{WORKTREES}/$1" && git branch -q -D "{BRANCH_PREFIX}$1"'


class NotSent(Exception):
    """The task did not reach the agent; the message says why."""


def validate_text(text: str) -> str:
    text = text.strip()
    if not text:
        raise ValueError(t("Write what needs to be done."))
    if "\0" in text:
        raise ValueError(t("The text has a character the terminal does not accept."))
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise ValueError(t("Text too long. Save it in a file in the project and mention its path here."))
    return text


def title(text: str) -> str:
    """The first line of the task, as shown in the plan."""
    line = " ".join(text.strip().splitlines()[0].split())
    return line if len(line) <= 80 else line[:79] + "…"


def slug(text: str) -> str:
    """A short name for the folder and branch, from the first words of the task."""
    plain = unicodedata.normalize("NFKD", title(text)).encode("ascii", "ignore").decode().lower()
    name = ""
    for word in re.findall(r"[a-z0-9]+", plain):
        if len(name) + len(word) > 30:
            break
        name = f"{name}-{word}" if name else word
    return name or "task"


def program(agent: Agent) -> str:
    return shlex.split(agent.command)[0]


def command_with_task(agent: Agent, text: str) -> str:
    """The command that opens the agent interactively, with its first message already sent."""
    # After "--", text that starts with a hyphen is not mistaken for an option.
    flag = {"claude": "-- ", "codex": "-- ", "agy": "--prompt-interactive "}.get(Path(program(agent)).name, "")
    return f"{agent.command} {flag}{shlex.quote(text)}"


def reports_status(machine: Machine, agent: Agent) -> bool:
    """Whether the hooks that connect this CLI to the dashboard are installed in the project."""
    path = HOOK_FILES.get(Path(program(agent)).name)
    return bool(path) and machine.run("grep", "-qF", MARKER, path, cwd=machine.project).returncode == 0


def send(machine: Machine, agent: Agent, text: str, label: str) -> tuple[str, bool]:
    """Return (branch created, whether the agent reports its status). May take a few seconds."""
    no_commits = t("the repository has no commits yet")
    r = machine.run("sh", "-c", CREATE, "sh", slug(text), no_commits, cwd=machine.project, timeout=300)
    if r.returncode:
        raise NotSent(t("Could not create the worktree: {reason}", reason=r.stderr.strip() or t("git failed")))
    name, folder = r.stdout.splitlines()[-2:]
    reports = reports_status(machine, agent)
    # Logged before opening, so it never overwrites the agent's own first event.
    machine.log({
        "type": "agent", "agent": agent.id, "worktree": f"{WORKTREES}/{name}",
        **({"status": ACTIVE, "action": t("opening"), "reason": OPENING} if reports else {"status": IDLE}),
    })
    error = machine.ensure_session(machine.session_name(agent.id), command_with_task(agent, text), folder, label, agent.id)
    if error:
        machine.run("sh", "-c", UNDO, "sh", name, cwd=machine.project)
        machine.log({"type": "agent", "agent": agent.id, "status": IDLE, "worktree": ""})
        raise NotSent(error)
    branch = f"{BRANCH_PREFIX}{name}"
    machine.log({"type": "activity", "agent": agent.id, "text": t("received the task in {branch}", branch=branch)})
    return branch, reports
