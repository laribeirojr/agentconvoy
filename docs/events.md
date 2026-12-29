# Event format

Everything the dashboard shows comes from `.agentconvoy/events.jsonl` in the project folder: one JSON object per line, only ever appended to. The Claude Code, Codex and Antigravity hooks write there, and so can any other program:

```bash
agentconvoy --event '{"type": "agent", "agent": "codex", "status": "active", "action": "implementing auth.py"}'
```

`--event` checks the event and fills in `ts`. Programs that write to the file directly must include `ts`, an ISO 8601 date with a time zone.

| `type` | Fields |
|---|---|
| `task` | `title`, `plan`: a list of `{id, stage, agent, title}` |
| `dispatch` | `id`, `agent`, `machine`, `title`: a task handed to an agent, added to the open plan |
| `step` | `id`, `status` (`pending`, `active`, `done`, `failed`), optional `title` |
| `agent` | `agent`, `status` (`active`, `waiting`, `idle`, `paused`, `error`), optional `action`, `worktree` and `reason` |
| `usage` | `agent`, and either `tokens` and `cost` in US$ (added to earlier ones) or `session` with `tokens_total` and `cost_total` (session running totals); optional `context` in % |
| `tests` | `passed`, `total` |
| `activity` | `agent`, `text` |

- `worktree` is a folder path, absolute or relative to the project.
- `reason` tells apart two equal statuses: `opening` (active, a task was just sent and the agent has not reacted yet), `finished` (idle, the agent completed its turn) and `screen` (waiting, seen in the agent's terminal rather than reported by a hook). Notifications rely on it.
- Lines that are not valid JSON, or events with missing fields, are skipped and counted at the bottom of the Activity box.
