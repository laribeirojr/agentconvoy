"""A machine where agents run: terminals (one tmux session per agent), git and events.

``Machine`` holds what is true for any machine and is itself the machine where the
dashboard is open. ``remote.RemoteMachine`` only changes how commands are run and how
events are read.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shlex
import subprocess
import threading
from pathlib import Path

from .config import PROJECT_DIR
from .events import EventReader, append_event, events_file
from .i18n import t
from .state import ERROR, State

# If the agent exits with an error, its message stays on screen and the dashboard is told.
AFTER_AGENT_EXITS = """
s=$?
if [ $s -ne 0 ] && [ $s -ne 130 ]; then
  @@log@@
  printf '\\n%s ' @@message@@
  read -r _
fi
"""


class Unreachable(Exception):
    """The machine did not answer; the message says why."""


def parse_worktrees(porcelain: str) -> list[tuple[str, str]]:
    """(branch, folder) of each worktree in the output of ``git worktree list --porcelain``."""
    found = []
    for block in porcelain.split("\n\n"):
        lines = block.strip().splitlines()
        if not lines:
            continue
        branch = next((x[7:].removeprefix("refs/heads/") for x in lines if x.startswith("branch ")), "")
        folder = lines[0].removeprefix("worktree ")
        found.append((branch or posixpath.basename(folder), folder))
    return found


class Machine:
    is_remote = False
    error = ""  # why the machine is unreachable; empty when all is well

    def __init__(self, project: str, events_path: Path | None = None, name: str = "local") -> None:
        self.name, self.project = name, project
        self.state, self.ignored = State(), 0
        self.open_sessions: set[str] = set()
        self.worktrees: list[tuple[str, str]] = []
        self.before_pause: dict[str, tuple[str, str]] = {}
        self.events_path = events_path or events_file(Path(project))
        self.reader = EventReader(self.events_path)
        self.notifier_reader = EventReader(self.events_path)
        self.wake_up = threading.Event()  # asks for an immediate poll
        self.tmux_conf = str(Path(__file__).with_name("tmux.conf"))

    # ---- what a remote machine overrides ----

    def run(self, *args: str, cwd: str = "", timeout: float = 0) -> subprocess.CompletedProcess[str]:
        """Run a command. The timeout only applies to remote machines, where links can hang."""
        try:
            return subprocess.run(args, cwd=cwd or None, capture_output=True, text=True, errors="replace")
        except FileNotFoundError:
            return subprocess.CompletedProcess(args, 127, "", t("{program} is not installed", program=args[0]))

    def poll(self) -> None:
        """Refresh open sessions and worktrees. Slow: never call it from the UI thread."""
        self.open_sessions = self.list_sessions()
        self.worktrees = parse_worktrees(self.run("git", "worktree", "list", "--porcelain", cwd=self.project).stdout)

    def read_new(self) -> tuple[list[dict], bool]:
        return self.reader.read_new()

    def read_new_for_notifier(self) -> tuple[list[dict], bool]:
        """The same events as ``read_new``, read separately because notifications keep their own pace."""
        return self.notifier_reader.read_new()

    @property
    def invalid(self) -> int:
        return self.reader.invalid

    def log(self, event: dict) -> None:
        append_event(self.events_path, event)

    def agent_command(self, command: str) -> str:
        return command

    def attach(self, session: str) -> None:
        """Show the agent's terminal until the user goes back to the dashboard or the agent exits."""
        # Without TMUX in the environment this also works when the dashboard runs inside tmux.
        environment = {k: v for k, v in os.environ.items() if k != "TMUX"}
        subprocess.run([*self.tmux, "attach-session", "-t", f"={session}"], env=environment)

    def close(self) -> None:
        pass

    # ---- shared by every machine ----

    @property
    def tmux(self) -> tuple[str, ...]:
        # A tmux server of our own, so the user's ~/.tmux.conf and sessions are untouched.
        return ("tmux", "-u", "-L", "agentconvoy", "-f", self.tmux_conf)

    def refresh(self) -> bool:
        """Apply new events; return True if any arrived."""
        events, restarted = self.read_new()
        if restarted:
            self.state, self.ignored = State(), 0
        for event in events:
            self.ignored += not self.state.apply(event)
        return bool(events)

    def has(self, program: str) -> bool:
        return self.run("sh", "-c", 'command -v "$1"', "sh", program).returncode == 0

    def session_name(self, agent: str) -> str:
        # The hash keeps two projects whose folders share a name from sharing a session.
        slug = re.sub(r"[^A-Za-z0-9_-]", "-", posixpath.basename(self.project)) or "project"
        return f"agentconvoy-{slug}-{hashlib.sha1(self.project.encode()).hexdigest()[:6]}-{agent}"

    def list_sessions(self) -> set[str]:
        return set(self.run(*self.tmux, "list-sessions", "-F", "#{session_name}").stdout.splitlines())

    def agent_folder(self, agent: str) -> str:
        """The worktree the agent reported, if it exists; otherwise the project folder."""
        worktree = self.state.agent(agent).worktree
        folder = posixpath.normpath(posixpath.join(self.project, worktree))
        return folder if worktree and self.run("test", "-d", folder).returncode == 0 else self.project

    def ensure_session(self, session: str, command: str, folder: str, label: str = "", agent: str = "") -> str:
        """Create the session unless it exists. Returns an error message, or ''."""
        if session in self.list_sessions():
            self._set_label(session, label)
            return ""
        # The shell stays as the agent's parent: tmux undoes a SIGSTOP sent to the pane's
        # main process by itself, so pausing has to act on the child. Running sh explicitly
        # also avoids the user's login shell, which may be fish.
        message = shlex.quote(t("The agent exited with an error ({code}). Press Enter to close this terminal.", code="$s"))
        # The exit code is filled in by the shell, so "$s" must stay outside the quotes.
        message = message.replace("$s", "'\"$s\"'")
        after = AFTER_AGENT_EXITS.replace("@@log@@", self._log_failure(agent) if agent else ":")
        script = f"{self.agent_command(command)}\n{after.replace('@@message@@', message)}"
        r = self.run(*self.tmux, "new-session", "-d", "-s", session, "-c", folder, "sh", "-c", script)
        if r.returncode:
            return r.stderr.strip() or t("tmux did not open the session")
        self._set_label(session, label)
        return ""

    def _log_failure(self, agent: str) -> str:
        """A shell line that logs the agent's failed exit: the terminal itself notices it."""
        event = json.dumps(
            {"ts": "@ts@", "type": "agent", "agent": agent, "status": ERROR,
             "action": t("the agent exited (code {code})", code="@s@")},
            ensure_ascii=False,
        )
        folder = shlex.quote(posixpath.join(self.project, PROJECT_DIR))
        return (
            f"(umask 077; mkdir -p {folder}; printf '%s\\n' {shlex.quote(event)}"
            f' | sed "s/@ts@/$(date +%Y-%m-%dT%H:%M:%S%z)/; s/@s@/$s/" >> {folder}/events.jsonl)'
        )

    def _set_label(self, session: str, label: str) -> None:
        """Fixed text in the terminal's bottom bar."""
        for option, value in (("@agent", label), ("@back", t("Back to dashboard"))):
            self.run(*self.tmux, "set-option", "-t", f"={session}:", option, value.replace("#", "##"))

    def kill(self, session: str) -> bool:
        self.signal(session, "CONT")  # a frozen process does not react to being killed
        return self.run(*self.tmux, "kill-session", "-t", f"={session}").returncode == 0

    def signal(self, session: str, signal: str) -> bool:
        """Send the signal to the agent and everything it started. False if there was nothing."""
        panes = self.run(*self.tmux, "list-panes", "-s", "-t", f"={session}", "-F", "#{pane_pid}")
        pending = panes.stdout.split()
        if not pending:
            return False
        children: dict[str, list[str]] = {}
        for line in self.run("ps", "-A", "-o", "pid=,ppid=").stdout.splitlines():
            pid, ppid = line.split()
            children.setdefault(ppid, []).append(pid)
        targets: list[str] = []
        while pending:
            found = children.get(pending.pop(0), [])
            pending += found
            targets += found
        if targets:
            self.run("kill", f"-{signal}", *targets)
        return bool(targets)

    def diff(self, folder: str) -> str:
        """Uncommitted changes, plus the list of new files."""
        if self.run("git", "rev-parse", "--git-dir", cwd=folder).returncode:
            return t("{folder} is not a git repository.", folder=folder)
        # A repository without commits has no HEAD to compare with.
        has_head = self.run("git", "rev-parse", "--verify", "HEAD", cwd=folder).returncode == 0
        text = self.run("git", "diff", *(["HEAD"] if has_head else ["--cached"]), cwd=folder).stdout
        new = self.run("git", "ls-files", "--others", "--exclude-standard", cwd=folder).stdout.split("\n")
        listing = "".join(t("# new file: {name}", name=n) + "\n" for n in new if n)
        return (listing + text) or t("No pending changes.")


def run_in_foreground(command: str, folder: str) -> None:
    """Without tmux, the agent takes over the screen until it exits."""
    subprocess.run(shlex.split(command), cwd=folder)
