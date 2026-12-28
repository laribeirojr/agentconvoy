"""Per-project configuration: which agents exist and what the project is called."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .i18n import mark, t

# Everything the dashboard stores inside a project goes in this folder.
PROJECT_DIR = ".agentconvoy"
MAX_NAME_LENGTH = 15


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    role: str
    command: str
    color: str


DEFAULT_AGENTS = [
    Agent("claude", "Claude Code", mark("plan / review"), "claude", "#e8936a"),
    Agent("codex", "Codex", mark("implement"), "codex", "#6cb6ff"),
    Agent("antigravity", "Antigravity", mark("UI / browser"), "agy", "#b79bf5"),
]

# The plan created by "Note only". Each step belongs to a stage of the workflow.
DEFAULT_PLAN = [
    {"id": "plan", "stage": mark("Plan"), "agent": "claude", "title": mark("plan and architecture")},
    {"id": "tests", "stage": mark("Test"), "agent": "claude", "title": mark("tests before code")},
    {"id": "code", "stage": mark("Implement"), "agent": "codex", "title": mark("implement until tests pass")},
    {"id": "ui", "stage": mark("Validate"), "agent": "antigravity", "title": mark("check the UI in the browser")},
    {"id": "review", "stage": mark("Review"), "agent": "claude", "title": mark("final review")},
]


def _config_file(project: Path) -> Path:
    return project / PROJECT_DIR / "config.json"


def _read(project: Path) -> dict:
    path = _config_file(project)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=error)) from error
    if not isinstance(data, dict):
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=t("expected an object")))
    return data


def load_agents(project: Path) -> list[Agent]:
    """The agents defined in the project's config.json, or the three defaults."""
    data = _read(project)
    if "agents" not in data:
        return list(DEFAULT_AGENTS)
    path = _config_file(project)
    try:
        agents = [Agent(**item) for item in data["agents"]]
    except TypeError as error:
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=error)) from error
    if not agents:
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=t("no agents defined")))
    return agents


def validate_name(name: str) -> str:
    """Return the name ready to be stored, or raise ValueError explaining the problem."""
    name = unicodedata.normalize("NFC", name.strip())
    if not name:
        raise ValueError(t("Type a name."))
    if len(name.split()) > 1:
        raise ValueError(t("Use a single word, without spaces."))
    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(t("Use at most {limit} characters (this has {count}).", limit=MAX_NAME_LENGTH, count=len(name)))
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError(t("Use only letters, numbers, hyphens and underscores."))
    return name


def project_name(project: Path) -> str:
    """The chosen name or, without one, the folder name cut to fit."""
    try:
        return validate_name(str(_read(project).get("name", "")))
    except ValueError:
        return project.name[:MAX_NAME_LENGTH] or "project"


def save_project_name(project: Path, name: str) -> str:
    name, path = validate_name(name), _config_file(project)
    data = {**_read(project), "name": name}
    path.parent.mkdir(exist_ok=True)
    temporary = path.with_name("config.json.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)
    return name
