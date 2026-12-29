"""The dashboard: three columns of agents, work in progress and costs."""

from __future__ import annotations

import asyncio
import heapq
import shlex
import socket
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import Static

from .. import dispatch, notify
from ..config import DEFAULT_PLAN, load_agents, project_name, save_project_name
from ..demo import Demo
from ..events import now
from ..i18n import LANGUAGES, current_language, save_language, set_language, t
from ..machine import Machine, Unreachable, run_in_foreground
from ..remote import load_machines
from ..screen import ScreenReader
from ..state import ACTIVE, DONE, ERROR, IDLE, PAUSED, PENDING, WAITING, State
from .screens import ConfirmScreen, DiffScreen, NewTaskScreen, NotificationsScreen, RenameScreen, StepScreen, TaskRequest
from .widgets import (
    BRIGHT,
    DIM,
    GREEN,
    PLACE,
    RED,
    STATUS_ICONS,
    STEP_ICONS,
    YELLOW,
    AgentCard,
    Clickable,
    Rows,
    Seat,
    bar,
    duration,
    row,
    thousands,
)


class Dashboard(App[None]):
    CSS_PATH = "style.tcss"
    TITLE = "AgentConvoy"
    ENABLE_COMMAND_PALETTE = False
    # On narrow screens the right column goes first, then the left one.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (76, "-medium"), (112, "-wide")]
    # (key shown, label, action). Labels are translated when drawn.
    BUTTONS = [
        ("↵", "Terminal", "open_terminal"), ("d", "Diff", "diff"), ("p", "Pause", "pause"),
        ("^C", "Stop", "stop"), ("n", "New", "new_task"), ("a", "Alerts", "notifications"),
        ("l", "Language", "language"), ("q", "Quit", "quit"),
    ]
    BINDINGS = [
        Binding("up,k", "move(-1)"),
        Binding("down,j", "move(1)"),
        Binding("enter", "open_terminal"),
        Binding("d", "diff"),
        Binding("p", "pause"),
        Binding("n", "new_task"),
        Binding("a", "notifications"),
        Binding("l", "language"),
        Binding("r", "rename"),
        Binding("ctrl+c", "stop", priority=True),
        Binding("q", "quit"),
    ]
    # Actions that must not run underneath an open dialog.
    DASHBOARD_ACTIONS = {
        "move", "open_terminal", "diff", "pause", "new_task", "stop", "select", "step", "diff_worktree",
        "member", "machine", "rename", "notifications", "language",
    }

    def __init__(self, project: Path, demo_folder: Path | None = None) -> None:
        super().__init__()
        self.project = project
        self.project_name = "shop" if demo_folder else project_name(project)
        self.agents = load_agents(project)
        self.by_id = {a.id: a for a in self.agents}
        self.demo = Demo(demo_folder) if demo_folder else None
        # The task and plan are those of the machine the dashboard runs on, the first one.
        if self.demo:
            self.machines = self.demo.machines
        else:
            local = Machine(str(project), name=socket.gethostname().partition(".")[0] or "local")
            self.machines = [local, *load_machines(project)]
        self.local = self.machines[0]
        self.many = len(self.machines) > 1
        self.seats = [Seat(m, a) for m in self.machines for a in self.agents]
        self.watcher = notify.Watcher(
            self.agents, self.machines, lambda: self.project_name, notify.load_settings(), silent=bool(self.demo)
        )
        # Antigravity has no hook for its dialogs; its terminal shows them.
        self.screens = ScreenReader(self.agents)
        self.selected = 0
        self.closing = threading.Event()
        self.busy = asyncio.Lock()

    def compose(self) -> ComposeResult:
        with Horizontal(id="columns"):
            with VerticalScroll(id="left", can_focus=False):
                for i, seat in enumerate(self.seats):
                    if self.many and seat.agent is self.agents[0]:
                        n = self.machines.index(seat.machine)
                        yield Clickable(action=f"app.machine({n})", classes="machine", id=f"machine{n}")
                    yield AgentCard(i, classes="card compact" if self.many else "card")
                yield Clickable(action="app.new_task", id="new", classes="spaced" if self.many else "")
                yield Rows(id="worktrees")
            with Vertical(id="center"):
                with Horizontal(id="top"):
                    yield Clickable(action="app.rename", id="project")
                    yield Static(id="task")
                yield Static(id="stages")
                yield Rows(id="now", classes="box")
                yield Rows(id="plan", classes="box")
                with VerticalScroll(id="activity", classes="box", can_focus=False):
                    yield Static(id="lines")
            with Vertical(id="right"):
                with Vertical(id="team", classes="box"):
                    for i in range(len(self.agents)):
                        yield Clickable(action=f"app.member({i})", double="app.open_terminal", classes="member")
                yield Static(id="tests", classes="box")
                yield Static(id="cost", classes="box")
        with Horizontal(id="footer"):
            for _, _, action in self.BUTTONS:
                yield Clickable(action=f"app.{action}", classes="button footer-button")

    def on_mount(self) -> None:
        self.write_labels()
        self.refresh_state()
        self.set_interval(0.5, self.refresh_state)
        for machine in self.machines:
            self.follow(machine)

    def write_labels(self) -> None:
        """Text that only changes with the language."""
        titles = {
            "left": t("Sessions"), "worktrees": t("Worktrees"), "now": t("Now"), "plan": t("Task plan"),
            "activity": t("Activity"), "team": t("Agents"), "tests": t("Tests"), "cost": t("Cost today"),
        }
        for id_, title in titles.items():
            self.query_one(f"#{id_}").border_title = title
        self.query_one("#new", Clickable).update(t("+ new task"))
        for button, (key, label, _) in zip(self.query(".footer-button").results(Clickable), self.BUTTONS):
            if label == "Language":
                label = current_language().split("-")[0].upper()
            button.update(Text.assemble((t(label), "bold"), (f" {key}", DIM)))

    def on_unmount(self) -> None:
        self.closing.set()
        for machine in self.machines:
            machine.wake_up.set()
            machine.close()

    # ---- data ----

    @work(thread=True, group="machines")
    def follow(self, machine: Machine) -> None:
        """Poll the machine until the dashboard closes, backing off while it does not answer."""
        delay = 2.0
        while not self.closing.is_set():
            try:
                machine.poll()
                if not self.demo:
                    self.screens.check(machine)
                self.watcher.check(machine)
                delay = 2.0
            except Unreachable:
                delay = min(delay * 2, 30)
            machine.wake_up.wait(delay)
            if not self.closing.is_set():
                machine.wake_up.clear()

    def refresh_state(self) -> None:
        if self.demo:
            self.demo.advance(0.5)
        arrived = [m.refresh() for m in self.machines]
        try:
            self.draw(any(arrived))
        except NoMatches:  # the timer fired while the screen was being torn down on exit
            return
        self._show_notices()

    def _show_notices(self) -> None:
        # After a while in a terminal many may have piled up: the latest ones are enough.
        recent: deque[notify.Notice] = deque(maxlen=3)
        while not self.watcher.on_screen.empty():
            recent.append(self.watcher.on_screen.get())
        for notice in recent:
            severity = "warning" if notice.urgent else "information"
            self.notify(notice.text, title=notice.title, severity=severity, timeout=8, markup=False)
        while not self.watcher.failures.empty():
            self.notify(self.watcher.failures.get(), title=t("A notification was not delivered"),
                        severity="error", timeout=12, markup=False)

    @property
    def state(self) -> State:
        return self.local.state

    @property
    def current(self) -> Seat:
        return self.seats[self.selected]

    def _agent_name(self, id_: str, machine: str = "") -> Text:
        agent = self.by_id.get(id_)
        # First word only: "Claude Code" becomes "Claude" in lists.
        name = Text(agent.name.split()[0], agent.color) if agent else Text(id_, DIM)
        if self.many and machine:
            name.append(f" {machine}", PLACE)
        return name

    @property
    def _name_width(self) -> int:
        return 22 if self.many else 12

    # ---- drawing ----

    def draw(self, something_arrived: bool = False) -> None:
        moment, s = now(), self.state
        for card in self.query(AgentCard):
            card.set_class(card.index == self.selected, "selected")
            render = self._compact_card if self.many else self._card
            card.update(render(self.seats[card.index]))
        current = self.current
        if self.many:
            for i, machine in enumerate(self.machines):
                self.query_one(f"#machine{i}", Clickable).update(self._machine_title(machine))
            self.query_one("#team").border_title = f"{t('Agents')} · {current.machine.name}"
            self.query_one("#worktrees").border_title = f"{t('Worktrees')} · {current.machine.name}"
        for member, agent in zip(self.query(".member").results(Clickable), self.agents):
            member.set_class(agent is current.agent, "selected")
            member.update(self._member(Seat(current.machine, agent)))

        self.query_one("#worktrees", Rows).show(
            [(Text(name, no_wrap=True, overflow="ellipsis"), f"app.diff_worktree({i})")
             for i, (name, _) in enumerate(current.machine.worktrees)],
            t("none"),
        )
        self.query_one("#project", Clickable).update(self.project_name)
        self.query_one("#task", Static).update(self._task_title(moment))
        self.query_one("#stages", Static).update(self._stages())

        working = []
        for i, seat in enumerate(self.seats):
            d = seat.data
            if d.status in (ACTIVE, WAITING, ERROR):
                action = Text(d.action or t("working"), BRIGHT)
                if d.status != ACTIVE:
                    label = f"{t(d.status)}: {d.action}" if d.action else t(d.status)
                    action = Text(label, STATUS_ICONS[d.status][1])
                elapsed = Text(duration(d.since, moment), DIM)
                name = self._agent_name(seat.agent.id, seat.machine.name)
                working.append((row(name, action, elapsed, widths=(self._name_width, None, 8)), f"app.select({i})"))
        self.query_one("#now", Rows).show(working, t("No agent is working"))

        plan = self.query_one("#plan", Rows)
        plan.border_subtitle = f"{sum(p.status == DONE for p in s.plan)}/{len(s.plan)}" if s.plan else ""
        plan_width = self._name_width if any(p.machine for p in s.plan) else 12
        plan.show([
            (row(
                Text(*STEP_ICONS[p.status]), self._agent_name(p.agent, p.machine),
                Text(t(p.title), f"bold {BRIGHT}" if p.status == ACTIVE else DIM if p.status == PENDING else ""),
                Text(duration(p.started, p.ended or moment) if p.status != PENDING else "", DIM),
                widths=(1, plan_width, None, 8),
            ), f"app.step({i})") for i, p in enumerate(s.plan)
        ], t("Click + new task to begin"))

        # Each machine keeps its own lines in order; here they are merged by time.
        lines = heapq.merge(
            *([(ts, who, text, m) for ts, who, text in m.state.activity] for m in self.machines),
            key=lambda line: line[0],
        )
        rendered = [
            row(Text(f"{ts:%H:%M}", DIM), self._agent_name(who, m.name), Text(text), "", widths=(5, self._name_width, None, 1))
            for ts, who, text, m in lines
        ][-300:]
        self.query_one("#lines", Static).update(Group(*rendered) if rendered else Text(t("Nothing logged yet"), DIM))
        bad = sum(m.ignored + m.invalid for m in self.machines)
        self.query_one("#activity").border_subtitle = t("{count} events ignored", count=bad) if bad else ""
        if something_arrived:
            self.query_one("#activity").scroll_end(animate=False)

        self.query_one("#tests", Static).update(self._tests())
        self.query_one("#cost", Static).update(self._cost(moment))

    def _machine_title(self, machine: Machine) -> Text:
        color = YELLOW if getattr(machine, "connecting", False) else RED if machine.error else GREEN
        title = Text.assemble(("■ ", color), (machine.name, f"bold {BRIGHT}"), no_wrap=True, overflow="ellipsis")
        if machine.error:
            title.append(" " + (t("connecting") if color == YELLOW else t("unreachable")), DIM)
        return title

    def _compact_card(self, seat: Seat) -> Table:
        icon, color = STATUS_ICONS.get(seat.status, STATUS_ICONS[IDLE])
        if seat.machine.error:
            icon, color = "·", DIM
        context = "" if seat.data.context is None else f"{seat.data.context:.0f}%"
        name = Text.assemble((icon, color), " ", (seat.agent.name, seat.agent.color))
        return row(name, Text(context, DIM), widths=(None, 5))

    def _card(self, seat: Seat) -> Group:
        agent, data, status = seat.agent, seat.data, seat.status
        icon, color = STATUS_ICONS.get(status, STATUS_ICONS[IDLE])
        if data.context is None:
            usage = Text(t(status), DIM)
        else:
            usage = Text.assemble(bar(data.context / 100, 12, agent.color), (f" {data.context:.0f}%", DIM))
        return Group(
            Text.assemble((icon, color), " ", (agent.name, f"bold {agent.color}")),
            Text(f"  {self._short_folder(seat)}", DIM, no_wrap=True, overflow="ellipsis"),
            Text.assemble("  ", usage),
        )

    def _short_folder(self, seat: Seat) -> str:
        path = seat.data.worktree
        # Worktrees outside the project arrive as "../name", and ours are deep inside it.
        if path.startswith(("/", "..", dispatch.WORKTREES)):
            return Path(path).name
        return path or self.project_name

    def _task_title(self, moment: datetime) -> Table:
        s = self.state
        if self.demo:
            badge, color = (f" {t('DEMO PAUSED')} " if self.demo.paused else f" {t('DEMO')} "), YELLOW
        elif s.started and not s.ended:
            badge, color = f" {t('LIVE')} ", GREEN
        else:
            badge, color = "", GREEN
        elapsed = duration(s.started, s.ended or moment)
        return row(
            Text(t(s.title) if s.title else t("No open task"), f"bold {BRIGHT}"),
            Text.assemble((badge, f"bold #10141c on {color}"), (f" {elapsed}", DIM)),
            widths=(None, 24),
        )

    def _stages(self) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        for name, status in self.state.stages():
            icon, color = STEP_ICONS[status]
            if text:
                text.append(" ─ ", DIM)
            text.append(f"{icon} {t(name)}", f"bold {color}" if status == ACTIVE else color)
        return text

    def _member(self, seat: Seat) -> Group:
        agent, status = seat.agent, seat.status
        tokens = seat.data.tokens_since(self.state.started)
        icon, color = STATUS_ICONS.get(status, STATUS_ICONS[IDLE])
        return Group(
            Text(agent.name, f"bold {agent.color}"),
            Text(f"  {t(agent.role)}", DIM),
            *([Text(f"  {seat.machine.name}:{self._short_folder(seat)}", PLACE, no_wrap=True, overflow="ellipsis")]
              if self.many else []),
            row(
                Text.assemble("  ", (f"{icon} {t(status)}", color)),
                Text(f"{thousands(tokens)} tk" if tokens else "", DIM),
                widths=(None, 8),
            ),
        )

    def _tests(self) -> Text | Group:
        # The latest run on any machine counts, as long as it happened during the current task.
        start = self.state.started
        runs = [r for m in self.machines if (r := m.state.tests) and (start is None or r[0] >= start)]
        if not runs:
            return Text(t("not run yet"), DIM)
        _, passed, total = max(runs)
        color = GREEN if passed == total else YELLOW
        return Group(
            Text(t("{passed}/{total} passing", passed=passed, total=total), color),
            bar(passed / total if total else 0, 22, color),
        )

    def _cost(self, moment: datetime) -> Group:
        # With no cost reported at all show "—": zero would suggest it was free.
        values = []
        for a in self.agents:
            reported = [d for m in self.machines if (d := m.state.agent(a.id)).costs]
            values.append((a, sum(d.cost_on_day(moment) for d in reported) if reported else None))
        known = [v for _, v in values if v is not None]
        return Group(
            *(row(self._agent_name(a.id), Text("—", DIM) if v is None else f"${v:.2f}", widths=(None, 9)) for a, v in values),
            row(Text(t("Total"), "bold"), Text(f"${sum(known):.2f}" if known else "—", "bold"), widths=(None, 9)),
        )

    # ---- actions ----

    async def _on_machine(self, function, *args):
        """Run without freezing the screen; on a remote machine it may take a few seconds."""
        return await asyncio.to_thread(function, *args)

    def _report_unreachable(self, machine: Machine, error: object) -> None:
        self.notify(f"{error}", title=t("{machine}: unreachable", machine=machine.name), severity="error",
                    timeout=12, markup=False)

    def action_select(self, index: int) -> None:
        self.selected = index
        self.draw()

    def action_member(self, index: int) -> None:
        self.action_select(self.selected - self.selected % len(self.agents) + index)

    def action_move(self, step: int) -> None:
        self.action_select((self.selected + step) % len(self.seats))
        self.query(AgentCard)[self.selected].scroll_visible()

    def action_machine(self, index: int) -> None:
        """Clicking a machine's name selects it and, if it is unreachable, tries again."""
        machine = self.machines[index]
        self.action_select(index * len(self.agents))
        if machine.error:
            self._report_unreachable(machine, f"{machine.error}\n{t('Trying again…')}")
            machine.wake_up.set()

    def _label(self, seat: Seat) -> str:
        parts = [self.project_name, seat.agent.name, *([seat.machine.name] if self.many else [])]
        return " · ".join(parts)

    @work(group="actions")
    async def action_open_terminal(self) -> None:
        if self.demo:
            self.notify(t("The demo machines are fictional. Open without --demo to use the terminals."))
            return
        seat = self.current
        machine, agent = seat.machine, seat.agent
        program = shlex.split(agent.command)[0]
        async with self.busy:
            try:
                if not await self._on_machine(machine.has, program):
                    self.notify(t("The command '{program}' is not installed.", program=program),
                                title=self._label(seat), severity="error")
                    return
                folder = await self._on_machine(machine.agent_folder, agent.id)
                if not machine.is_remote and not machine.has("tmux"):
                    with self.suspend():
                        run_in_foreground(agent.command, folder)
                    return
                error = await self._on_machine(
                    machine.ensure_session, seat.session, agent.command, folder, self._label(seat), agent.id
                )
                if error:
                    self.notify(error, title="tmux", severity="error", markup=False)
                    return
                if seat.data.status == PAUSED:
                    await self._resume(seat)
            except Unreachable as error:
                self._report_unreachable(machine, error)
                return
            with self.suspend():
                machine.attach(seat.session)
        machine.wake_up.set()

    @work(group="actions")
    async def action_diff(self) -> None:
        seat = self.current
        await self._show_diff(seat.machine, self._label(seat), agent=seat.agent.id)

    @work(group="actions")
    async def action_diff_worktree(self, index: int) -> None:
        name, folder = self.current.machine.worktrees[index]
        await self._show_diff(self.current.machine, name, folder)

    async def _show_diff(self, machine: Machine, title: str, folder: str = "", agent: str = "") -> None:
        async with self.busy:
            if len(self.screen_stack) > 1:
                return
            try:
                folder = folder or await self._on_machine(machine.agent_folder, agent)
                text = await self._on_machine(machine.diff, folder)
            except Unreachable as error:
                self._report_unreachable(machine, error)
                return
            self.push_screen(DiffScreen(f"Diff · {title}", text))

    def action_step(self, index: int) -> None:
        step = self.state.plan[index]

        def mark_step(status: str | None) -> None:
            if status and status != step.status:
                self.local.log({"type": "step", "id": step.id, "status": status})
                self.refresh_state()

        self.push_screen(StepScreen(step, self._agent_name(step.agent, step.machine).plain), mark_step)

    @work(group="actions")
    async def action_pause(self) -> None:
        if self.demo:
            self.demo.paused = not self.demo.paused
            self.draw()
            return
        seat = self.current
        async with self.busy:
            try:
                if seat.data.status == PAUSED:
                    await self._resume(seat)
                elif await self._on_machine(seat.machine.signal, seat.session, "STOP"):
                    data = seat.data
                    seat.machine.before_pause[seat.agent.id] = (data.status, data.action)
                    await self._log_status(seat, PAUSED, data.action)
                else:
                    self._no_terminal(seat)
            except Unreachable as error:
                self._report_unreachable(seat.machine, error)

    async def _resume(self, seat: Seat) -> None:
        # Without the previous status, the pause came from an earlier run of the dashboard.
        status, action = seat.machine.before_pause.pop(seat.agent.id, (ACTIVE, seat.data.action))
        if not await self._on_machine(seat.machine.signal, seat.session, "CONT"):
            status, action = IDLE, ""
        await self._log_status(seat, status, action)

    async def _log_status(self, seat: Seat, status: str, action: str = "") -> None:
        event = {"type": "agent", "agent": seat.agent.id, "status": status, "action": action}
        await self._on_machine(seat.machine.log, event)
        seat.machine.wake_up.set()
        self.refresh_state()

    def _no_terminal(self, seat: Seat) -> None:
        self.notify(t("No terminal opened by the dashboard. Click Terminal to open one."), title=self._label(seat))

    @work(group="actions")
    async def action_stop(self) -> None:
        if self.demo:
            self.notify(t("There are no terminals to close in the demo."))
            return
        seat = self.current
        machine = seat.machine
        try:
            if seat.session not in await self._on_machine(machine.list_sessions):
                self._no_terminal(seat)
                return
            if len(self.screen_stack) > 1:
                return
            question = t("Close the terminal of {label}?", label=self._label(seat))
            if not await self.push_screen_wait(ConfirmScreen(question)):
                return
            async with self.busy:
                if await self._on_machine(machine.kill, seat.session):
                    machine.before_pause.pop(seat.agent.id, None)
                    await self._log_status(seat, IDLE)
                    machine.wake_up.set()
        except Unreachable as error:
            self._report_unreachable(machine, error)

    def action_rename(self) -> None:
        def save(name: str | None) -> None:
            if not name:
                return
            try:
                self.project_name = name if self.demo else save_project_name(self.project, name)
            except (OSError, SystemExit) as error:
                self.notify(f"{error}", title=t("The name was not saved"), severity="error", markup=False)
            self.draw()

        self.push_screen(RenameScreen(self.project_name), save)

    def action_new_task(self) -> None:
        self._write_task(self.selected)

    def _write_task(self, index: int, text: str = "", error: str = "") -> None:
        def done(request: TaskRequest | None) -> None:
            if request is None:
                return
            if request.seat:
                self._send(request.seat, request.text)
            elif self.demo:
                self.notify(t("Tasks noted in the demo are not kept."))
            else:
                self.local.log({"type": "task", "title": dispatch.title(request.text), "plan": DEFAULT_PLAN})
                self.refresh_state()

        self.push_screen(NewTaskScreen(self.seats, index, len(self.agents), text, error), done)

    @work(group="actions")
    async def _send(self, seat: Seat, text: str) -> None:
        machine, agent, label = seat.machine, seat.agent, self._label(seat)
        if self.demo:
            self.demo.send(machine, agent.id, text)
            self.action_select(self.seats.index(seat))
            return
        program = dispatch.program(agent)
        try:
            for needed, reason in ((program, t("is not installed")), ("tmux", t("is required to send tasks"))):
                if not await self._on_machine(machine.has, needed):
                    raise dispatch.NotSent(t("The command '{program}' {reason} on {machine}.",
                                             program=needed, reason=reason, machine=machine.name))
            if seat.session in await self._on_machine(machine.list_sessions):
                question = t(
                    "{agent} already has a terminal open on {machine}. Close it and start the new task? "
                    "The files it changed stay in its folder.", agent=agent.name, machine=machine.name,
                )
                if not await self.push_screen_wait(ConfirmScreen(question)):
                    self._write_task(self.seats.index(seat), text, t("Choose another agent or machine."))
                    return
                await self._on_machine(machine.kill, seat.session)
                machine.before_pause.pop(agent.id, None)
            self.notify(t("Preparing the worktree…"), title=label, markup=False)
            async with self.busy:
                branch, reports = await self._on_machine(dispatch.send, machine, agent, text, label)
        except (dispatch.NotSent, Unreachable) as error:
            # The dialog comes back with the text, so nothing has to be typed again.
            self._write_task(self.seats.index(seat), text, t("Not sent: {error}", error=error))
            return
        self.local.log({
            "type": "dispatch", "id": f"{machine.name}:{agent.id}:{branch}", "agent": agent.id,
            "machine": machine.name, "title": dispatch.title(text),
        })
        self.notify(t("Task sent, in the worktree {branch}.", branch=branch), title=label, markup=False)
        if not reports:
            if Path(program).name in dispatch.HOOK_FILES:
                hint = t("To see its status and get notifications, install the hooks (--install-hooks).")
            else:
                hint = t("{agent} does not report its status yet: you are only notified if it exits with an error.",
                         agent=agent.name)
            self.notify(hint, title=label, severity="warning", timeout=12, markup=False)
        machine.wake_up.set()
        self.action_select(self.seats.index(seat))
        self.refresh_state()

    def action_notifications(self) -> None:
        def save(settings: notify.Settings | None) -> None:
            if settings is None:
                return
            try:
                notify.save_settings(settings)
            except OSError as error:
                self.notify(f"{error}", title=t("The notification settings were not saved"), severity="error",
                            markup=False)
            self.watcher.settings = settings
            self.watcher.reported.clear()

        self.push_screen(NotificationsScreen(self.watcher.settings, f"AgentConvoy · {self.project_name}"), save)

    def action_language(self) -> None:
        """Switch to the next language and remember the choice."""
        codes = list(LANGUAGES)
        code = codes[(codes.index(current_language()) + 1) % len(codes)]
        set_language(code)
        try:
            save_language(code)
        except OSError as error:
            self.notify(f"{error}", severity="error", markup=False)
        self.write_labels()
        self.draw()
        self.notify(t("Interface in {language}. Texts already logged by the agents keep their language.",
                      language=LANGUAGES[code]))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # With a dialog open, the dashboard shortcuts must not act underneath it.
        return not (action in self.DASHBOARD_ACTIONS and len(self.screen_stack) > 1)
