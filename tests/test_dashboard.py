import asyncio
import json
import shutil
import subprocess
import sys

import pytest

from agentconvoy import config, i18n
from agentconvoy.config import DEFAULT_PLAN
from agentconvoy.events import EventReader, append_event, events_file, now
from agentconvoy.machine import Machine
from agentconvoy.state import State
from agentconvoy.ui.app import Dashboard
from agentconvoy.ui.screens import ConfirmScreen, DiffScreen, RenameScreen
from agentconvoy.ui.widgets import AgentCard, Clickable


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "my-app"
    (folder / ".agentconvoy").mkdir(parents=True)
    agents = [
        {"id": "a", "name": "Fake One", "role": "x", "command": "sleep 300", "color": "#ffffff"},
        {"id": "b", "name": "Fake Two", "role": "y", "command": "does-not-exist-xyz", "color": "#ffffff"},
    ]
    (folder / ".agentconvoy" / "config.json").write_text(json.dumps({"agents": agents}))
    return folder


def ev(**fields):
    return {"ts": now(), **fields}


def test_stages_and_end_of_task():
    s = State()
    s.apply(ev(type="task", title="t", plan=DEFAULT_PLAN))
    s.apply(ev(type="step", id="plan", status="done"))
    s.apply(ev(type="step", id="tests", status="active"))
    assert [status for _, status in s.stages()] == ["done", "active", "pending", "pending", "pending"]
    assert s.ended is None
    for step in DEFAULT_PLAN:
        s.apply(ev(type="step", id=step["id"], status="done"))
    assert s.ended is not None


def test_bad_event_does_not_change_state():
    s = State()
    assert not s.apply(ev(type="invalid"))
    assert not s.apply(ev(type="usage", agent="a", tokens=10, context="lots"))
    assert not s.apply(ev(type="task", title="t", plan=[{"id": "x"}]))
    assert s.agent("a").tokens == [] and s.title == ""


def test_reader_partial_line_invalid_line_and_truncation(tmp_path):
    path = tmp_path / "e.jsonl"
    reader = EventReader(path)
    assert reader.read_new() == ([], False)
    append_event(path, {"type": "x", "text": "ação"})
    with path.open("a") as f:
        f.write('garbage\n{"ts": "2026-01-01T00:00:00+00:00", ')
    assert len(reader.read_new()[0]) == 1 and reader.invalid == 1
    with path.open("a") as f:
        f.write('"type": "y"}\n')
    assert reader.read_new()[0][0]["type"] == "y"
    path.write_text("")
    assert reader.read_new() == ([], True)


def test_cli_logs_and_refuses(project):
    def run(event):
        return subprocess.run(
            [sys.executable, "-m", "agentconvoy", "--project", str(project), "--event", event], capture_output=True
        ).returncode

    assert run('{"type": "activity", "agent": "a", "text": "hi"}') == 0
    assert run('{"type": "usage"}') != 0
    assert run("nothing") != 0
    assert len(events_file(project).read_text().splitlines()) == 1


def test_cli_speaks_portuguese(project):
    r = subprocess.run(
        [sys.executable, "-m", "agentconvoy", "--lang", "pt-BR", "--project", str(project), "--project-name", "a b"],
        capture_output=True, text=True,
    )
    assert r.returncode and "Use uma só palavra" in r.stderr


@pytest.mark.parametrize("value, expected", [("pt_BR.UTF-8", "pt-BR"), ("pt", "pt-BR"), ("en_US", "en"), ("fr_FR", None), ("", None)])
def test_language_matching(value, expected):
    assert i18n.match_language(value) == expected


def test_language_precedence(monkeypatch):
    for variable in ("LC_ALL", "LC_MESSAGES"):  # set on some systems, and they win over LANG
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    assert i18n.detect_language() == "pt-BR"
    i18n.save_language("en")
    assert i18n.detect_language() == "en"
    monkeypatch.setenv("AGENTCONVOY_LANG", "pt-BR")
    assert i18n.detect_language() == "pt-BR"


def test_translations_are_complete():
    sys.path.insert(0, str(i18n.LOCALES.parents[2] / "scripts"))
    try:
        import check_translations
    finally:
        sys.path.pop(0)
    assert check_translations.problems() == []


async def test_demo_ends_and_pauses(tmp_path):
    app = Dashboard(tmp_path, tmp_path)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.press("p")
        before = app.demo.elapsed
        app.demo.advance(100)
        assert app.demo.elapsed == before
        await pilot.press("p")
        app.demo.advance(100)
        app.refresh_state()
        assert app.state.ended and app.state.tests[1:] == (12, 12)
        assert app.local.ignored == 0 and app.local.invalid == 0


async def test_navigation_diff_and_dialogs(project):
    app = Dashboard(project)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.press("down")
        assert app.selected == 1
        await pilot.press("enter")  # missing command: only a warning
        await pilot.press("d")
        assert isinstance(app.screen, DiffScreen)
        await pilot.press("down", "ctrl+c")  # must not act on the dashboard underneath
        assert app.selected == 1 and isinstance(app.screen, DiffScreen)
        await pilot.press("escape", "n")
        await pilot.press(*"pqd", "ctrl+n")
        assert app.state.title == "pqd" and len(app.state.plan) == 5


@pytest.mark.parametrize("size", [(40, 12), (90, 24), (200, 60)])
async def test_sizes(tmp_path, size):
    app = Dashboard(tmp_path, tmp_path)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        assert app.query_one("#center").display
        assert app.query_one("#right").display == (size[0] >= 112)


async def test_switch_language_with_the_mouse(tmp_path):
    app = Dashboard(tmp_path, tmp_path)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.pause()
        assert await pilot.click(next(w for w in app.query(Clickable) if w.action == "app.language"))
        await pilot.pause()
        footer = [str(w.render()) for w in app.query(".footer-button")]
        assert "Sair q" in footer and "PT l" in footer
        assert app.query_one("#team").border_title.startswith("Agentes")
        assert "planejar / revisar" in app._member(app.current).renderables[1].plain
        assert i18n.saved_language() == "pt-BR"
        await pilot.press("l")
        await pilot.pause()
        assert "Quit q" in [str(w.render()) for w in app.query(".footer-button")]
        assert i18n.saved_language() == "en"


def process_states(session):
    root = subprocess.run(
        [*Machine("/").tmux, "list-panes", "-t", session, "-F", "#{pane_pid}"], capture_output=True, text=True
    ).stdout.strip()
    output = subprocess.run(["ps", "-A", "-o", "ppid=,stat="], capture_output=True, text=True).stdout
    return [stat[0] for ppid, stat in map(str.split, output.splitlines()) if ppid == root]


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
async def test_pause_resume_and_stop_a_real_terminal(project):
    app = Dashboard(project)
    m = Machine(str(project))
    session = m.session_name("a")
    try:
        async with app.run_test(size=(124, 34)) as pilot:
            assert m.ensure_session(session, "sleep 300", str(project)) == ""
            await asyncio.sleep(0.5)
            await pilot.press("p")
            await asyncio.sleep(0.5)
            assert process_states(session) == ["T"] and app.state.agent("a").status == "paused"
            app.local.before_pause.clear()  # as if the dashboard had been reopened
            await pilot.press("p")
            await asyncio.sleep(0.2)
            assert process_states(session) == ["S"] and app.state.agent("a").status == "active"
            await pilot.press("ctrl+c")
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("n")
            assert session in m.list_sessions()
            await pilot.press("ctrl+c", "y")
            await asyncio.sleep(0.2)
            assert session not in m.list_sessions()
            assert app.state.agent("a").status == "idle"
    finally:
        m.kill(session)


def test_diff_and_worktrees(tmp_path):
    m = Machine(str(tmp_path))
    assert "not a git repository" in m.diff(str(tmp_path))

    def git(*args):
        subprocess.run(["git", "-C", tmp_path, *args], check=True, capture_output=True)

    git("init", "-b", "main")
    (tmp_path / "new.txt").write_text("x\n")
    assert "new.txt" in m.diff(str(tmp_path))
    git("add", ".")
    assert "+x" in m.diff(str(tmp_path))
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "x")
    assert m.diff(str(tmp_path)) == "No pending changes."
    m.poll()
    assert m.worktrees == [("main", str(tmp_path))]


async def test_everything_with_the_mouse(tmp_path):
    app = Dashboard(tmp_path, tmp_path)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.pause()

        async def click(text):
            for w in app.screen.query(Clickable):
                if text in str(w.render()) or text in w.action:
                    assert await pilot.click(w)
                    return await pilot.pause()
            raise AssertionError(f"nothing clickable with {text!r}")

        cards = list(app.query(AgentCard))
        await pilot.click(cards[4])  # Codex on the second machine
        assert app.selected == 4 and app.current.machine.name == "server"
        await pilot.click(app.query(".member").last())  # right column
        assert app.selected == 5
        await click("app.diff_worktree(1)")
        assert isinstance(app.screen, DiffScreen)
        await click("Close")
        await click("app.step(4)")
        await click("done")
        assert app.state.plan[4].status == "done"
        await click("app.pause")
        assert app.demo.paused
        await click("app.diff")
        await click("Close")
        assert len(app.screen_stack) == 1
        await click("app.quit")
    assert not app.is_running


async def test_new_task_with_the_mouse(project):
    app = Dashboard(project)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.click("#new")
        await pilot.press(*"abc")
        await pilot.click(next(w for w in app.screen.query(Clickable) if "Note only" in str(w.render())))
        await pilot.pause()
        assert app.state.title == "abc"


@pytest.mark.parametrize("bad", ["", "  ", "two words", "a" * 16, "a/b", "[red]"])
def test_bad_project_name_is_refused(project, bad):
    before = (project / ".agentconvoy" / "config.json").read_text()
    with pytest.raises(ValueError):
        config.save_project_name(project, bad)
    assert (project / ".agentconvoy" / "config.json").read_text() == before


def test_project_name_keeps_the_rest(project, tmp_path):
    assert config.project_name(project) == "my-app"
    assert config.save_project_name(project, " Ação-15_letras0 ") == "Ação-15_letras0"
    assert config.project_name(project) == "Ação-15_letras0"
    assert len(config.load_agents(project)) == 2
    config.save_project_name(tmp_path, "new")  # without config.json: created, and the default agents stay
    assert config.load_agents(tmp_path) == config.DEFAULT_AGENTS


async def test_rename_with_the_mouse(project):
    app = Dashboard(project)
    async with app.run_test(size=(124, 34)) as pilot:
        await pilot.pause()

        async def save(text):
            app.screen.query_one("Input").value = text
            await pilot.click(next(w for w in app.screen.query(Clickable) if "Save" in str(w.render())))
            await pilot.pause()

        await pilot.click("#project")
        await save("two words")
        assert isinstance(app.screen, RenameScreen)  # refused: the dialog stays open
        await save("shop")
        assert app.project_name == config.project_name(project) == "shop"
        assert "shop" in str(app.query_one("#project").render())
