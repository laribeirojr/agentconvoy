"""Installs and removes the Claude Code, Codex and Antigravity CLI hooks in a project."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_DIR, Agent
from .i18n import current_language, t

# Present in every command we install, which is how we recognize our own hooks later.
MARKER = "agentconvoy.hook_handler"
COMMON_EVENTS = [
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
    "SubagentStart", "Stop", "Interrupt", "SessionEnd",
]
HOOK_EVENTS = {
    "claude": [*COMMON_EVENTS, "PostToolUseFailure", "StopFailure", "Notification"],
    "codex": COMMON_EVENTS,
}
# Antigravity CLI (agy) has no event for permission requests or questions in the terminal:
# screen.py watches its terminal for those.
AGY_EVENTS = ["SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"]
AGY_TOOL_EVENTS = {"PreToolUse", "PostToolUse"}
# agy's hooks.json maps a name of our choosing to the events, instead of a "hooks" key.
AGY_GROUP = "agentconvoy"
HOOK_FILES = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json", "agy": ".agents/hooks.json"}
# Machine-specific files inside PROJECT_DIR. config.json is left out: it can be versioned.
IGNORED = [".gitignore", "events.jsonl", "sessions/", "hooks.log", "machines.json", "worktrees/"]


def _hook_command(mode: str, agent: str, project: Path, *extra: str) -> str:
    # Replaces the current folder with ours in the module search path, so that a file in
    # the project cannot pass for a Python module. (-P would do it, but only on 3.11+.)
    root = str(Path(__file__).resolve().parents[1])
    code = f"import sys; sys.path[0] = {root!r}; from {MARKER} import main; main()"
    return shlex.join([sys.executable, "-c", code, mode, agent, str(project), *extra, "--lang", current_language()])


def _git(project: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=project, capture_output=True, text=True).stdout
    except FileNotFoundError:
        return ""


def _add_lines(path: Path, lines: list[str]) -> None:
    current = path.read_text() if path.exists() else ""
    missing = [x for x in lines if x not in current.splitlines()]
    if missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        separator = "" if not current or current.endswith("\n") else "\n"
        path.write_text(current + separator + "\n".join(missing) + "\n")


def ignore_in_git(project: Path, paths: list[str]) -> None:
    """Ignore the paths in this clone only, without touching the project's .gitignore."""
    if output := _git(project, "rev-parse", "--show-prefix", "--git-path", "info/exclude"):
        prefix, exclude = output.split("\n")[:2]
        _add_lines(project / exclude, [f"/{prefix}{p}" for p in paths])


def ignore_own_files(project: Path) -> None:
    """Keep what the dashboard writes in PROJECT_DIR out of git."""
    _add_lines(project / PROJECT_DIR / ".gitignore", IGNORED)


def _read(path: Path, cli: str = "claude") -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except ValueError as error:
        raise SystemExit(t("{path} has invalid JSON, so it was left alone: {error}", path=path, error=error)) from error
    groups = (data.values() if cli == "agy" else [data.get("hooks", {})]) if isinstance(data, dict) else [None]
    if not all(isinstance(x, dict) for x in groups):
        raise SystemExit(t("{path} does not have the expected format, so it was left alone.", path=path))
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _without_ours(data: dict, cli: str = "claude") -> dict:
    """Remove only what we installed, preserving everyone else's hooks."""
    if cli == "agy":
        return {name: group for name, group in data.items() if MARKER not in json.dumps(group)}
    hooks = {}
    for event, groups in data.get("hooks", {}).items():
        remaining = []
        for group in groups:
            others = [h for h in group.get("hooks", []) if MARKER not in str(h.get("command", ""))]
            if others:
                remaining.append({**group, "hooks": others})
        if remaining:
            hooks[event] = remaining
    clean = {k: v for k, v in data.items() if k != "hooks"}
    if hooks:
        clean["hooks"] = hooks
    if MARKER in str(clean.get("statusLine", "")):
        del clean["statusLine"]
    return clean


def _has_status_line(project: Path) -> bool:
    personal = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return any("statusLine" in _read(p) for p in (personal / "settings.json", project / ".claude" / "settings.json"))


def _agents_by_cli(agents: list[Agent]) -> dict[str, str]:
    """Which agent belongs to each supported CLI, going by the command that opens it."""
    found: dict[str, str] = {}
    for agent in agents:
        program = Path(shlex.split(agent.command)[0]).name
        if program in HOOK_FILES:
            found.setdefault(program, agent.id)
    return found


def _agy_hooks(agent: str, project: Path) -> dict:
    hooks: dict[str, list] = {}
    for event in AGY_EVENTS:
        # agy does not say which event called the hook in every version, so the command does.
        handler = {"type": "command", "command": _hook_command("agy", agent, project, "--event", event), "timeout": 5}
        hooks[event] = [{"matcher": "*", "hooks": [handler]}] if event in AGY_TOOL_EVENTS else [handler]
    return hooks


def install(project: Path, agents: list[Agent]) -> list[str]:
    """Install the hooks, replacing any previous version. Returns messages for the user."""
    clis = _agents_by_cli(agents)
    # Read everything before writing: if any file is invalid, nothing changes.
    current = {cli: _without_ours(_read(project / HOOK_FILES[cli], cli), cli) for cli in clis}
    own_status_line = "claude" in clis and ("statusLine" in current["claude"] or _has_status_line(project))
    messages = []
    for cli, agent in clis.items():
        data = current[cli]
        if cli == "agy":
            data[AGY_GROUP] = _agy_hooks(agent, project)
            _write(project / HOOK_FILES[cli], data)
            messages.append(t("✓ {cli}: hooks installed in {file}", cli=cli, file=HOOK_FILES[cli]))
            continue
        hooks = data.setdefault("hooks", {})
        for event in HOOK_EVENTS[cli]:
            # Codex caps these two at 3 s and warns on screen if we ask for more.
            timeout = 3 if event in ("SessionEnd", "Interrupt") else 5
            hook = {"type": "command", "command": _hook_command(cli, agent, project), "timeout": timeout}
            hooks.setdefault(event, []).append({"hooks": [hook]})
        if cli == "claude" and not own_status_line:
            data["statusLine"] = {"type": "command", "command": _hook_command("claude-status-line", agent, project)}
        _write(project / HOOK_FILES[cli], data)
        messages.append(t("✓ {cli}: hooks installed in {file}", cli=cli, file=HOOK_FILES[cli]))
    if own_status_line:
        messages.append(t("! claude: you already have a status line and it was kept; cost will not be shown"))
    if "codex" in clis:
        # In a worktree, Codex only uses the main project's hooks if a .codex folder exists.
        for line in _git(project, "worktree", "list", "--porcelain").splitlines():
            folder = Path(line.removeprefix("worktree "))
            if line.startswith("worktree ") and folder.is_dir():
                (folder / ".codex").mkdir(exist_ok=True)
        messages.append(t("! codex: it will ask you to review the hooks when it opens; they only run once approved"))
    if "agy" in clis:
        messages.append(t("! agy: hooks only run in folders you trust when Antigravity asks"))
    # These files contain paths of this machine and must not reach the repository.
    ignore_in_git(project, [HOOK_FILES[cli] for cli in clis])
    ignore_own_files(project)
    return messages


def remove(project: Path) -> list[str]:
    messages = []
    for cli, name in HOOK_FILES.items():
        path = project / name
        data = _read(path, cli)
        clean = _without_ours(data, cli)
        if clean == data:
            continue
        if clean:
            _write(path, clean)
        else:
            path.unlink()
        messages.append(t("✓ {cli}: hooks removed from {file}", cli=cli, file=name))
    return messages or [t("This project has no AgentConvoy hooks.")]
