"""Demo mode: simulated data, written in the same format real agents use."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from . import dispatch
from .config import DEFAULT_PLAN
from .events import append_event, now
from .i18n import t
from .machine import Machine
from .state import ACTIVE, DONE, IDLE, WAITING

WORKTREES = [(name, name) for name in ("main", "feat/oauth", "fix/header")]

DIFF = '''\
diff --git a/auth.py b/auth.py
--- a/auth.py
+++ b/auth.py
@@ -12,6 +12,14 @@ def start_login(provider):
     state = secrets.token_urlsafe(32)
-    return redirect(provider.url)
+    session["oauth_state"] = state
+    return redirect(provider.authorization_url(state))
+
+
+def finish_login(provider, code, state):
+    if not secrets.compare_digest(state, session.pop("oauth_state", "")):
+        raise InvalidState()
+    return provider.exchange_code(code)
'''


def _agent(id_, status, action=""):
    return {"type": "agent", "agent": id_, "status": status, "action": action, "worktree": "feat/oauth"}


def _step(id_, status, **extra):
    return {"type": "step", "id": id_, "status": status, **extra}


def _say(id_, text):
    return {"type": "activity", "agent": id_, "text": text}


def _usage(id_, tokens, cost, context):
    return {"type": "usage", "agent": id_, "tokens": tokens, "cost": cost, "context": context}


def _tests(passed):
    return {"type": "tests", "passed": passed, "total": 12}


def script() -> list[tuple[int, dict]]:
    """(seconds since the dashboard opened, event). Negative ones already happened.

    Built on demand so the texts follow the language in use.
    """
    passing = lambda n: _say("codex", t("{passed} of {total} tests passing", passed=n, total=12))  # noqa: E731
    return [
        (-720, {"type": "task", "title": t("OAuth login"), "plan": DEFAULT_PLAN}),
        (-720, _step("plan", ACTIVE)),
        (-720, _agent("claude", ACTIVE, t("planning"))),
        (-718, _say("claude", t("started the plan"))),
        (-520, _usage("claude", 23000, 0.70, 18)),
        (-515, _step("plan", DONE)),
        (-515, _say("claude", t("delivered the plan and architecture"))),
        (-514, _step("tests", ACTIVE)),
        (-514, _agent("claude", ACTIVE, t("writing tests"))),
        (-140, _usage("claude", 18000, 0.50, 32)),
        (-138, _tests(0)),
        (-138, _step("tests", DONE, title=t("12 tests (failing, as expected)"))),
        (-138, _say("claude", t("wrote 12 acceptance tests"))),
        (-137, _agent("claude", WAITING, t("final review"))),
        (-137, _agent("antigravity", WAITING, t("UI test"))),
        (-130, _step("code", ACTIVE)),
        (-130, _agent("codex", ACTIVE, t("implementing auth.py"))),
        (-129, _say("codex", t("started auth.py"))),
        (-60, _tests(4)),
        (-60, passing(4)),
        (-20, _usage("codex", 18000, 0.40, 18)),
        (-8, _tests(7)),
        (-8, passing(7)),
        (6, _say("codex", t("edited {file}", file="session.py"))),
        (12, _tests(10)),
        (12, passing(10)),
        (12, _usage("codex", 6000, 0.13, 24)),
        (20, _tests(12)),
        (20, _usage("codex", 4000, 0.09, 27)),
        (21, _step("code", DONE)),
        (21, _say("codex", t("delivered: 12 of 12 tests passing"))),
        (21, _agent("codex", IDLE)),
        (23, _step("ui", ACTIVE)),
        (23, _agent("antigravity", ACTIVE, t("testing the login in the browser"))),
        (23, _say("antigravity", t("opened the login page"))),
        (32, _usage("antigravity", 9000, 0.11, 9)),
        (36, _say("antigravity", t("login flow approved"))),
        (37, _step("ui", DONE)),
        (37, _agent("antigravity", IDLE)),
        (39, _step("review", ACTIVE)),
        (39, _agent("claude", ACTIVE, t("reviewing the diff"))),
        (39, _say("claude", t("started the review"))),
        (52, _usage("claude", 8000, 0.24, 38)),
        (54, _step("review", DONE)),
        (54, _say("claude", t("review approved, task complete"))),
        (54, _agent("claude", IDLE)),
    ]


class FakeMachine(Machine):
    def __init__(self, name: str, folder: Path) -> None:
        super().__init__("/projects/my-app", folder / f"{name}.jsonl", name)
        self.worktrees = WORKTREES

    def poll(self) -> None:
        pass

    def agent_folder(self, agent: str) -> str:
        return self.project

    def diff(self, folder: str) -> str:
        return DIFF


class Demo:
    """One task split across three machines; the plan lives on the first one."""

    def __init__(self, folder: Path) -> None:
        self.elapsed = 0.0
        self.paused = False
        self.machines = [FakeMachine(name, folder) for name in ("laptop", "server", "wsl")]
        self.where = dict(zip(("claude", "codex", "antigravity"), self.machines))
        events = script()
        self.pending = [item for item in events if item[0] > 0]
        start = now()
        for seconds, event in events:
            if seconds <= 0:
                self._log(event, start + timedelta(seconds=seconds))

    def _log(self, event: dict, when: datetime) -> None:
        machine = self.where.get(event.get("agent", ""), self.machines[0])
        append_event(machine.events_path, event, when)

    def send(self, machine: Machine, agent: str, text: str) -> None:
        """Show what a sent task looks like, without opening anything."""
        folder = f"{dispatch.WORKTREES}/{dispatch.slug(text)}"
        branch = f"{dispatch.BRANCH_PREFIX}{dispatch.slug(text)}"
        for event in (
            {**_agent(agent, ACTIVE, t("thinking")), "worktree": folder},
            _say(agent, t("received the task in {branch}", branch=branch)),
        ):
            append_event(machine.events_path, event)
        append_event(self.machines[0].events_path, {
            "type": "dispatch", "id": f"{machine.name}:{folder}", "agent": agent,
            "machine": machine.name, "title": dispatch.title(text),
        })

    def advance(self, seconds: float) -> None:
        if self.paused:
            return
        self.elapsed += seconds
        while self.pending and self.pending[0][0] <= self.elapsed:
            self._log(self.pending.pop(0)[1], now())
