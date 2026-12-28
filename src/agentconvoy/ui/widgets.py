"""Colors, small formatting helpers and the clickable building blocks of the screen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from rich.table import Table
from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.widgets import Static

from ..config import Agent
from ..i18n import mark
from ..machine import Machine
from ..state import ACTIVE, DONE, ERROR, FAILED, IDLE, PAUSED, PENDING, WAITING, AgentState

GREEN, RED, YELLOW, DIM, BRIGHT = "#6fd08c", "#f07178", "#e6c35c", "#7d8799", "#e6e9ef"
PLACE = "#a9b3c4"  # machine names: easier to spot than secondary text
OPEN = mark("open")  # idle, but with a terminal opened by the dashboard

STEP_ICONS = {DONE: ("✓", GREEN), ACTIVE: ("▶", BRIGHT), PENDING: ("○", DIM), FAILED: ("✗", RED)}
STATUS_ICONS = {
    ACTIVE: ("●", GREEN),
    WAITING: ("○", YELLOW),
    PAUSED: ("‖", YELLOW),
    ERROR: ("✗", RED),
    IDLE: ("○", DIM),
    OPEN: ("●", DIM),
}


def duration(start: datetime | None, end: datetime) -> str:
    if start is None:
        return ""
    s = max(0, int((end - start).total_seconds()))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02}s"
    return f"{s // 3600}h{s % 3600 // 60:02}m"


def thousands(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def bar(fraction: float, width: int, color: str) -> Text:
    filled = round(max(0.0, min(1.0, fraction)) * width)
    return Text.assemble(("━" * filled, color), ("━" * (width - filled), "#2c3444"))


def row(*cells: Text | str, widths: tuple[int | None, ...]) -> Table:
    """One line with fixed columns; the column with width None takes the rest and is cut with '…'."""
    table = Table.grid(expand=True, padding=(0, 1, 0, 0))
    for i, width in enumerate(widths):
        table.add_column(
            width=width,
            ratio=1 if width is None else None,
            no_wrap=True,
            overflow="ellipsis",
            justify="right" if i and i == len(widths) - 1 else "left",
        )
    table.add_row(*cells)
    return table


@dataclass(frozen=True)
class Seat:
    """One agent on one machine: what is picked in the left column."""

    machine: Machine
    agent: Agent

    @property
    def data(self) -> AgentState:
        return self.machine.state.agent(self.agent.id)

    @property
    def session(self) -> str:
        return self.machine.session_name(self.agent.id)

    @property
    def status(self) -> str:
        if self.data.status == IDLE and self.session in self.machine.open_sessions:
            return OPEN
        return self.data.status


class Clickable(Static):
    """An area that runs a dashboard (or dialog) action when clicked."""

    def __init__(self, content: Text | str = "", action: str = "", double: str = "", **kw) -> None:
        super().__init__(content, markup=False, **kw)
        self.action, self.double = action, double

    async def on_click(self, event: events.Click) -> None:
        event.stop()
        if self.action:
            await self.run_action(self.action)
        if self.double and event.chain == 2:
            await self.run_action(self.double)


class AgentCard(Clickable):
    """An agent in the left column. A double click opens its terminal."""

    def __init__(self, index: int, **kw) -> None:
        super().__init__(action=f"app.select({index})", double="app.open_terminal", **kw)
        self.index = index


class Rows(Vertical):
    """A list of clickable lines, reused on every screen refresh."""

    def show(self, items: list[tuple[Text | Table, str]], empty: str) -> None:
        items = items or [(Text(empty, DIM), "")]
        current = list(self.query(Clickable))
        for item in current[len(items):]:
            item.remove()
        for i, (content, action) in enumerate(items):
            if i < len(current):
                current[i].update(content)
                current[i].action = action
            else:
                current.append(Clickable(content, action))
                self.mount(current[i])
            current[i].set_class(bool(action), "row")
