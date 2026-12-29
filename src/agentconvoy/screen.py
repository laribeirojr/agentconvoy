"""Reads an agent's terminal to learn what its hooks cannot tell.

Antigravity CLI (agy) has hooks for its work, but none for the moments it stops and waits
for the user: a permission dialog (run a command, create or edit a file), a question, or
asking whether to trust a folder. Those only exist on screen, so every couple of seconds
the dashboard reads the bottom of the agent's tmux terminal and logs what it sees as
ordinary events. Without hooks installed, the screen is the only source and also tells
when the agent is working or done.

The texts come from agy's own dialogs as reported by other tools that read its screen;
they are English because agy only speaks English.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import dispatch
from .config import Agent
from .i18n import mark, t
from .machine import Machine
from .state import ACTIVE, ERROR, FINISHED, IDLE, PAUSED, WAITING

# ``reason`` of the events logged here, so that only they are undone from here.
SCREEN = "screen"
# Dialogs live at the bottom of the screen; older text above could mislead.
BOTTOM_LINES = 14
# A status other than waiting must be seen this many times in a row (polls are ~2 s apart):
# the screen redraws and may look idle for an instant in the middle of the work.
STEADY = 2
HOOKS_RECHECK = 60  # seconds between checks of whether the hooks are installed
LOGGED_MEMORY = 10  # seconds an event logged from here counts as still on its way

YOUR_PERMISSION, YOUR_ANSWER = mark("your permission"), mark("your answer")
CONFIRMATION = mark("a confirmation in the terminal")


@dataclass(frozen=True)
class Rule:
    status: str
    what: str  # for waiting: what the agent waits for
    all_of: tuple[str, ...]  # regular expressions that must all be on screen


# In order: the first rule that matches wins.
RULES: dict[str, list[Rule]] = {
    "agy": [
        Rule(WAITING, YOUR_ANSWER, (r"enter\W+select", r"esc\W+skip")),
        Rule(WAITING, CONFIRMATION, (r"\btrust\b.{0,40}\b(folder|workspace|directory|project)",)),
        Rule(WAITING, YOUR_PERMISSION, (r"requesting permission for",)),
        Rule(WAITING, YOUR_PERMISSION, (r"run this command\?",)),
        Rule(WAITING, YOUR_PERMISSION, (r"allow (creation of|access to) this file\?",)),
        Rule(WAITING, YOUR_PERMISSION, (r"accept this file edit\?",)),
        # Any other dialog: a list to navigate with a way to cancel.
        Rule(WAITING, YOUR_PERMISSION, (r"\bnavigate\b", r"esc to cancel")),
        Rule(ACTIVE, "", (r"esc to (cancel|interrupt)",)),
    ],
}


def bottom(text: str, lines: int = BOTTOM_LINES) -> str:
    """The last non-empty lines of the screen, in lower case, with spaces collapsed."""
    kept = [" ".join(x.split()) for x in text.splitlines() if x.strip()]
    return "\n".join(kept[-lines:]).lower()


def read_screen(program: str, text: str) -> tuple[str, str]:
    """(status, what it waits for) according to what the terminal shows."""
    screen = bottom(text)
    for rule in RULES.get(program, []):
        if all(re.search(pattern, screen) for pattern in rule.all_of):
            return rule.status, rule.what
    return IDLE, ""


def capture(machine: Machine, session: str) -> str | None:
    """The text currently on the session's screen, or None if it is gone."""
    r = machine.run(*machine.tmux, "capture-pane", "-p", "-t", f"={session}:")
    return r.stdout if r.returncode == 0 else None


@dataclass
class Seen:
    status: str = ""
    what: str = ""
    times: int = 0
    # The last status and action logged from here, until the dashboard shows it (it takes
    # a poll to come back) or a while has passed. Keeps the same event from being repeated.
    logged: tuple[str, str] = ("", "")
    logged_at: float = 0.0


class ScreenReader:
    """Turns what the terminals of CLIs without a waiting hook show into events."""

    def __init__(self, agents: list[Agent]) -> None:
        self.agents = [a for a in agents if Path(dispatch.program(a)).name in RULES]
        self.seen: dict[tuple[int, str], Seen] = {}
        self.hooks: dict[tuple[int, str], tuple[bool, float]] = {}

    def has_hooks(self, machine: Machine, agent: Agent) -> bool:
        key = (id(machine), agent.id)
        found, when = self.hooks.get(key, (False, 0.0))
        if time.monotonic() - when > HOOKS_RECHECK:
            found = dispatch.reports_status(machine, agent)
            self.hooks[key] = (found, time.monotonic())
        return found

    def check(self, machine: Machine) -> None:
        """Read each terminal that may be waiting. Slow: never call it from the UI thread."""
        for agent in self.agents:
            key = (id(machine), agent.id)
            session = machine.session_name(agent.id)
            current = machine.state.agent(agent.id)
            if session not in machine.open_sessions or current.status in (PAUSED, ERROR):
                self.seen.pop(key, None)
                continue
            hooks = self.has_hooks(machine, agent)
            # With hooks, a dialog can only appear while the agent works (or is opening).
            if hooks and current.status not in (ACTIVE, WAITING):
                self.seen.pop(key, None)
                continue
            text = capture(machine, session)
            if text is None:
                continue
            for event in self.update(key, agent.id, Path(dispatch.program(agent)).name, text, current, hooks):
                machine.log(event)

    def update(self, key: tuple[int, str], agent: str, program: str, text: str, current, hooks: bool) -> list[dict]:
        """The events for what the screen shows now, given the agent's current state."""
        status, what = read_screen(program, text)
        seen = self.seen.setdefault(key, Seen())
        seen.times = seen.times + 1 if (seen.status, seen.what) == (status, what) else 1
        seen.status, seen.what = status, what
        now_showing = (current.status, current.action)
        if now_showing == seen.logged or time.monotonic() - seen.logged_at > LOGGED_MEMORY:
            seen.logged = ("", "")

        def log(value: str, action: str, reason: str = "") -> list[dict]:
            if (value, action) in (now_showing, seen.logged):
                return []
            seen.logged, seen.logged_at = (value, action), time.monotonic()
            event = {"type": "agent", "agent": agent, "status": value, "action": action}
            return [{**event, "reason": reason} if reason else event]

        if status == WAITING:
            if current.status == WAITING and current.reason != SCREEN:
                return []  # the hooks already said it, with more detail
            events = log(WAITING, t(what), SCREEN)
            if events:
                events.append({"type": "activity", "agent": agent,
                               "text": t("is waiting for {what}", what=t(what))})
            return events
        if seen.times < STEADY:
            return []
        if current.status == WAITING and current.reason == SCREEN:
            # The user answered. With hooks the agent goes on with what it was doing.
            if status == ACTIVE:
                before_status, before_action = current.before_waiting
                return log(ACTIVE, before_action if before_status == ACTIVE and before_action else t("working"))
            return log(IDLE, "") if hooks else log(IDLE, t("finished"), FINISHED)
        if hooks:
            return []
        # Without hooks the screen is all there is.
        if status == ACTIVE and current.status != ACTIVE:
            return log(ACTIVE, t("working"))
        if status == IDLE and current.status == ACTIVE:
            return log(IDLE, t("finished"), FINISHED)
        return []

