# Multiple machines with Tailscale

[Tailscale](https://tailscale.com) creates a private network between your machines without opening ports on your router. AgentConvoy uses SSH over that network. Follow the steps in order.

## 1. Prepare each machine

Get the project on each machine and run, as your normal user:

```bash
bash scripts/setup-machine.sh --name server
```

Replace `server` with a short name for that machine. The script installs whatever is missing among tmux, git, curl and Python, installs Tailscale and turns on SSH access. The first time it shows a link: open it and sign in **with the same account on every machine**.

- To see what it would do first: `--dry-run`
- On a machine that only opens the dashboard and will not be controlled: `--dashboard-only`
- You install and sign in to the agent CLIs (Claude Code, Codex, Antigravity) on each machine yourself.

### WSL

- If systemd is off, the script turns it on and asks you to run `wsl --shutdown` in PowerShell. Then open WSL and run the script again.
- Tailscale [advises against](https://tailscale.com/docs/install/windows/wsl2) running the Windows and the WSL versions at the same time. For the dashboard to control WSL, use the one inside WSL.
- WSL shuts down when idle, and the agents stop with it. To avoid that, put this in `C:\Users\YOU\.wslconfig` and run `wsl --shutdown`:

  ```ini
  [general]
  instanceIdleTimeout=-1
  ```

### macOS

The Tailscale app for Mac [has no SSH server](https://tailscale.com/docs/concepts/macos-variants). The script installs the app and explains how to turn on macOS's own Remote Login and copy your key.

## 2. Avoid the confirmation every 12 hours

By default, Tailscale SSH asks for a confirmation in the browser that lasts 12 hours. When it expires, the machine shows as "unreachable", and clicking its name shows the link.

To stop being asked, open the [access controls](https://login.tailscale.com/admin/acls/file) and, in the `ssh` section, change `"action": "check"` to `"action": "accept"`.

The trade-off: whoever controls one of your machines gets into the others without confirmation. If any of them is shared or exposed, keep `check`.

On servers, also turn off key expiry, which is 180 days by default: in the [machine list](https://login.tailscale.com/admin/machines), menu `…` > Disable Key Expiry.

## 3. Add the machines to the dashboard

On the machine where you open the dashboard, once for each other machine:

```bash
agentconvoy --project ~/my-app --add-machine user@server:~/my-app
```

After the colon goes the project folder **on that machine**, which must already exist (clone the repository there first). The command checks the connection, copies the files the hooks need to `~/.local/share/agentconvoy`, installs the hooks and saves the machine to the list.

- Another name in the dashboard: add `--name home`
- Remove it from the list: `--remove-machine server`
- After updating AgentConvoy, run `--add-machine` again to update the copy.

It also works without Tailscale, with any host from your `~/.ssh/config`, as long as you log in with a key and no password.

## If it does not connect

Click the machine's name to see why and try again. Outside the dashboard, check `tailscale status` and `ssh user@server`.
