"""Turns the sequence of events into the state shown on screen."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from .i18n import mark

DONE, ACTIVE, PENDING, FAILED = mark("done"), mark("active"), mark("pending"), mark("failed")

# Agent statuses. The words are part of the event format; only their display is translated.
WAITING, IDLE, PAUSED, ERROR = mark("waiting"), mark("idle"), mark("paused"), mark("error")

# Optional ``reason`` of an agent event, for code that must tell apart two equal statuses.
OPENING = "opening"  # active: received a task but has shown no sign of life yet
FINISHED = "finished"  # idle: completed its turn, as opposed to being interrupted or closed


@dataclass
class AgentState:
    status: str = IDLE
    action: str = ""
    reason: str = ""
    since: datetime | None = None
    worktree: str = ""
    context: float | None = None  # percentage of the context window in use
    before_waiting: tuple[str, str] = ("", "")  # status and action before it last began to wait
    tokens: list[tuple[datetime, int]] = field(default_factory=list)
    costs: list[tuple[datetime, float]] = field(default_factory=list)
    sessions: dict[str, dict[str, float]] = field(default_factory=dict)  # totals already counted

    def cost_on_day(self, moment: datetime) -> float:
        return sum(value for when, value in self.costs if when.date() == moment.date())

    def tokens_since(self, start: datetime | None) -> int:
        return sum(count for when, count in self.tokens if start is None or when >= start)

    def growth(self, session: str, name: str, total: float) -> float:
        """How much a session's running total grew since the last report.

        Simultaneous hooks may arrive out of order, so a smaller total is ignored.
        """
        seen = self.sessions.setdefault(session, {})
        before = seen.get(name, 0)
        seen[name] = max(before, total)
        return seen[name] - before


@dataclass
class Step:
    id: str
    stage: str
    agent: str
    title: str
    machine: str = ""  # set for tasks sent from the dashboard
    status: str = PENDING
    started: datetime | None = None
    ended: datetime | None = None


class State:
    def __init__(self) -> None:
        self.title = ""
        self.started: datetime | None = None
        self.ended: datetime | None = None
        self.plan: list[Step] = []
        self.agents: dict[str, AgentState] = {}
        self.tests: tuple[datetime, int, int] | None = None  # (when, passed, total)
        self.activity: deque[tuple[datetime, str, str]] = deque(maxlen=300)  # (when, agent, text)

    def agent(self, id_: str) -> AgentState:
        return self.agents.setdefault(id_, AgentState())

    def stages(self) -> list[tuple[str, str]]:
        """Workflow stages, each with a status derived from its plan steps."""
        groups: dict[str, list[str]] = {}
        for step in self.plan:
            groups.setdefault(step.stage, []).append(step.status)
        result = []
        for name, statuses in groups.items():
            if FAILED in statuses:
                summary = FAILED
            elif all(s == DONE for s in statuses):
                summary = DONE
            elif all(s == PENDING for s in statuses):
                summary = PENDING
            else:
                summary = ACTIVE
            result.append((name, summary))
        return result

    def apply(self, event: dict) -> bool:
        """Apply one event; return False if it is unknown or malformed."""
        handler = getattr(self, f"_on_{event.get('type')}", None)
        if handler is None:
            return False
        try:
            handler(event["ts"], event)
        except (KeyError, TypeError, ValueError):
            return False
        return True

    # Handlers convert every field before changing anything, so a malformed event
    # never leaves the state half updated.

    def _on_task(self, ts: datetime, ev: dict) -> None:
        plan = [Step(s["id"], s["stage"], s["agent"], s["title"]) for s in ev["plan"]]
        self.title, self.plan = ev["title"], plan
        self.started, self.ended, self.tests = ts, None, None

    def _on_dispatch(self, ts: datetime, ev: dict) -> None:
        """A task handed to an agent: joins the open plan or, without one, starts it."""
        step = Step(ev["id"], mark("Sent"), ev["agent"], ev["title"], ev["machine"], ACTIVE, ts)
        if not self.plan or self.ended:
            self.title, self.plan = ev["title"], []
            self.started, self.tests = ts, None
        self.plan.append(step)
        self.ended = None

    def _on_step(self, ts: datetime, ev: dict) -> None:
        step = next((s for s in self.plan if s.id == ev["id"]), None)
        if step is None or ev["status"] not in (DONE, ACTIVE, PENDING, FAILED):
            raise ValueError("unknown step or status")
        step.status = ev["status"]
        step.title = ev.get("title", step.title)
        if step.status == ACTIVE:
            step.started, step.ended = ts, None
        elif step.status in (DONE, FAILED):
            step.ended = ts
        self.ended = ts if all(s.status == DONE for s in self.plan) else None

    def _on_agent(self, ts: datetime, ev: dict) -> None:
        agent = self.agent(ev["agent"])
        action = ev.get("action", "")
        if (agent.status, agent.action) != (ev["status"], action):
            agent.since = ts
        if ev["status"] == WAITING and agent.status != WAITING:
            agent.before_waiting = (agent.status, agent.action)
        agent.status, agent.action, agent.reason = ev["status"], action, ev.get("reason", "")
        agent.worktree = ev.get("worktree", agent.worktree)

    def _on_usage(self, ts: datetime, ev: dict) -> None:
        tokens, cost = int(ev.get("tokens", 0)), float(ev.get("cost", 0))
        context = float(ev["context"]) if "context" in ev else None
        tokens_total, cost_total = int(ev.get("tokens_total", 0)), float(ev.get("cost_total", 0))
        agent, session = self.agent(ev["agent"]), str(ev.get("session", ""))
        tokens += int(agent.growth(session, "tokens", tokens_total))
        cost += agent.growth(session, "cost", cost_total)
        if tokens:
            agent.tokens.append((ts, tokens))
        if cost:
            agent.costs.append((ts, cost))
        if context is not None:
            agent.context = context

    def _on_tests(self, ts: datetime, ev: dict) -> None:
        self.tests = (ts, int(ev["passed"]), int(ev["total"]))

    def _on_activity(self, ts: datetime, ev: dict) -> None:
        self.activity.append((ts, ev.get("agent", ""), str(ev["text"])))
