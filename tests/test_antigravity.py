"""Antigravity CLI (agy): its hooks and the screen reader that fills in what they lack.

The real agy is not run here. The end-to-end test uses a fake agy that calls the installed
hooks the way the documentation describes and draws the permission dialog as it appears
in reports from other tools.
"""

import json
import os
import subprocess
import sys
import time

import pytest
from test_dispatch import AGY, needs_tmux, new_repository

from agentconvoy import dispatch, hook_handler, hooks
from agentconvoy.config import DEFAULT_AGENTS
from agentconvoy.events import EventReader, events_file, now
from agentconvoy.machine import Machine
from agentconvoy.screen import SCREEN, ScreenReader, read_screen
from agentconvoy.state import State

PERMISSION_DIALOG = """
  ● Running the tests

 Requesting permission for:
 ╭──────────────────────────────╮
 │ Command                      │
 │ pytest -q                    │
 ╰──────────────────────────────╯
 Run this command?
 > 1. Yes, run command
   2. Yes, and always allow 'pytest' in this conversation
   3. Yes, and always allow 'pytest' (saved to settings)
   4. No, tell the agent what to do instead
 ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command
 esc to cancel · Gemini 3.5 Pro · ~/app
"""
QUESTION = """
 Which login provider should I use?
 > Google
   GitHub
 ↑/↓ Navigate · enter Select · esc Skip
"""
WORKING = """
 ● Reading src/login.ts
 ────────────────────────────
 >
 ────────────────────────────
 esc to cancel · Gemini 3.5 Pro
"""
READY = """
 ● Done. The login page now validates the e-mail.
 ────────────────────────────
 >
 ────────────────────────────
 ? for shortcuts · Gemini 3.5 Pro
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
    folder = tmp_path / "app"
    folder.mkdir()
    return folder


def state_of(project):
    s = State()
    for event in EventReader(events_file(project)).read_new()[0]:
        assert s.apply(event), event
    return s


def notice(event, **fields):
    return {"hookEventName": event, "conversationId": "c1", "rootConversationId": "c1", **fields}


# ---- hooks ----

def test_install_keeps_other_hooks_repeats_and_removes(project):
    path = project / ".agents" / "hooks.json"
    path.parent.mkdir()
    original = {"my-linter": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "x"}]}]}}
    path.write_text(json.dumps(original))
    hooks.install(project, DEFAULT_AGENTS)
    once = path.read_text()
    hooks.install(project, DEFAULT_AGENTS)
    assert path.read_text() == once
    data = json.loads(once)
    assert data["my-linter"] == original["my-linter"]
    ours = data[hooks.AGY_GROUP]
    assert list(ours) == hooks.AGY_EVENTS
    assert ours["PreToolUse"][0]["matcher"] == "*" and "--event PreToolUse" in ours["PreToolUse"][0]["hooks"][0]["command"]
    assert "matcher" not in ours["Stop"][0] and "--event Stop" in ours["Stop"][0]["command"]
    hooks.remove(project)
    assert json.loads(path.read_text()) == original


def test_a_file_in_another_format_is_left_alone(project):
    (project / ".agents").mkdir()
    (project / ".agents" / "hooks.json").write_text('{"x": []}')
    with pytest.raises(SystemExit):
        hooks.install(project, DEFAULT_AGENTS)
    assert (project / ".agents" / "hooks.json").read_text() == '{"x": []}'


@pytest.mark.parametrize("event, stdin, expected", [
    ("PreToolUse", json.dumps(notice("PreToolUse", toolCall={"name": "run_command", "args": {}})), '{"decision": "allow"}'),
    ("PreToolUse", "garbage", '{"decision": "allow"}'),
    ("Stop", "garbage", "{}"),
    ("PreInvocation", json.dumps(notice("PreInvocation", lastUserInput="hi")), "{}"),
])
def test_the_handler_always_answers_json_and_never_fails(project, event, stdin, expected):
    r = subprocess.run(
        [sys.executable, "-m", "agentconvoy.hook_handler", "agy", "antigravity", str(project), "--event", event],
        input=stdin, capture_output=True, text=True,
    )
    assert (r.returncode, r.stdout, r.stderr) == (0, expected + "\n", "")


# ---- what the hooks report ----

def test_a_whole_turn(project):
    def handle(event, **fields):
        hook_handler.handle_agy("antigravity", project, notice(event, cwd=str(project), **fields), event)

    handle("SessionStart")
    handle("PreInvocation", invocationNum=0, lastUserInput="fix the login")
    handle("PreInvocation", invocationNum=1, lastUserInput="fix the login")
    handle("PreToolUse", stepIdx=3, toolCall={"name": "edit_file", "args": {"Path": "/x/src/login.ts"}})
    s = state_of(project)
    assert (s.agent("antigravity").status, s.agent("antigravity").action) == ("active", "editing login.ts")
    handle("PostToolUse", stepIdx=3, toolCall={"name": "edit_file", "args": {"Path": "/x/src/login.ts"}}, result="ok")
    run = {"name": "run_command", "args": {"CommandLine": "npx vitest run"}}
    handle("PreToolUse", stepIdx=4, toolCall=run)
    assert state_of(project).agent("antigravity").action == "running: npx vitest run"
    handle("PostToolUse", stepIdx=4, toolCall=run, result="      Tests  2 failed | 7 passed (9)")
    handle("PreToolUse", stepIdx=5, toolCall={"name": "ask_question", "args": {"questions": []}})
    assert state_of(project).agent("antigravity").status == "waiting"
    handle("Stop", executionNum=0, terminationReason="NO_TOOL_CALL", fullyIdle=True)
    s = state_of(project)
    agent = s.agent("antigravity")
    assert (agent.status, agent.action, agent.reason) == ("idle", "finished", "finished")
    assert s.tests[1:] == (7, 9)
    texts = [text for _, _, text in s.activity]
    assert texts == [
        "opened a session", "received: fix the login", "edited login.ts", "7 of 9 tests passing",
        "is waiting for your answer", "finished",
    ]


@pytest.mark.parametrize("fields, status, action", [
    ({"terminationReason": "USER_CANCELED"}, "idle", ""),
    ({"terminationReason": "ERROR", "error": "quota"}, "error", "the response failed"),
    ({"terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED"}, "error", "ran out of token budget"),
    ({"terminationReason": "NO_TOOL_CALL", "fullyIdle": False}, "idle", "finished; commands still running in the background"),
])
def test_how_a_turn_ends(project, fields, status, action):
    event = hook_handler.translate_agy("a", notice("Stop", **fields), project)[0]
    assert (event["status"], event["action"]) == (status, action)


def test_tool_descriptions():
    assert hook_handler.describe_agy("browser_click", {}) == "using the browser"
    assert hook_handler.describe_agy("call_mcp_tool", {"ToolName": "linear"}) == "using linear"
    assert hook_handler.describe_agy("schedule", {"toolSummary": "Check the build\nin 5 min"}) == "Check the build"
    assert hook_handler.describe_agy("schedule", {}) == "using schedule"


def test_a_subagent_does_not_change_the_status(project):
    sub = {"conversationId": "c2", "rootConversationId": "c1"}
    call = {"name": "write_file", "args": {"Path": "a.py"}}
    assert hook_handler.translate_agy("a", {**sub, "toolCall": call}, project, "PreToolUse") == []
    events = hook_handler.translate_agy("a", {**sub, "toolCall": call}, project, "PostToolUse")
    assert events == [{"type": "activity", "agent": "a", "text": "edited a.py"}]


def test_the_same_notice_twice_counts_once(project):
    data = notice("PreToolUse", stepIdx=1, toolCall={"name": "list_dir", "args": {}})
    hook_handler.handle_agy("a", project, data, "PreToolUse")
    hook_handler.handle_agy("a", project, data, "PreToolUse")
    assert len(EventReader(events_file(project)).read_new()[0]) == 1


# ---- the screen ----

@pytest.mark.parametrize("screen, expected", [
    (PERMISSION_DIALOG, ("waiting", "your permission")),
    (QUESTION, ("waiting", "your answer")),
    (" Do you trust the files in this folder?\n > Yes, trust this folder\n   No, exit", ("waiting", "a confirmation in the terminal")),
    (" Allow creation of this file?\n > 1. Yes\n   2. No\n f full diff", ("waiting", "your permission")),
    (WORKING, ("active", "")),
    (READY, ("idle", "")),
    # A dialog that scrolled up long ago does not count.
    (PERMISSION_DIALOG + "\n".join(f"line {i}" for i in range(30)) + READY, ("idle", "")),
])
def test_read_screen(screen, expected):
    assert read_screen("agy", screen) == expected
    assert read_screen("codex", screen) == ("idle", "")


def reader_steps(hooks_installed, screens, start=("active", "running: pytest -q", "")):
    """Feed screens to a ScreenReader, applying what it logs, and return the logged events."""
    reader, state = ScreenReader(DEFAULT_AGENTS), State()
    state.apply({"ts": now(), "type": "agent", "agent": "antigravity", "status": start[0], "action": start[1],
                 "reason": start[2]})
    logged = []
    for screen in screens:
        events = reader.update((1, "antigravity"), "antigravity", "agy", screen, state.agent("antigravity"), hooks_installed)
        for event in events:
            assert state.apply({**event, "ts": now()})
        logged += events
    return logged


def test_with_hooks_the_screen_only_adds_the_dialogs():
    logged = reader_steps(True, [WORKING, WORKING, PERMISSION_DIALOG, PERMISSION_DIALOG, WORKING, WORKING, WORKING])
    assert logged == [
        {"type": "agent", "agent": "antigravity", "status": "waiting", "action": "your permission", "reason": SCREEN},
        {"type": "activity", "agent": "antigravity", "text": "is waiting for your permission"},
        # After the answer it goes back to what it was doing, once the screen is steady.
        {"type": "agent", "agent": "antigravity", "status": "active", "action": "running: pytest -q"},
    ]


def test_with_hooks_a_question_they_reported_is_left_to_them():
    assert reader_steps(True, [QUESTION, READY, READY], start=("waiting", "your answer", "")) == []


def test_without_hooks_the_screen_tells_everything():
    screens = [READY, WORKING, WORKING, PERMISSION_DIALOG, WORKING, WORKING, READY, READY]
    logged = reader_steps(False, screens, ("idle", "", ""))
    statuses = [(e["status"], e["action"], e.get("reason", "")) for e in logged if e["type"] == "agent"]
    assert statuses == [
        ("active", "working", ""), ("waiting", "your permission", SCREEN), ("active", "working", ""),
        ("idle", "finished", "finished"),
    ]
    # Answered, and the agent was done right after.
    logged = reader_steps(False, [PERMISSION_DIALOG, READY, READY])
    assert [e["status"] for e in logged if e["type"] == "agent"] == ["waiting", "idle"]


# ---- end to end, with a real tmux and a fake agy ----

FAKE_AGY = '''
import json, os, subprocess, sys, time

prompt, folder = sys.argv[-1], os.getcwd()
hooks = json.load(open(".agents/hooks.json"))
answers = []

def fire(event, **fields):
    data = {"hookEventName": event, "conversationId": "c1", "rootConversationId": "c1", "cwd": folder,
            "workspacePaths": [folder], "lastUserInput": prompt, "modelName": "fake", **fields}
    for group in hooks.values():
        for item in group.get(event, []):
            for handler in item.get("hooks", [item]):
                r = subprocess.run(handler["command"], shell=True, input=json.dumps(data), capture_output=True,
                                   text=True, timeout=handler["timeout"])
                answers.append(json.loads(r.stdout))

def screen(text):
    print("\\x1b[2J\\x1b[H" + text, flush=True)

fire("SessionStart")
fire("PreInvocation", invocationNum=0, initialNumSteps=0)
run = {"id": "t1", "name": "run_command", "args": {"CommandLine": "pytest -q", "WaitMsBeforeAsync": 5000}}
fire("PreToolUse", stepIdx=1, toolCall=run)
screen(DIALOG)
sys.stdin.readline()
screen(WORKING)
while not os.path.exists(GO):
    time.sleep(0.05)
fire("PostToolUse", stepIdx=1, toolCall=run, result="3 passed in 0.1s", error="")
fire("Stop", executionNum=0, terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, continuationActive=False)
screen(READY)
open(ANSWERS, "w").write(json.dumps(answers))
time.sleep(300)
'''


def wait(condition, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.1)
    return False


@needs_tmux
def test_end_to_end_with_a_fake_agy(tmp_path, monkeypatch):
    folder = tmp_path / "my app"
    new_repository(folder)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    go, answers = tmp_path / "go", tmp_path / "answers.json"
    code = (
        f"DIALOG, WORKING, READY = {PERMISSION_DIALOG!r}, {WORKING!r}, {READY!r}\n"
        f"GO, ANSWERS = {str(go)!r}, {str(answers)!r}\n{FAKE_AGY}"
    )
    (bin_ / "agy").write_text(f"#!{sys.executable}\n{code}")
    (bin_ / "agy").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
    hooks.install(folder, DEFAULT_AGENTS)
    m = Machine(str(folder))
    reader = ScreenReader(DEFAULT_AGENTS)
    session = m.session_name("antigravity")

    def agent_is(status, action=None):
        def check():
            m.poll()
            reader.check(m)
            m.refresh()
            agent = m.state.agent("antigravity")
            return agent.status == status and action in (None, agent.action)
        return check

    try:
        branch, reports = dispatch.send(m, AGY, "check the login page", "t")
        assert reports and branch == "task/check-the-login-page"
        # The hooks were copied to the new worktree, where agy opens.
        assert (folder / dispatch.WORKTREES / "check-the-login-page" / ".agents" / "hooks.json").exists()
        assert wait(agent_is("waiting", "your permission")), m.state.agent("antigravity")
        m.run(*m.tmux, "send-keys", "-t", f"={session}:", "y", "Enter")
        assert wait(agent_is("active", "running: pytest -q")), m.state.agent("antigravity")
        go.touch()
        assert wait(agent_is("idle", "finished")), m.state.agent("antigravity")
        agent = m.state.agent("antigravity")
        assert agent.reason == "finished" and agent.worktree == f"{dispatch.WORKTREES}/check-the-login-page"
        assert m.state.tests[1:] == (3, 3)
        texts = [text for _, _, text in m.state.activity]
        for text in ("received: check the login page", "is waiting for your permission", "3 of 3 tests passing"):
            assert text in texts
        assert wait(answers.exists)
        assert {"decision": "allow"} in json.loads(answers.read_text())
        assert m.invalid == 0 and not (folder / ".agentconvoy" / "hooks.log").exists()
    finally:
        m.kill(session)
