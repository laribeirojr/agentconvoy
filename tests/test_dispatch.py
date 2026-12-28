import asyncio
import json
import os
import shutil
import subprocess
import time

import pytest

from agentconvoy import dispatch, remote
from agentconvoy.config import DEFAULT_AGENTS, Agent
from agentconvoy.machine import Machine
from agentconvoy.ui.app import Dashboard
from agentconvoy.ui.screens import ConfirmScreen, NewTaskScreen
from agentconvoy.ui.widgets import Clickable

CLAUDE, CODEX, AGY = DEFAULT_AGENTS
needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True, text=True).stdout


def new_repository(folder):
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")


def wait_for(condition):
    for _ in range(100):
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def clis(tmp_path, monkeypatch):
    """Fake CLIs that record the folder and the arguments they were opened with."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name in ("claude", "codex", "agy"):
        (bin_ / name).write_text(
            f'#!/bin/sh\npwd > "{tmp_path}/{name}.folder"\nprintf "%s\\0" "$@" > "{tmp_path}/{name}.tmp"\n'
            f'mv "{tmp_path}/{name}.tmp" "{tmp_path}/{name}.args"\n[ -e "{tmp_path}/fail" ] && exit 7\nexec sleep 300\n'
        )
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    return lambda name: (tmp_path / f"{name}.args").read_text().split("\0")[:-1]


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "my app"
    new_repository(folder)
    yield folder
    m = Machine(str(folder))
    for agent in DEFAULT_AGENTS:
        m.kill(m.session_name(agent.id))


@pytest.mark.parametrize("text, expected", [
    ("Fix the e-mail validação\non sign up", "fix-the-e-mail-validacao"),
    ("???", "task"),
    ("x" * 50, "task"),
])
def test_slug(text, expected):
    assert dispatch.slug(text) == expected


def test_command_for_each_cli():
    assert dispatch.command_with_task(CLAUDE, "-x; rm 'a'") == """claude -- '-x; rm '"'"'a'"'"''"""
    assert dispatch.command_with_task(CODEX, "hi") == "codex -- hi"
    assert dispatch.command_with_task(AGY, "hi") == "agy --prompt-interactive hi"
    assert dispatch.command_with_task(Agent("x", "X", "", "/opt/other --y", ""), "hi") == "/opt/other --y hi"


def test_bad_text_is_refused():
    for bad in ("  \n", "a\0b", "ç" * dispatch.MAX_TEXT_BYTES):
        with pytest.raises(ValueError):
            dispatch.validate_text(bad)


@needs_tmux
def test_sends_in_a_new_worktree(project, clis, tmp_path):
    m = Machine(str(project))
    text = "Fix the login\n  with $HOME, `date`, \"quotes\" and 'apostrophes' \\n;"
    (project / ".codex").mkdir()
    (project / ".codex" / "hooks.json").write_text(dispatch.MARKER)
    assert dispatch.send(m, CODEX, text, "t") == ("task/fix-the-login", True)
    assert wait_for((tmp_path / "codex.args").exists)
    assert clis("codex") == ["--", text]
    folder = project / dispatch.WORKTREES / "fix-the-login"
    assert (tmp_path / "codex.folder").read_text().strip() == str(folder)
    assert git(folder, "branch", "--show-current").strip() == "task/fix-the-login" and (folder / ".codex").is_dir()
    assert ".agentconvoy" not in git(project, "status", "--porcelain")
    m.refresh()
    data = m.state.agent("codex")
    assert (data.status, data.reason) == ("active", "opening")
    assert m.agent_folder("codex") == str(folder)
    # The same text again, without hooks: another worktree, and no made-up status.
    assert dispatch.send(m, CLAUDE, text, "t") == ("task/fix-the-login-2", False)
    m.refresh()
    assert m.state.agent("claude").status == "idle"


def test_project_in_a_subfolder(project, clis, tmp_path):
    (project / "sub").mkdir()
    r = Machine(str(project / "sub")).run("sh", "-c", dispatch.CREATE, "sh", "x", "", cwd=str(project / "sub"))
    assert r.stdout.splitlines() == ["x", str(project / "sub" / dispatch.WORKTREES / "x" / "sub")]


def test_without_git_or_commits(tmp_path):
    m = Machine(str(tmp_path))
    with pytest.raises(dispatch.NotSent, match="git"):
        dispatch.send(m, CLAUDE, "x", "t")
    git(tmp_path, "init", "-q")
    with pytest.raises(dispatch.NotSent, match="commits"):
        dispatch.send(m, CLAUDE, "x", "t")
    assert not (tmp_path / dispatch.WORKTREES).exists()


def test_a_terminal_that_does_not_open_undoes_the_worktree(project, monkeypatch):
    m = Machine(str(project))
    monkeypatch.setattr(m, "ensure_session", lambda *a: "failed")
    with pytest.raises(dispatch.NotSent, match="failed"):
        dispatch.send(m, CLAUDE, "x", "t")
    assert git(project, "branch", "--format=%(refname:short)").split() == ["main"]
    assert len(git(project, "worktree", "list").splitlines()) == 1


@needs_tmux
def test_an_agent_that_exits_with_an_error_tells_the_dashboard(project, clis, tmp_path):
    (tmp_path / "fail").touch()
    m = Machine(str(project))
    dispatch.send(m, AGY, "x", "t")

    def failed():
        m.refresh()
        return m.state.agent("antigravity").status == "error"

    assert wait_for(failed) and m.invalid == 0
    assert "7" in m.state.agent("antigravity").action


async def click(app, pilot, text):
    target = next(w for w in app.screen.query(Clickable) if text in str(w.render()) or text == w.action)
    assert await pilot.click(target)
    await pilot.pause()


async def until(pilot, condition):
    for _ in range(100):
        if condition():
            return
        await pilot.pause(0.05)
    raise AssertionError("did not happen in time")


@needs_tmux
async def test_send_to_another_machine_with_the_mouse(project, clis, tmp_path, monkeypatch):
    """With a fake `ssh` that runs right here."""
    other = tmp_path / "home" / "app over there"
    new_repository(other)
    (tmp_path / "bin" / "ssh").write_text(
        '#!/bin/sh\nwhile [ $# -gt 0 ]; do case $1 in -o) shift 2;; -T|-t) shift;; *) break;; esac; done\n'
        'shift; exec sh -c "$*"\n'
    )
    (tmp_path / "bin" / "ssh").chmod(0o755)
    monkeypatch.setenv("SHELL", "/bin/false")  # keeps the PATH, which has the fake CLIs
    (project / ".agentconvoy").mkdir()
    remote.machines_file(project).write_text(json.dumps([{"name": "server", "ssh": "s", "project": str(other)}]))
    app = Dashboard(project)
    m = Machine(str(other))
    try:
        async with app.run_test(size=(124, 40)) as pilot:
            await until(pilot, lambda: not app.machines[1].error)
            await pilot.click("#new")
            await click(app, pilot, "Send")
            assert isinstance(app.screen, NewTaskScreen)  # empty text is refused
            await pilot.press(*"abc", "shift+enter", "d")
            await click(app, pilot, "screen.agent(1)")
            await click(app, pilot, "screen.machine(1)")
            await click(app, pilot, "Send")
            await until(pilot, lambda: app.state.plan)
            step = app.state.plan[0]
            assert (step.agent, step.machine, step.title) == ("codex", "server", "abc")
            assert app.current.machine.name == "server" and app.current.agent.id == "codex"
            await until(pilot, (tmp_path / "codex.args").exists)
            assert clis("codex") == ["--", "abc\nd"]
            assert (tmp_path / "codex.folder").read_text().strip() == str(other / dispatch.WORKTREES / "abc")
            # With the terminal busy it asks first; saying no brings the text back.
            await pilot.press("n", *"other", "enter")
            await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
            await click(app, pilot, "No")
            await until(pilot, lambda: isinstance(app.screen, NewTaskScreen))
            assert app.screen.query_one("#task-text").text == "other"
            assert m.session_name("codex") in m.list_sessions()
            await pilot.press("enter")
            await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.press("y")
            await until(pilot, lambda: len(app.state.plan) == 2)
            assert app.state.title == "abc"
    finally:
        await asyncio.to_thread(m.kill, m.session_name("codex"))
