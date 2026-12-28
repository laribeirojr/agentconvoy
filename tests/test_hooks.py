import json
import subprocess
import sys

import pytest

from agentconvoy import hook_handler, hooks
from agentconvoy.config import DEFAULT_AGENTS
from agentconvoy.events import EventReader, events_file
from agentconvoy.state import State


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


@pytest.mark.parametrize("output, expected", [
    ("==== 2 failed, 3 passed, 1 error in 0.10s ====", (3, 6)),
    ("Test Suites: 1 passed, 1 total\nTests:       1 failed, 5 passed, 6 total", (5, 6)),
    (" Test Files  2 passed (2)\n      Tests  7 passed (7)\n", (7, 7)),
    ("test result: ok. 4 passed; 0 failed;\ntest result: FAILED. 1 passed; 2 failed;", (5, 7)),
    ("\x1b[32m9 passed\x1b[0m in 1s", (9, 9)),
    ("nothing here", None),
])
def test_count_tests(output, expected):
    assert hook_handler.count_tests(output) == expected


def test_only_test_commands_count_tests(project):
    base = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": "3 passed"}

    def types(command):
        return [e["type"] for e in hook_handler.translate("a", {**base, "tool_input": {"command": command}}, project)]

    assert "tests" in types("uv run pytest -q")
    assert "tests" in types("cd x && npm test")
    assert "tests" not in types("cat log.txt")


def test_codex_patch_and_subagent(project):
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n*** Add File: b.py\n+x\n*** End Patch"
    notice = {"hook_event_name": "PostToolUse", "tool_name": "apply_patch", "tool_input": {"command": patch}}
    texts = [e.get("text") for e in hook_handler.translate("codex", notice, project)]
    assert texts == [None, "edited a.py", "edited b.py"]
    # A subagent must not change the main agent's status.
    assert hook_handler.translate("claude", {**notice, "hook_event_name": "PreToolUse", "agent_id": "x"}, project) == []


def test_stop_is_marked_as_finished(project):
    events = hook_handler.translate("claude", {"hook_event_name": "Stop", "last_assistant_message": "Done."}, project)
    assert events[0] == {"type": "agent", "agent": "claude", "status": "idle", "action": "finished: Done.", "reason": "finished"}


def test_claude_tokens_are_not_counted_twice(project, tmp_path):
    transcript = tmp_path / "t.jsonl"
    usage = {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 1000, "output_tokens": 5}

    def line(id_, **extra):
        return json.dumps({"type": "assistant", "message": {"id": id_, "usage": usage}, **extra}) + "\n"

    notice = {
        "hook_event_name": "Stop", "session_id": "s", "transcript_path": str(transcript),
        "context_window": {"context_window_size": 10350},
    }
    transcript.write_text(line("m1") + line("m1") + line("sub", isSidechain=True))
    hook_handler.handle_hook("claude", "claude", project, notice)
    with transcript.open("a") as f:
        f.write(line("m1") + line("m2") + line("m3")[:30])  # the last line is still being written
    hook_handler.handle_hook("claude", "claude", project, notice)
    hook_handler.handle_hook("claude", "claude", project, notice)
    agent = state_of(project).agent("claude")
    assert agent.tokens_since(None) == 70 and agent.context == 10.0


def test_cost_is_cumulative_and_may_arrive_out_of_order(project):
    for value in (0.5, 0.5, 1.25, 0.9):
        hook_handler.handle_status_line("claude", project, {"session_id": "s", "cost": {"total_cost_usd": value}})
    assert sum(v for _, v in state_of(project).agent("claude").costs) == 1.25


def test_hook_handler_never_fails(project):
    for stdin in ("garbage", "[]", '{"hook_event_name": "Stop"}'):
        r = subprocess.run(
            [sys.executable, "-m", "agentconvoy.hook_handler", "codex", "codex", str(project)],
            input=stdin, capture_output=True, text=True,
        )
        assert (r.returncode, r.stdout, r.stderr) == (0, "{}\n", "")


def test_hook_handler_speaks_the_install_language(project):
    stdin = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "oi", "cwd": str(project)})
    subprocess.run(
        [sys.executable, "-m", "agentconvoy.hook_handler", "codex", "codex", str(project), "--lang", "pt-BR"],
        input=stdin, capture_output=True, text=True, check=True,
    )
    assert state_of(project).activity[-1][2] == "recebeu: oi"


def test_install_keeps_others_repeats_and_removes(project):
    path = project / ".claude" / "settings.local.json"
    path.parent.mkdir()
    original = {
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.sh"}]}]},
    }
    path.write_text(json.dumps(original))
    hooks.install(project, DEFAULT_AGENTS)
    once = path.read_text()
    hooks.install(project, DEFAULT_AGENTS)
    assert path.read_text() == once
    data = json.loads(once)
    assert data["permissions"] == original["permissions"] and len(data["hooks"]["Stop"]) == 2
    assert "statusLine" in data and (project / ".codex" / "hooks.json").exists()
    hooks.remove(project)
    assert json.loads(path.read_text()) == original
    assert not (project / ".codex" / "hooks.json").exists()


def test_the_users_status_line_is_kept(project, tmp_path):
    (tmp_path / "personal").mkdir()
    (tmp_path / "personal" / "settings.json").write_text('{"statusLine": {"type": "command", "command": "x"}}')
    messages = hooks.install(project, DEFAULT_AGENTS)
    assert "statusLine" not in json.loads((project / ".claude" / "settings.local.json").read_text())
    assert any("cost will not be shown" in m for m in messages)


def test_invalid_json_is_left_alone(project):
    (project / ".codex").mkdir()
    (project / ".codex" / "hooks.json").write_text("{broken")
    with pytest.raises(SystemExit):
        hooks.install(project, DEFAULT_AGENTS)
    assert (project / ".codex" / "hooks.json").read_text() == "{broken"
    assert not (project / ".claude").exists()
