"""Dialogs opened on top of the dashboard. Every button can be clicked or reached by a key."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

from rich.syntax import Syntax
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Static, TextArea

from .. import notify
from ..config import MAX_NAME_LENGTH, validate_name
from ..dispatch import validate_text
from ..i18n import t
from ..state import ACTIVE, DONE, FAILED, PENDING, Step
from .widgets import BRIGHT, DIM, GREEN, RED, STEP_ICONS, YELLOW, Clickable, Seat


class DiffScreen(ModalScreen[None]):
    BINDINGS = [("escape,d,q", "dismiss")]

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self.title_, self.text = title, text

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog large") as dialog:
            dialog.border_title = self.title_
            yield Static(Syntax(self.text, "diff", theme="ansi_dark", word_wrap=True))
        yield Clickable(t("Close (Esc)"), "screen.dismiss", classes="button outside")


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [("y", "dismiss(True)"), ("n,escape", "dismiss(False)")]

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as dialog:
            dialog.border_title = t("Confirm")
            yield Static(self.question, markup=False)
            with Horizontal(classes="buttons"):
                yield Clickable(t("Yes (y)"), "screen.dismiss(True)", classes="button danger")
                yield Clickable(t("No (n)"), "screen.dismiss(False)", classes="button")


class StepScreen(ModalScreen[str]):
    """Details of a plan step, with buttons to change its status by hand."""

    OPTIONS = [("1", DONE), ("2", ACTIVE), ("3", PENDING), ("4", FAILED)]
    BINDINGS = [("escape", "dismiss('')")] + [(key, f"dismiss('{status}')") for key, status in OPTIONS]

    def __init__(self, step: Step, owner: str) -> None:
        super().__init__()
        self.step, self.owner = step, owner

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as dialog:
            dialog.border_title = t(self.step.stage)
            yield Static(f"{t(self.step.title)}\n{self.owner} · {t(self.step.status)}", markup=False)
            yield Static(t("Mark as:"), classes="label")
            with Horizontal(classes="buttons"):
                for key, status in self.OPTIONS:
                    text = f"{STEP_ICONS[status][0]} {t(status)} ({key})"
                    yield Clickable(text, f"screen.dismiss('{status}')", classes="button")
            yield Clickable(t("Close (Esc)"), "screen.dismiss('')", classes="button")


class TaskText(TextArea):
    """A multi-line field where Enter sends, as in the agent CLIs themselves."""

    BINDINGS = [
        Binding("enter", "screen.send", priority=True),
        Binding("shift+enter,ctrl+j", "newline", priority=True),
    ]

    def action_newline(self) -> None:
        self.insert("\n")


@dataclass(frozen=True)
class TaskRequest:
    text: str
    seat: Seat | None  # None: note only


class NewTaskScreen(ModalScreen[TaskRequest | None]):
    """Write the task and choose who receives it, and on which machine."""

    BINDINGS = [
        Binding("escape", "dismiss", priority=True),
        Binding("tab", "next_agent", priority=True),
        Binding("shift+tab", "next_machine", priority=True),
        Binding("ctrl+n", "note", priority=True),
    ]

    def __init__(self, seats: list[Seat], index: int, agent_count: int, text: str = "", error: str = "") -> None:
        super().__init__()
        self.text, self.error = text, error
        self.seats, self.agent_count = seats, agent_count
        self.machine, self.agent = divmod(index, agent_count)

    @property
    def seat(self) -> Seat:
        return self.seats[self.machine * self.agent_count + self.agent]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as dialog:
            dialog.border_title = t("New task")
            yield TaskText(self.text, id="task-text")
            with Horizontal(id="destination"):
                with VerticalScroll(can_focus=False) as agents:
                    agents.border_title = t("Agent (Tab)")
                    for i in range(self.agent_count):
                        yield Clickable(action=f"screen.agent({i})", classes="row agent-option")
                with VerticalScroll(can_focus=False) as machines:
                    machines.border_title = t("Machine (Shift+Tab)")
                    for i in range(len(self.seats) // self.agent_count):
                        yield Clickable(action=f"screen.machine({i})", classes="row machine-option")
            yield Static(id="hint", markup=False)
            with Horizontal(classes="buttons"):
                yield Clickable(t("Send (Enter)"), "screen.send", classes="button primary")
                yield Clickable(t("Note only (Ctrl+N)"), "screen.note", classes="button")
                yield Clickable(t("Cancel (Esc)"), "screen.dismiss", classes="button")

    def on_mount(self) -> None:
        field = self.query_one(TaskText)
        field.focus()
        field.move_cursor(field.document.end)
        self.draw()
        if self.error:
            self._hint(self.error, refused=True)

    def draw(self) -> None:
        def dot(chosen: bool) -> tuple[str, str]:
            return ("● ", GREEN) if chosen else ("○ ", DIM)

        for i, item in enumerate(self.query(".agent-option").results(Clickable)):
            agent = self.seats[i].agent
            item.update(Text.assemble(dot(i == self.agent), (agent.name, agent.color)))
        for i, item in enumerate(self.query(".machine-option").results(Clickable)):
            seat = self.seats[i * self.agent_count + self.agent]
            if seat.machine.error:
                note = (t("unreachable"), RED)
            elif seat.session in seat.machine.open_sessions:
                note = (t("already has a terminal open"), YELLOW)
            else:
                note = (t("free"), DIM)
            item.update(Text.assemble(dot(i == self.machine), (seat.machine.name, BRIGHT), "  ", note))
        self._hint(t(
            "{agent} opens on {machine}, in a new worktree from the latest commit.",
            agent=self.seat.agent.name, machine=self.seat.machine.name,
        ))

    def _hint(self, text: str, refused: bool = False) -> None:
        hint = self.query_one("#hint", Static)
        hint.update(text)
        hint.set_class(refused, "refused")

    def action_agent(self, index: int) -> None:
        self.agent = index
        self.draw()

    def action_machine(self, index: int) -> None:
        self.machine = index
        self.draw()

    def action_next_agent(self) -> None:
        self.action_agent((self.agent + 1) % self.agent_count)

    def action_next_machine(self) -> None:
        self.action_machine((self.machine + 1) % (len(self.seats) // self.agent_count))

    def _finish(self, seat: Seat | None) -> None:
        try:
            self.dismiss(TaskRequest(validate_text(self.query_one(TaskText).text), seat))
        except ValueError as error:
            self._hint(str(error), refused=True)

    def action_send(self) -> None:
        self._finish(self.seat)

    def action_note(self) -> None:
        self._finish(None)


class NotificationsScreen(ModalScreen[notify.Settings | None]):
    """Turn notifications on and off and test that they arrive."""

    BINDINGS = [
        Binding("escape", "dismiss", priority=True),
        Binding("ctrl+o", "desktop", priority=True),
        Binding("ctrl+l", "phone", priority=True),
        Binding("ctrl+t", "test", priority=True),
        Binding("enter", "save", priority=True),
    ]

    def __init__(self, settings: notify.Settings, title: str) -> None:
        super().__init__()
        self.settings, self.title_ = settings, title

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as dialog:
            dialog.border_title = t("Notifications")
            yield Static(t("When an agent waits for you, finishes or fails, notify me:"), markup=False)
            yield Clickable(action="screen.desktop", id="on-desktop", classes="row spaced")
            yield Clickable(action="screen.phone", id="on-phone", classes="row")
            with Vertical(id="ntfy"):
                yield Static(t(
                    "1. Install the free ntfy app on your phone.\n"
                    "2. In it, tap + and subscribe to the topic, which is the end of this address:"
                ), markup=False)
                yield Input(self.settings.url or notify.new_topic_url())
                yield Static(t(
                    "The notice goes through the ntfy server with the names of the agent, machine and "
                    "project, without the task's text. Anyone who knows the topic can read it."
                ), classes="label", markup=False)
            yield Static(id="hint", markup=False)
            with Horizontal(classes="buttons"):
                yield Clickable(t("Save (Enter)"), "screen.save", classes="button primary")
                yield Clickable(t("Test (Ctrl+T)"), "screen.test", classes="button")
                yield Clickable(t("Cancel (Esc)"), "screen.dismiss", classes="button")

    def on_mount(self) -> None:
        self.draw()

    def draw(self) -> None:
        for id_, on, name in (
            ("#on-desktop", self.settings.desktop, t("On this computer (Ctrl+O)")),
            ("#on-phone", self.settings.phone, t("On the phone, through ntfy (Ctrl+L)")),
        ):
            box = ("[✓] ", GREEN) if on else ("[ ] ", DIM)
            self.query_one(id_, Clickable).update(Text.assemble(box, (name, BRIGHT)))
        self.query_one("#ntfy").display = self.settings.phone

    def _hint(self, text: str, refused: bool = False) -> None:
        hint = self.query_one("#hint", Static)
        hint.update(text)
        hint.set_class(refused, "refused")

    def action_desktop(self) -> None:
        self.settings = replace(self.settings, desktop=not self.settings.desktop)
        self.draw()

    def action_phone(self) -> None:
        self.settings = replace(self.settings, phone=not self.settings.phone)
        self.draw()

    def _check(self) -> bool:
        if self.settings.phone:
            try:
                url = notify.validate_url(self.query_one(Input).value)
            except ValueError as error:
                self._hint(str(error), refused=True)
                return False
            self.settings = notify.with_url(self.settings, url)
        return True

    def action_save(self) -> None:
        if self._check():
            self.dismiss(self.settings)

    @work(exclusive=True)
    async def action_test(self) -> None:
        if not self._check():
            return
        if not (self.settings.desktop or self.settings.phone):
            self._hint(t("Turn on at least one kind of notification to test."), refused=True)
            return
        self._hint(t("Sending…"))
        text = t("Test: notifications are working")
        failures = await asyncio.to_thread(notify.deliver, self.settings, notify.Notice(self.title_, text, text, False))
        self._hint("\n".join(failures) or t("Sent. If it did not arrive, check the device's notification settings."),
                   bool(failures))


class RenameScreen(ModalScreen[str]):
    """Rename the project, explaining right away why a name is refused."""

    BINDINGS = [("escape", "dismiss('')")]

    def __init__(self, name: str) -> None:
        super().__init__()
        self.current = name

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as dialog:
            dialog.border_title = t("Project name")
            yield Input(self.current, max_length=MAX_NAME_LENGTH)
            yield Static(t("One word, up to {limit} characters.", limit=MAX_NAME_LENGTH), id="hint", markup=False)
            with Horizontal(classes="buttons"):
                yield Clickable(t("Save (Enter)"), "screen.save", classes="button")
                yield Clickable(t("Cancel (Esc)"), "screen.dismiss('')", classes="button")

    def on_input_submitted(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        try:
            self.dismiss(validate_name(self.query_one(Input).value))
        except ValueError as error:
            hint = self.query_one("#hint", Static)
            hint.update(str(error))
            hint.add_class("refused")
