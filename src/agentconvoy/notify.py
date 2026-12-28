"""Notifications on the computer and the phone when an agent waits for you, finishes or fails.

This runs in the threads that poll the machines, not in the UI, so notifications keep
going out while the user is inside an agent's terminal with the dashboard suspended.
"""

from __future__ import annotations

import json
import platform
import queue
import re
import secrets
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from .config import Agent
from .events import now
from .i18n import t, user_config_dir
from .machine import Machine
from .state import ACTIVE, ERROR, FINISHED, IDLE, OPENING, WAITING, State

NTFY_SERVER = "https://ntfy.sh"
# Without any sign from the agent in this time, it must be stuck on a startup question
# ("trust this folder?", "review the hooks") asked before its hooks start working.
STARTUP_TIMEOUT = 25


@dataclass(frozen=True)
class Settings:
    """The user's choices. Kept outside the project, because the topic works as a password."""

    desktop: bool = True
    phone: bool = False
    url: str = ""  # https://server/topic
    token: str = ""  # only for protected topics


@dataclass(frozen=True)
class Notice:
    title: str
    text: str
    summary: str  # what goes to the phone: it passes through a third-party server, so no details
    urgent: bool


def settings_file() -> Path:
    return user_config_dir() / "notifications.json"


def load_settings() -> Settings:
    path = settings_file()
    if not path.exists():
        return Settings()
    try:
        return Settings(**json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, TypeError) as error:
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=error)) from error


def save_settings(settings: Settings) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("notifications.json.tmp")
    temporary.touch(mode=0o600)
    temporary.write_text(json.dumps(asdict(settings), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def new_topic_url() -> str:
    """Anyone who knows the topic can read the notifications, so it is random."""
    return f"{NTFY_SERVER}/agentconvoy-{secrets.token_hex(8)}"


def validate_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not re.fullmatch(r"https?://[^/\s?#@]+/[\w-]{1,64}", url, re.ASCII):
        raise ValueError(t("Use an address such as https://ntfy.sh/topic-name"))
    return url


def with_url(settings: Settings, url: str) -> Settings:
    """Change the address; the token does not follow a change of server."""
    same_server = urlsplit(url)[:2] == urlsplit(settings.url)[:2]
    return replace(settings, url=url, token=settings.token if same_server else "")


def notify_desktop(notice: Notice) -> str:
    """Return why it failed, or ''."""
    if platform.system() == "Darwin":
        script = "display notification (item 2 of argv) with title (item 1 of argv)"
        command = ["osascript", "-e", "on run argv", "-e", script, "-e", "end run", notice.title, notice.text]
    elif shutil.which("notify-send"):
        # The body accepts markup, so the agent's text must be escaped.
        text = notice.text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        urgency = "critical" if notice.urgent else "normal"
        command = ["notify-send", "-a", "AgentConvoy", "-u", urgency, "--", notice.title, text]
    else:
        return t("notify-send is not installed (package libnotify-bin or libnotify)")
    try:
        r = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    return (r.stderr.strip() or t("the system refused the notification")) if r.returncode else ""


def notify_phone(settings: Settings, notice: Notice) -> str:
    """Publish to ntfy. Return why it failed, or ''."""
    server, _, topic = settings.url.rpartition("/")
    body = {"topic": topic, "title": notice.title, "message": notice.summary, "priority": 4 if notice.urgent else 3}
    headers = {"Content-Type": "application/json"}
    if settings.token:
        headers["Authorization"] = f"Bearer {settings.token}"
    request = urllib.request.Request(server, json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=10):
            return ""
    except urllib.error.HTTPError as error:
        return t("ntfy answered {code} {reason}", code=error.code, reason=error.reason)
    except (OSError, ValueError) as error:
        return str(getattr(error, "reason", "") or error)


def deliver(settings: Settings, notice: Notice) -> list[str]:
    """Send through every channel that is on and return the failures."""
    failures = []
    if settings.desktop and (error := notify_desktop(notice)):
        failures.append(t("Computer: {error}", error=error))
    if settings.phone and (error := notify_phone(settings, notice)):
        failures.append(t("Phone: {error}", error=error))
    return failures


class Watcher:
    """Compares each machine's state before and after new events and raises notices."""

    def __init__(self, agents: list[Agent], machines: list[Machine], project: Callable[[], str],
                 settings: Settings, silent: bool = False) -> None:
        self.names = {a.id: a.name for a in agents}
        self.project, self.settings, self.silent = project, settings, silent
        self.started = now()  # anything earlier is history and raises no notice
        self.states = {id(m): State() for m in machines}
        self.on_screen: queue.SimpleQueue[Notice] = queue.SimpleQueue()
        self.failures: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.reported: set[str] = set()

    def check(self, machine: Machine) -> None:
        events, restarted = machine.read_new_for_notifier()
        if restarted:
            self.states[id(machine)] = State()
        state = self.states[id(machine)]
        new = []
        for event in events:
            if event["ts"] < self.started:
                state.apply(event)
            else:
                new.append(event)
        # Only the outcome of all of them matters: an agent already back at work waits for nobody.
        before = {i: (a.status, a.action, a.since) for i, a in state.agents.items()}
        for event in new:
            state.apply(event)
        for id_, agent in state.agents.items():
            if (agent.status, agent.action, agent.since) != before.get(id_):
                if notice := self._notice(machine, id_, agent.status, agent.action, agent.reason):
                    self._publish(notice)
            stuck = (
                (agent.status, agent.reason) == (ACTIVE, OPENING) and agent.since and agent.since >= self.started
                and (now() - agent.since).total_seconds() > STARTUP_TIMEOUT
            )
            if stuck:
                machine.log({
                    "type": "agent", "agent": id_, "status": WAITING, "action": t("a confirmation in the terminal"),
                })

    def _notice(self, machine: Machine, id_: str, status: str, action: str, reason: str) -> Notice | None:
        title = t("{agent} on {machine} · {project}", agent=self.names.get(id_, id_), machine=machine.name,
                  project=self.project())
        if status == WAITING:
            return Notice(title, t("Waiting for {what}", what=action or t("you")), t("Waiting for you"), True)
        if status == ERROR:
            text = t("Stopped with an error: {action}", action=action) if action else t("Stopped with an error")
            return Notice(title, text, t("Stopped with an error"), True)
        if status == IDLE and reason == FINISHED:
            return Notice(title, action[:1].upper() + action[1:], t("Finished"), False)
        return None

    def _publish(self, notice: Notice) -> None:
        self.on_screen.put(notice)
        if not self.silent:
            # In another thread: a slow server must not delay polling the machine.
            threading.Thread(target=self._deliver, args=(notice,), daemon=True).start()

    def _deliver(self, notice: Notice) -> None:
        for failure in deliver(self.settings, notice):
            if failure not in self.reported:  # the same problem is reported only once
                self.reported.add(failure)
                self.failures.put(failure)
