# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-29

### Added

- Antigravity CLI (`agy`) support: `--install-hooks` now also writes `.agents/hooks.json`, so Antigravity reports its status, current action, activity, edited files, test results and how each turn ended (finished, cancelled or failed).
- Screen reading for Antigravity: its permission dialogs, questions and folder trust prompt have no hook, so the dashboard reads the bottom of its tmux terminal and shows it as waiting, with a notification. Without hooks installed, the screen alone tells when it works, waits and finishes.
- Tasks sent to Antigravity carry the hooks into the new worktree.

## [0.1.0] - 2026-12-28

First public version.

### Added

- Three-column terminal dashboard for Claude Code, Codex and Antigravity: sessions, current work, plan, activity, agents, tests and cost.
- Claude Code and Codex hooks that report status, actions, permission requests, tokens, context use, tests and (for Claude Code) cost.
- Sending tasks: a new git worktree and branch per task, with the agent opened in it and the task already sent.
- Real agent terminals in a dedicated tmux server, with pause, resume and stop.
- Multiple machines over SSH, ideally through Tailscale, with a setup script for Linux, macOS and WSL.
- Desktop notifications and phone notifications through ntfy when an agent waits, finishes or fails.
- Full mouse support, with a keyboard shortcut for every action.
- English and Brazilian Portuguese interface.
- Demo mode (`--demo`).

[Unreleased]: https://github.com/laribeirojr/agentconvoy/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/laribeirojr/agentconvoy/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/laribeirojr/agentconvoy/releases/tag/v0.1.0
