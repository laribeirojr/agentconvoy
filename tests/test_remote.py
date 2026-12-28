"""Tests remote machines without a network: a fake `ssh` runs the command right here."""

import json
import os
import shutil

import pytest

from agentconvoy import remote
from agentconvoy.events import append_event, events_file
from agentconvoy.machine import Unreachable
from agentconvoy.ui.app import Dashboard


@pytest.fixture
def server(tmp_path, monkeypatch):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    (home / "my app").mkdir(parents=True)
    bin_.mkdir()
    fake = bin_ / "ssh"
    # Skips the options and the host name, and prints noise like a misbehaving .bashrc.
    fake.write_text(f"""#!/bin/sh
[ -e "{tmp_path}/down" ] && {{ echo "Connection refused" >&2; exit 255; }}
while [ $# -gt 0 ]; do case $1 in -o) shift 2;; -T|-t) shift;; *) break;; esac; done
shift; echo noise; HOME="{home}"; export HOME; cd "$HOME"; exec sh -c "$*"
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "local"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
    (tmp_path / "app").mkdir()
    return home / "my app"


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_add_and_remove(server, tmp_path):
    project = tmp_path / "app"
    for _ in range(2):  # repeating updates, without duplicates
        remote.add_machine(project, "luiz@server.tail1.ts.net:~/my app")
    listing = json.loads(remote.machines_file(project).read_text())
    assert listing == [{"name": "server", "ssh": "luiz@server.tail1.ts.net", "project": str(server)}]
    assert (server / ".codex" / "hooks.json").exists()
    assert "machines.json" in (project / ".agentconvoy" / ".gitignore").read_text()
    remote.remove_machine(project, "server")
    assert json.loads(remote.machines_file(project).read_text()) == []
    assert not (server / ".codex" / "hooks.json").exists()


def test_events_outage_and_recovery(server, tmp_path):
    m = remote.RemoteMachine("s", "s", "~/my app")
    append_event(events_file(server), {"type": "activity", "agent": "codex", "text": "one"})
    m.poll()
    m.refresh()
    (tmp_path / "down").touch()
    with pytest.raises(Unreachable, match="refused"):
        m.poll()
    assert m.error
    (tmp_path / "down").unlink()
    m.log({"type": "activity", "agent": "codex", "text": "it's \\n 'two'"})
    m.poll()
    m.refresh()
    assert [text for _, _, text in m.state.activity] == ["one", "it's \\n 'two'"] and not m.error
    events_file(server).write_text("")
    m.poll()
    m.refresh()
    assert not m.state.activity


def test_missing_folder_and_bad_target(server, tmp_path):
    with pytest.raises(SystemExit, match="does not exist"):
        remote.add_machine(tmp_path / "app", "s:~/nothing")
    for target in ("s", "s:", "-oProxyCommand=x:~/a"):
        with pytest.raises(SystemExit, match="format"):
            remote.add_machine(tmp_path / "app", target)


def test_tailscale_confirmation_link():
    stderr = b"# Tailscale SSH requires an additional check.\n# To authenticate, visit: https://login.tailscale.com/a/abc\n"
    assert remote.RemoteMachine.reason(stderr).endswith("https://login.tailscale.com/a/abc")


def test_every_file_needed_remotely_exists():
    package = remote.Path(remote.__file__).parent
    assert all((package / name).is_file() for name in remote.FILES)


async def test_dashboard_shows_the_machine(server, tmp_path):
    project = tmp_path / "app"
    (project / ".agentconvoy").mkdir()
    remote.machines_file(project).write_text(json.dumps([{"name": "server", "ssh": "s", "project": "~/my app"}]))
    append_event(events_file(server), {"type": "agent", "agent": "codex", "status": "active", "action": "x"})
    app = Dashboard(project)
    async with app.run_test(size=(124, 34)) as pilot:
        for _ in range(30):
            await pilot.pause(0.1)
            if app.machines[1].state.agent("codex").status == "active":
                break
        app.draw()
        await pilot.pause()
        assert "server" in app.export_screenshot()
        assert not app.machines[1].error
