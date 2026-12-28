"""Interface translations.

English is the source language: the English text itself is the lookup key. Each other
language is a JSON file in ``locales/`` mapping English text to its translation, and
anything missing falls back to English. This module only needs the standard library
because it is also copied to remote machines.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

LOCALES = Path(__file__).with_name("locales")
# The code of every available language and the name it goes by in that language.
LANGUAGES = {"en": "English", "pt-BR": "Português"}

_language = "en"
_catalog: dict[str, str] = {}


def user_config_dir() -> Path:
    """Where personal preferences live, outside any project."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "agentconvoy"


def match_language(code: str) -> str | None:
    """Map codes such as ``pt_BR.UTF-8`` or ``pt`` to an available language."""
    code = code.partition(".")[0].replace("_", "-").lower()
    for available in LANGUAGES:
        if code and available.lower().split("-")[0] == code.split("-")[0]:
            return available
    return None


def saved_language() -> str | None:
    """The language chosen in the dashboard, if any."""
    try:
        settings = json.loads((user_config_dir() / "settings.json").read_text(encoding="utf-8"))
        return match_language(str(settings["language"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_language(code: str) -> None:
    path = user_config_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"language": code}, indent=2) + "\n", encoding="utf-8")


def detect_language() -> str:
    """Environment variable first, then the saved choice, then the system locale."""
    explicit = match_language(os.environ.get("AGENTCONVOY_LANG", "")) or saved_language()
    if explicit:
        return explicit
    system = next((v for k in ("LC_ALL", "LC_MESSAGES", "LANG") if (v := os.environ.get(k))), "")
    return match_language(system) or "en"


def set_language(code: str) -> None:
    global _language, _catalog
    _catalog = {} if code == "en" else json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))
    _language = code


def current_language() -> str:
    return _language


def t(message: str, /, **values: object) -> str:
    """Translate ``message`` and fill in its ``{placeholders}``."""
    text = _catalog.get(message, message)
    return text.format(**values) if values else text


def mark(message: str) -> str:
    """Mark text that is stored now and translated with ``t`` only when displayed."""
    return message
