"""List the interface texts and check that every language translates all of them.

Run with ``python scripts/check_translations.py``. It exits with an error when a
translation is missing, unused or has different {placeholders} than the English text.
"""

from __future__ import annotations

import ast
import json
import string
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "agentconvoy"


def english_texts() -> set[str]:
    """Every literal passed to t() or mark() in the package, plus the footer labels."""
    found = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            first = node.args[0]
            if name in ("t", "mark") and isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.add(first.value)
            # Dashboard.BUTTONS holds labels that are translated when drawn.
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign) and any(getattr(t_, "id", "") == "BUTTONS" for t_ in node.targets):
                found.update(elt.elts[1].value for elt in node.value.elts)
    return found


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def problems() -> list[str]:
    texts = english_texts()
    found = []
    for path in sorted((PACKAGE / "locales").glob("*.json")):
        catalog = json.loads(path.read_text(encoding="utf-8"))
        found += [f"{path.name}: missing {text!r}" for text in sorted(texts - catalog.keys())]
        found += [f"{path.name}: unused {text!r}" for text in sorted(catalog.keys() - texts)]
        found += [
            f"{path.name}: placeholders differ in {text!r}"
            for text, translation in catalog.items()
            if text in texts and placeholders(text) != placeholders(translation)
        ]
    return found


if __name__ == "__main__":
    if "--list" in sys.argv:
        print(json.dumps(sorted(english_texts()), indent=1, ensure_ascii=False))
    else:
        issues = problems()
        print("\n".join(issues) or "All translations are complete.")
        sys.exit(bool(issues))
