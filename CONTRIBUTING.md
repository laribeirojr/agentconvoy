# Contributing to AgentConvoy

Thanks for your interest! AgentConvoy is a small project and every bug report, idea and pull request helps.

## Ways to help

- **Report a bug** or **suggest a feature** using the [issue forms](https://github.com/laribeirojr/agentconvoy/issues/new/choose).
- **Improve the docs**, including this file, when something was not clear to you.
- **Add a translation** (see below).
- **Support another agent CLI.** If it has hooks, `hook_handler.py` and `hooks.py` are the place to start.

For larger changes, please open an issue first so we can agree on the approach before you spend time on it.

## Development setup

You need Python 3.11+, [uv](https://docs.astral.sh/uv/), git and tmux.

```bash
git clone https://github.com/laribeirojr/agentconvoy
cd agentconvoy
uv sync
uv run agentconvoy --demo
```

Run the checks before opening a pull request:

```bash
uv run ruff check .
uv run pytest
uv run python scripts/check_translations.py
```

The tests use real git and tmux, but fake agent CLIs, a fake `ssh` that runs commands locally and a local HTTP server instead of ntfy. Tests that need tmux are skipped when it is missing.

## Project layout

```
src/agentconvoy/
  cli.py            command line
  config.py         agents and project name (.agentconvoy/config.json)
  events.py         the append-only event log
  state.py          turns events into what the screen shows
  hook_handler.py   called by the agent CLIs' hooks
  hooks.py          installs and removes those hooks
  machine.py        a machine: tmux sessions, git, events
  remote.py         a machine reached over SSH
  dispatch.py       sends a task to an agent in a new worktree
  notify.py         desktop and phone notifications
  demo.py           simulated data for --demo
  i18n.py           translations (locales/*.json)
  ui/               the Textual interface
```

Some modules are copied to remote machines and run there with whatever Python the system has, so they must work on **Python 3.9** and use only the standard library. They are listed in `remote.FILES`.

## Guidelines

- **Everything clickable.** Every new action needs both a mouse target and a keyboard shortcut.
- **Always show the machine.** When several machines are connected, every agent line must say where it runs.
- **Never get in the agent's way.** The hook handler must stay fast and must never fail; errors go to `.agentconvoy/hooks.log`.
- **Comments explain why**, not what. Keep them short.
- **Tests** for every behavior change.

## Translations

English is the source language: the English text itself is the key. Each other language is a JSON file in `src/agentconvoy/locales/`, named by its code (for example `es.json`), mapping English text to the translation.

1. Copy `pt-BR.json` to the new file and translate the values, keeping every `{placeholder}`.
2. Add the language to `LANGUAGES` in `i18n.py`.
3. Run `uv run python scripts/check_translations.py`, which reports missing, unused or broken entries.

When you add or change interface text in the code, wrap it in `t("...")` and add it to every locale file.

## Commits and pull requests

- Keep each pull request focused on one change.
- Describe what changed and why, and how you tested it.
- Add a line to the `Unreleased` section of `CHANGELOG.md` when users would notice the change.

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
