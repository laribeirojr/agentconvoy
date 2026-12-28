"""Called by Claude Code and Codex hooks: translates each notice into dashboard events.

The main rule is to never get in the agent's way. Any failure here is swallowed (and noted
in ``.agentconvoy/hooks.log``) and the exit code is always 0. It only uses the standard library
so that it starts fast.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path

from .config import PROJECT_DIR
from .events import append_event, events_file
from .i18n import LANGUAGES, saved_language, set_language, t
from .state import ACTIVE, ERROR, FINISHED, IDLE, WAITING

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"}
QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
TEST_COMMAND = re.compile(
    r"\b(pytest|unittest|jest|vitest|mocha|rspec|phpunit|(cargo|go|dotnet|mix|bun|deno|make) test"
    r"|(npm|pnpm|yarn)( run)? test)\b"
)
# How much of the end of a Codex session file is searched for the latest token count.
CODEX_TAIL = 512 * 1024


def shorten(text: object, limit: int = 90) -> str:
    """The first line of ``text``, cut to ``limit`` characters."""
    lines = str(text or "").strip().splitlines()
    first = " ".join(lines[0].split()) if lines else ""
    return first if len(first) <= limit else first[: limit - 1] + "…"


def edited_files(tool_input: dict) -> list[str]:
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if path:
        return [Path(path).name]
    # Codex's apply_patch carries the paths inside the patch itself.
    found = re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", str(tool_input.get("command", "")), re.M)
    return [Path(name.strip()).name for name in found]


def describe(tool: str, tool_input: dict) -> str:
    """What the agent is doing, in a few words."""
    if tool in EDIT_TOOLS:
        return t("editing {files}", files=", ".join(edited_files(tool_input)) or t("files"))
    if tool == "Bash":
        return t("running: {command}", command=shorten(tool_input.get("command"), 60))
    if tool == "Read":
        return t("reading {file}", file=Path(str(tool_input.get("file_path", ""))).name)
    if tool in ("Grep", "Glob"):
        return t("searching the code")
    if tool in ("WebSearch", "WebFetch"):
        return t("searching the web")
    if tool in ("Task", "Agent"):
        return t("using a subagent: {description}", description=shorten(tool_input.get("description"), 50))
    return t("using {tool}", tool=tool)


def count_tests(output: str) -> tuple[int, int] | None:
    """(passed, total) from the summary of pytest, jest, vitest, cargo and similar tools."""
    output = re.sub(r"\x1b\[[0-9;]*m", "", output)
    summaries = [x for x in output.splitlines() if re.search(r"\b\d+ (passed|failed)\b", x)]
    cargo = [x for x in summaries if x.startswith("test result:")]
    # jest and vitest also summarize files; the "Tests" line is the one that matters.
    per_test = [x for x in summaries if re.match(r"\s*Tests\b", x)]
    lines = cargo or per_test[-1:] or summaries[-1:]
    if not lines:
        return None

    def add_up(word: str) -> int:
        return sum(int(n) for x in lines for n in re.findall(rf"\b(\d+) {word}\b", x))

    passed = add_up("passed")
    return passed, passed + add_up("failed") + add_up("errors?")


def find_worktree(project: Path, cwd: str) -> str:
    """Root of the worktree the agent is in; empty if it is the project itself."""
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = Path(r.stdout.strip()).resolve() if r.returncode == 0 else project
    if root == project or root in project.parents:
        return ""
    return os.path.relpath(root, project)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data))
    temporary.replace(path)  # simultaneous hooks never see a half-written file


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def claude_usage(data: dict, memory: Path) -> dict | None:
    """Add up the conversation's tokens, reading only the new part of the transcript."""
    transcript = Path(data["transcript_path"])
    if not transcript.exists():
        return None
    before = _read_json(memory)
    position, total, usages = before.get("position", 0), before.get("total", 0), before.get("usages", {})
    in_use = before.get("in_use", 0)
    if transcript.stat().st_size < position:
        position = 0
    with transcript.open("rb") as f:
        f.seek(position)
        new = f.read()
    new = new[: new.rfind(b"\n") + 1]
    for line in new.splitlines():
        if b'"usage"' not in line:
            continue
        try:
            record = json.loads(line)
            message = record["message"]
            usage, id_ = message["usage"], message["id"]
        except (ValueError, KeyError, TypeError):
            continue
        if record.get("type") != "assistant" or record.get("isSidechain"):
            continue
        spent = (
            (usage.get("input_tokens") or 0)
            + (usage.get("cache_creation_input_tokens") or 0)
            + (usage.get("output_tokens") or 0)
        )
        # One response spans several lines with the same id and usage: count it once.
        total += spent - usages.get(id_, 0)
        usages = {**usages, id_: spent}
        in_use = spent + (usage.get("cache_read_input_tokens") or 0)
    usages = dict(list(usages.items())[-20:])
    _write_json(memory, {"position": position + len(new), "total": total, "usages": usages, "in_use": in_use})
    if not total:
        return None
    event = {"tokens_total": total}
    if window := (data.get("context_window") or {}).get("context_window_size"):
        event["context"] = round(100 * in_use / window, 1)
    return event


def codex_usage(data: dict) -> dict | None:
    """Codex already stores the running total; the last record of the session file is enough."""
    if not data.get("transcript_path"):
        return None
    with open(data["transcript_path"], "rb") as f:
        f.seek(max(0, os.fstat(f.fileno()).st_size - CODEX_TAIL))
        lines = f.read().splitlines()
    for line in reversed(lines):
        if b'"token_count"' not in line:
            continue
        try:
            info = json.loads(line)["payload"]["info"]
            total = info["total_token_usage"]
            event = {"tokens_total": total["input_tokens"] - total["cached_input_tokens"] + total["output_tokens"]}
            if window := info.get("model_context_window"):
                event["context"] = round(100 * info["last_token_usage"]["total_tokens"] / window, 1)
            return event
        except (ValueError, KeyError, TypeError):
            continue
    return None


def translate(agent: str, data: dict, project: Path) -> list[dict]:
    """The dashboard events that correspond to one hook notice (token usage aside)."""
    name = data.get("hook_event_name")
    tool, tool_input = data.get("tool_name", ""), data.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    from_subagent = bool(data.get("agent_id"))

    def status(value: str, action: str = "", **extra: str) -> dict:
        return {"type": "agent", "agent": agent, "status": value, "action": action, **extra}

    def say(text: str) -> dict:
        return {"type": "activity", "agent": agent, "text": text}

    if name == "SessionStart":
        if data.get("source") == "compact":  # happens in the middle of the work
            return []
        return [status(IDLE, worktree=find_worktree(project, data["cwd"])), say(t("opened a session"))]
    if name == "UserPromptSubmit":
        return [
            status(ACTIVE, t("thinking"), worktree=find_worktree(project, data["cwd"])),
            say(t("received: {prompt}", prompt=shorten(data.get("prompt")))),
        ]
    if name == "PreToolUse" and not from_subagent:
        if tool in QUESTION_TOOLS:
            return [status(WAITING, t("your answer")), say(t("is waiting for your answer"))]
        return [status(ACTIVE, describe(tool, tool_input))]
    if name in ("PostToolUse", "PostToolUseFailure"):
        events = [] if from_subagent else [status(ACTIVE, t("thinking"))]
        if tool in EDIT_TOOLS and name == "PostToolUse":
            events += [say(t("edited {file}", file=file)) for file in edited_files(tool_input)]
        if tool == "Bash" and TEST_COMMAND.search(str(tool_input.get("command", ""))):
            response = data.get("tool_response", data.get("error", ""))
            if isinstance(response, dict):
                response = f"{response.get('stdout', '')}\n{response.get('stderr', '')}"
            if counts := count_tests(str(response)):
                passed, total = counts
                events += [
                    {"type": "tests", "passed": passed, "total": total},
                    say(t("{passed} of {total} tests passing", passed=passed, total=total)),
                ]
        return events
    if name == "PermissionRequest":
        request = describe(tool, tool_input)
        return [status(WAITING, t("your permission")), say(t("asks for permission ({request})", request=request))]
    if name == "Notification" and data.get("notification_type") == "permission_prompt":
        # Some auto mode requests only arrive this way, without a PermissionRequest.
        return [status(WAITING, t("your permission"))]
    if name == "SubagentStart":
        return [say(t("called the subagent {name}", name=data.get("agent_type") or "").strip())]
    if name == "Stop":
        last = shorten(data.get("last_assistant_message"))
        text = t("finished: {message}", message=last) if last else t("finished")
        return [status(IDLE, text, reason=FINISHED), say(text)]
    if name == "StopFailure":
        return [status(ERROR, t("the response failed")), say(t("stopped because of an error"))]
    if name == "Interrupt":
        return [status(IDLE), say(t("was interrupted"))]
    if name == "SessionEnd":
        return [status(IDLE), say(t("closed the session"))]
    return []


def handle_hook(cli: str, agent: str, project: Path, data: dict) -> None:
    path = events_file(project)
    for event in translate(agent, data, project):
        append_event(path, event)
    if data.get("hook_event_name") in ("PostToolUse", "PostToolUseFailure", "Stop", "Interrupt", "SessionEnd"):
        session = re.sub(r"[^\w-]", "", data["session_id"])
        memory = path.parent / "sessions" / f"{session}.json"
        usage = claude_usage(data, memory) if cli == "claude" else codex_usage(data)
        if usage:
            append_event(path, {"type": "usage", "agent": agent, "session": session, **usage})


def handle_status_line(agent: str, project: Path, data: dict) -> str:
    """Claude Code's status line, the only source of cost. Returns the text to show in it."""
    cost = (data.get("cost") or {}).get("total_cost_usd") or 0
    session = re.sub(r"[^\w-]", "", data["session_id"])
    path = events_file(project)
    memory = path.parent / "sessions" / f"{session}-cost.json"
    if cost and _read_json(memory).get("cost") != cost:  # runs very often; only log changes
        append_event(path, {"type": "usage", "agent": agent, "session": session, "cost_total": cost})
        _write_json(memory, {"cost": cost})
    return f"{(data.get('model') or {}).get('display_name', 'Claude')} · ${cost:.2f} · AgentConvoy"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("cli", choices=["claude", "claude-status-line", "codex"])
    parser.add_argument("agent")
    parser.add_argument("project", type=Path)
    parser.add_argument("--lang", choices=LANGUAGES, default="en")
    args = parser.parse_args()
    output = "{}" if args.cli == "codex" else ""  # Codex requires JSON for some events
    try:
        # The language chosen in the dashboard wins; --lang is what was in use at install
        # time and is the only source on remote machines.
        set_language(saved_language() or args.lang)
        data = json.load(sys.stdin)
        if args.cli == "claude-status-line":
            output = handle_status_line(args.agent, args.project, data)
        else:
            handle_hook(args.cli, args.agent, args.project, data)
    except Exception:
        try:
            with (args.project / PROJECT_DIR / "hooks.log").open("a") as f:
                f.write(traceback.format_exc() + "\n")
        except OSError:
            pass
    if output:
        print(output)


if __name__ == "__main__":
    main()
