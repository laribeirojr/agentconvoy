<p align="center">
  <img src="docs/images/logo-cartoon.png" alt="AgentConvoy: three robots driving trucks behind a leader with a terminal flag" width="640">
</p>

<p align="center">
  <b>Lead a convoy of AI coding agents from one terminal.</b><br>
  Claude Code, Codex and Antigravity side by side, on one machine or many.
</p>

<p align="center">
  <a href="https://github.com/laribeirojr/agentconvoy/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/laribeirojr/agentconvoy/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

![AgentConvoy in demo mode](docs/images/dashboard.png)

AgentConvoy is a terminal dashboard for people who run several AI coding agents at once. It shows what each agent is doing, which one is waiting for you, how the tests are going and how much it all costs, and it lets you hand out tasks and jump into any agent's terminal with a click.

> **Status: alpha.** It works day to day with Claude Code and Codex. Antigravity support is new in 0.2.0 and has only been tested against a simulated `agy` so far. Feedback and bug reports are very welcome.

## Features

- **One screen for every agent.** Status, current action, context use, tokens and cost for Claude Code, Codex and Antigravity, fed automatically by the agents' own hooks.
- **Knows when Antigravity is waiting for you.** Antigravity CLI has no hook for its permission dialogs and questions, so AgentConvoy reads its terminal to spot them. See [Antigravity CLI](docs/antigravity.md).
- **Send tasks.** Write a task, pick the agent and the machine, and AgentConvoy creates a git worktree on a new branch, opens the agent there and sends the task.
- **Many machines.** Follow and control agents on other computers over SSH, ideally through [Tailscale](https://tailscale.com). Every line says which machine it came from.
- **Real terminals.** Each agent runs in its own tmux session. Open it, type to it, and press `F12` to come back; the agent keeps running.
- **Notifications** on your computer and phone (through [ntfy](https://ntfy.sh)) when an agent waits for you, finishes or fails.
- **Mouse first.** Everything is clickable, and everything has a keyboard shortcut too.
- **English and Brazilian Portuguese.** Press `l` to switch.

## Requirements

- Linux or macOS (on Windows, use WSL)
- Python 3.11 or newer
- `tmux` and `git` (recommended; without tmux the agent takes over the screen)
- The agent CLIs you want to use: [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Codex](https://github.com/openai/codex), Antigravity (`agy`)

## Installation

With [uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/laribeirojr/agentconvoy
```

Or with pipx: `pipx install git+https://github.com/laribeirojr/agentconvoy`. Once it is published on PyPI, `uv tool install agentconvoy` will work too.

## Quick start

Try it without any agent first. The demo simulates a task split across three machines for about a minute:

```bash
agentconvoy --demo
```

Then connect a real project, once per project:

```bash
cd ~/my-project
agentconvoy --install-hooks
agentconvoy
```

## Connecting the agents

`--install-hooks` adds AgentConvoy's hooks to `.claude/settings.local.json`, `.codex/hooks.json` and `.agents/hooks.json` (Antigravity), keeping any hooks and settings you already have. `--remove-hooks` undoes it.

- **Codex** shows "Hooks need review" the next time it opens. The hooks only run after you approve them.
- **Claude Code** sessions that are already open may need a restart.
- **Antigravity** only runs workspace hooks in folders you trust. Answer its trust question in the agent's terminal (the dashboard shows it as waiting).
- **Worktrees** work and show up in the main project's dashboard. If you create a worktree later, run `--install-hooks` again because of Codex.
- **If you move or reinstall AgentConvoy**, run `--install-hooks` again: the hooks store its path.

| In the dashboard | Claude Code | Codex | Antigravity |
|---|---|---|---|
| Status, current action, activity | yes | yes | yes |
| Permission requests and questions | yes | yes | yes, read from its terminal |
| Tokens and context | yes | yes | not reported |
| Tests | yes | yes | yes |
| Cost | yes, as estimated by Claude Code | not reported (shown as "—") | not reported (shown as "—") |

- Tokens exclude cache reads and Claude Code subagents.
- Cost comes from Claude Code's status line. If you already use your own status line, it is kept and cost is not shown.
- Test results are read from the summary of pytest, jest, vitest, cargo and similar tools whenever an agent runs them.
- `.agentconvoy/events.jsonl` keeps the start of your prompts and of the agents' answers. It stays on your machine and out of git.

If something does not show up, look at `.agentconvoy/hooks.log`.

## Sending a task

![Sending a task](docs/images/new-task.png)

Click **New** (or press `n`), write the task and choose the agent and the machine. **Send** does the rest on that machine:

1. creates the branch `task/short-name` and a worktree in `.agentconvoy/worktrees/short-name`, from the project's latest commit (uncommitted changes are not included);
2. opens the agent in that folder with the task already sent;
3. adds the task to the plan, with the agent and the machine. Click it to mark it as done.

- `Enter` sends; `Shift+Enter` or `Ctrl+J` adds a new line. **Note only** creates a task with the default plan without sending anything.
- **The first time, the agent may stop at a question** such as "trust this folder?" or "review the hooks". Click **Terminal** to answer it. If the agent shows no sign of life in 25 seconds, the dashboard tells you.
- Each agent has one terminal per machine. If one is already open, the dashboard asks before closing it.
- The project must be a git repository with at least one commit, and the machine needs tmux.
- AgentConvoy never merges or deletes worktrees. When you no longer need one: `git worktree remove .agentconvoy/worktrees/short-name`.

## Notifications

AgentConvoy tells you when an agent **waits for you, finishes or stops with an error**, naming the agent and the machine. Click **Alerts** (or press `a`) to turn them on and off and to test them.

- **On the computer:** on by default. Linux uses `notify-send`; macOS uses the system notifications. WSL usually has no notifications, so use your phone.
- **On the phone:** off by default. It uses [ntfy](https://ntfy.sh), which is free and needs no account. AgentConvoy picks a random topic and you subscribe to it in the app. A notice carries only the agent, machine and project names and what happened. Anyone who knows the topic can read it, so keep it to yourself.
- **The dashboard must be open**, even in the background. Notices also arrive while you are inside an agent's terminal.
- They rely on the agents' hooks, plus the terminal reading for Antigravity. Without hooks, Antigravity's notices come from its terminal alone.

Settings live in `~/.config/agentconvoy/notifications.json`, outside the project. To use your own ntfy server, change the address in the dialog; if it needs authentication, fill in `token` in that file.

## Multiple machines

AgentConvoy shows and controls agents on other machines over SSH, preferably through Tailscale. See the [step-by-step guide](docs/multiple-machines.md). In short:

```bash
bash scripts/setup-machine.sh --name server        # on each machine
agentconvoy --add-machine user@server:~/my-app      # on the dashboard machine
```

- The left column groups agents by machine, and every line in "Now" and "Activity" says where it happened.
- Inside an agent's terminal, the bottom bar shows the agent and the machine.
- The task and plan are those of the machine where the dashboard is open.
- If the connection drops, the agent keeps running on the other machine, and the dashboard picks it up again when the connection returns.
- Machines do not sync files with each other; use git for that.

## Mouse and keyboard

| Mouse | Key | What it does |
|---|---|---|
| click an agent | `↑` `↓` | selects the agent |
| double-click an agent, or **Terminal** | `Enter` | opens the agent's real terminal |
| **Back to dashboard**, in the terminal's bottom bar | `F12` | comes back; the agent keeps running |
| click a machine's name | | selects the machine; if it is unreachable, shows why and retries |
| click the project name | `r` | renames the project |
| click a worktree | | shows its changes |
| click a plan step | | changes the step's status |
| **Diff** | `d` | shows uncommitted changes in the agent's folder |
| **Pause** | `p` | freezes the agent; again, unfreezes it. In the demo, pauses the simulation |
| **Stop** | `Ctrl+C` | closes the agent's terminal, after asking |
| **New** | `n` | writes a task and sends it to the agent and machine you choose |
| **Alerts** | `a` | turns notifications on and off and tests them |
| **EN** / **PT** | `l` | switches the interface language |
| **Quit** | `q` | closes the dashboard; the agents keep running |

Pause and Stop only act on terminals opened by the dashboard. A long pause may break a response the agent was receiving.

Terminals live in a separate tmux server that does not touch your `~/.tmux.conf`. If you open the dashboard inside your own tmux, mouse support needs `set -g mouse on` there. To select text with the mouse, hold `Shift` (`Option` in iTerm2).

## Configuration

**Project name.** A short name shown at the top, next to each agent and in the terminal bar. Without one, the folder name is used. Click it, press `r`, or run `agentconvoy --project-name shop`. It is one word of up to 15 letters, numbers, hyphens or underscores, stored in `.agentconvoy/config.json`.

**Agents.** Define `agents` in `.agentconvoy/config.json`. These are the defaults:

```json
{"agents": [
  {"id": "claude", "name": "Claude Code", "role": "plan / review", "command": "claude", "color": "#e8936a"},
  {"id": "codex", "name": "Codex", "role": "implement", "command": "codex", "color": "#6cb6ff"},
  {"id": "antigravity", "name": "Antigravity", "role": "UI / browser", "command": "agy", "color": "#b79bf5"}
]}
```

**Language.** The interface follows your system language when it is English or Portuguese. Press `l` in the dashboard to switch and remember the choice, use `--lang pt-BR` for one run, or set `AGENTCONVOY_LANG`. New translations are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md#translations).

**Events.** Any program can feed the dashboard. See the [event format](docs/events.md).

## How it works

Each agent CLI calls AgentConvoy's hook handler on every step it takes. The handler turns each call into a line in `.agentconvoy/events.jsonl`, and the dashboard reads new lines twice a second. Remote machines are polled over a single shared SSH connection that brings back sessions, worktrees and new events in one round trip. Agents run in tmux, so they survive the dashboard closing and network drops. For CLIs that have no hook for the moments they wait for you (Antigravity today), the dashboard also reads the bottom of the agent's tmux screen every couple of seconds.

## Contributing

Bug reports, ideas and pull requests are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). To report a security problem privately, see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Luiz Ribeiro
