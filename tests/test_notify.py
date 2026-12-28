import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from agentconvoy import notify
from agentconvoy.config import DEFAULT_AGENTS
from agentconvoy.events import append_event, now
from agentconvoy.hook_handler import translate
from agentconvoy.machine import Machine
from agentconvoy.notify import Notice, Settings, Watcher
from agentconvoy.ui.app import Dashboard
from agentconvoy.ui.screens import NotificationsScreen
from agentconvoy.ui.widgets import Clickable


@pytest.fixture
def machine(tmp_path):
    return Machine(str(tmp_path), name="server")


def watch(machine):
    return Watcher(DEFAULT_AGENTS, [machine], lambda: "shop", Settings(), silent=True)


def received(watcher, machine):
    watcher.check(machine)
    texts = []
    while not watcher.on_screen.empty():
        texts.append(watcher.on_screen.get().text)
    return texts


def hook(machine, name, **data):
    for event in translate("claude", {"hook_event_name": name, "cwd": machine.project, **data}, Path(machine.project)):
        append_event(machine.events_path, event)


def test_permission_end_and_error_are_notified_once(machine):
    hook(machine, "PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
    watcher = watch(machine)
    assert received(watcher, machine) == []  # what happened before the dashboard opened is history
    hook(machine, "UserPromptSubmit", prompt="x")
    hook(machine, "PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
    hook(machine, "Notification", notification_type="permission_prompt")
    assert received(watcher, machine) == ["Waiting for your permission"]
    assert received(watcher, machine) == []
    hook(machine, "PostToolUse", tool_name="Bash", tool_input={})
    hook(machine, "PermissionRequest", tool_name="Bash", tool_input={})  # another request, in the same read
    assert received(watcher, machine) == ["Waiting for your permission"]
    hook(machine, "Stop", last_assistant_message="Done.")
    assert received(watcher, machine) == ["Finished: Done."]
    hook(machine, "StopFailure")
    assert received(watcher, machine) == ["Stopped with an error: the response failed"]


def test_what_the_user_did_is_not_notified(machine):
    watcher = watch(machine)
    for name in ("UserPromptSubmit", "Interrupt", "SessionEnd"):
        hook(machine, name)
        assert received(watcher, machine) == []
    hook(machine, "PermissionRequest", tool_name="Bash", tool_input={})
    hook(machine, "PostToolUse", tool_name="Bash", tool_input={})  # already answered
    assert received(watcher, machine) == []


def test_finished_is_recognized_in_any_language(machine):
    from agentconvoy.i18n import set_language

    watcher = watch(machine)
    set_language("pt-BR")
    hook(machine, "Stop", last_assistant_message="Pronto.")
    assert received(watcher, machine) == ["Terminou: Pronto."]


def test_agent_stuck_at_startup(machine):
    watcher = watch(machine)
    watcher.started -= timedelta(minutes=2)
    event = {"type": "agent", "agent": "codex", "status": "active", "action": "opening", "reason": "opening"}
    append_event(machine.events_path, event, now() - timedelta(seconds=notify.STARTUP_TIMEOUT + 1))
    assert received(watcher, machine) == []
    assert received(watcher, machine) == ["Waiting for a confirmation in the terminal"]
    assert received(watcher, machine) == []


def test_title_names_agent_and_machine(machine):
    watcher = watch(machine)
    hook(machine, "StopFailure")
    watcher.check(machine)
    assert watcher.on_screen.get().title == "Claude Code on server · shop"


@pytest.fixture
def ntfy():
    received_ = []

    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received_.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(403 if body["topic"] == "closed" else 200)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", received_
    server.shutdown()
    server.server_close()


def test_phone_gets_no_details(ntfy):
    url, received_ = ntfy
    notice = Notice("Codex on home · shop", "Finished: secret", "Finished", False)
    settings = Settings(desktop=False, phone=True, url=f"{url}/topic", token="tk_1")
    assert notify.deliver(settings, notice) == []
    path, authorization, body = received_[0]
    assert (path, authorization) == ("/", "Bearer tk_1") and "secret" not in json.dumps(body)
    assert (body["topic"], body["title"], body["message"]) == ("topic", "Codex on home · shop", "Finished")
    assert "403" in notify.deliver(notify.with_url(settings, f"{url}/closed"), notice)[0]
    assert "Phone" in notify.deliver(notify.with_url(settings, "http://127.0.0.1:1/x"), notice)[0]


def test_token_does_not_follow_another_server():
    settings = Settings(url="https://my.ntfy/a", token="tk")
    assert notify.with_url(settings, "https://my.ntfy/b").token == "tk"
    assert notify.with_url(settings, "https://ntfy.sh/a").token == ""


@pytest.mark.parametrize("bad", ["", "ntfy.sh/x", "https://ntfy.sh", "https://ntfy.sh/a/b", "https://ntfy.sh/a b", "file:///etc/x"])
def test_bad_address_is_refused(bad):
    with pytest.raises(ValueError):
        notify.validate_url(bad)


def test_notify_send(tmp_path, monkeypatch):
    fake = tmp_path / "notify-send"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/args\n')
    fake.chmod(0o755)
    monkeypatch.setattr(notify.platform, "system", lambda: "Linux")
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert notify.notify_desktop(Notice("-t", "a <b> & c", "", True)) == ""
    assert (tmp_path / "args").read_text().splitlines()[-3:] == ["--", "-t", "a &lt;b&gt; &amp; c"]
    monkeypatch.setenv("PATH", "/nothing")
    assert "notify-send" in notify.notify_desktop(Notice("t", "x", "", True))


async def test_configure_with_the_mouse(tmp_path, ntfy):
    url, received_ = ntfy
    app = Dashboard(tmp_path)
    async with app.run_test(size=(124, 40)) as pilot:

        async def click(text):
            assert await pilot.click(next(w for w in app.screen.query(Clickable) if text in str(w.render())))
            await pilot.pause()

        await click("Alerts")
        await click("On this computer")
        assert app.screen.settings.desktop
        await click("On this computer")
        await click("On the phone")
        field = app.screen.query_one("Input")
        assert field.value.startswith("https://ntfy.sh/agentconvoy-")
        field.value = "wrong"
        await click("Save")
        assert isinstance(app.screen, NotificationsScreen)
        field.value = f"{url}/mine"
        await click("Test")
        for _ in range(50):
            await pilot.pause(0.05)
            if received_:
                break
        assert received_[0][2]["topic"] == "mine"
        await click("Save")
        assert app.watcher.settings == notify.load_settings() == Settings(False, True, f"{url}/mine")
        assert notify.settings_file().stat().st_mode & 0o077 == 0
