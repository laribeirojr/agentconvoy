# Antigravity CLI

Claude Code and Codex tell AgentConvoy everything through their hooks, including when they stop and wait for you. Antigravity CLI (`agy`) has hooks too, but none of them fires when it shows a permission dialog or asks a question. AgentConvoy combines two sources to fill that gap.

## 1. Antigravity's own hooks

`agentconvoy --install-hooks` adds an `agentconvoy` entry to `.agents/hooks.json` in the project (see [Antigravity's hooks documentation](https://antigravity.google/docs/hooks)). Hooks you already have in that file are kept, and `--remove-hooks` takes out only ours.

| Antigravity event | What the dashboard shows |
|---|---|
| `SessionStart` | the agent opened a session, and in which worktree |
| `PreInvocation` | active, "thinking"; the first one of a turn logs what you asked |
| `PreToolUse` | the current action: editing a file, running a command, using the browser… An `ask_question` call shows it as waiting for your answer |
| `PostToolUse` | edited files, and test results when the command was a test runner |
| `Stop` | finished (with a notification), interrupted, or stopped with an error such as running out of token budget |

- The `PreToolUse` hook always answers `{"decision": "allow"}`, which per the documentation changes nothing: Antigravity still applies its own permission rules and asks you as usual.
- The hooks never block Antigravity. Any failure is written to `.agentconvoy/hooks.log`.
- Antigravity only runs workspace hooks in folders you trust.
- When you send a task, the new worktree gets a copy of `.agents/hooks.json`, because Antigravity looks for it in the folder it opens in.
- Antigravity reports no tokens or cost, so those columns show "—".

## 2. Reading its terminal

Every agent runs in a tmux session. Every couple of seconds, while Antigravity is working, the dashboard reads the last lines of its screen and looks for:

| On screen | Shown as |
|---|---|
| "Run this command?", "Allow creation of this file?", "Accept this file edit?", "Allow access to this file?", "Requesting permission for:", or any list with "Navigate" and "esc to cancel" | waiting for your permission |
| a question with "enter Select" and "esc Skip" | waiting for your answer |
| a question about trusting the folder | waiting for a confirmation in the terminal |
| "esc to cancel" | working |

When the dialog goes away, the agent goes back to what it was doing. Events that come from the screen carry `"reason": "screen"` (see the [event format](events.md)).

If the hooks are not installed, the screen is the only source: AgentConvoy also tells when Antigravity starts working and when it finishes. It knows less (no current action, edited files or tests), but notifications still work.

## Limits

- The texts above come from Antigravity's dialogs as reported by other tools that read its screen. A new Antigravity version may change them. If the dashboard misses a dialog, please open an issue with a copy of the screen (`tmux -L agentconvoy capture-pane -p -t <session>`).
- Only the visible bottom of the screen is read, so a dialog that scrolled away does not count.
- Reading the screen costs one extra command per poll for each working Antigravity agent, over the same SSH connection on remote machines.
