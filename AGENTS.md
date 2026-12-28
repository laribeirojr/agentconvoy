# Notes for AI coding agents

Read [CONTRIBUTING.md](CONTRIBUTING.md) first; it applies to you too. In short:

- Run `uv run ruff check .`, `uv run pytest` and `uv run python scripts/check_translations.py` before finishing.
- Modules listed in `remote.FILES` run on remote machines with Python 3.9 and only the standard library.
- Wrap every piece of interface text in `t("...")` and add it to each file in `src/agentconvoy/locales/`.
- Every action needs a mouse target and a keyboard shortcut, and agent lines must name their machine.
- The hook handler must never fail or slow the agent down.
