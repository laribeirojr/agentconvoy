#!/usr/bin/env bash
# Prepares a machine for AgentConvoy: tmux, git, Python, Tailscale and SSH access.
# Run it on each machine as your normal user (not root). It is safe to run again.
#
#   bash setup-machine.sh                    the dashboard can control this machine
#   bash setup-machine.sh --dashboard-only   this machine only opens the dashboard; no SSH
#   bash setup-machine.sh --name server      sets this machine's name on Tailscale
#   bash setup-machine.sh --dry-run          only shows what it would do
set -euo pipefail

accept_ssh=1 name="" dry_run=0
while [ $# -gt 0 ]; do
  case $1 in
    --dashboard-only) accept_ssh=0 ;;
    --name) name=${2:?missing the name}; shift ;;
    --dry-run) dry_run=1 ;;
    -h | --help) sed -n '2,8s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$name" ] && ! [[ $name =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]]; then
  echo "The name may only have letters, numbers and hyphens." >&2
  exit 2
fi

step() { printf '\n\033[1m▸ %s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
has() { command -v "$1" >/dev/null 2>&1; }
run() {
  printf '  $ %s\n' "$*"
  [ "$dry_run" = 1 ] || "$@"
}

system=$(uname -s) wsl=0
case $system in
  Linux) if grep -qi microsoft /proc/version 2>/dev/null; then wsl=1; fi ;;
  Darwin) ;;
  *) echo "Unsupported system: $system. On Windows, run it inside WSL." >&2; exit 1 ;;
esac
if [ "$(id -u)" = 0 ] && [ "$dry_run" = 0 ]; then
  echo "Run it as your normal user; the script asks for sudo when it needs it." >&2
  exit 1
fi

# ---- basic programs ----
step "Basic programs"
missing=()
for program in tmux git curl python3; do
  has "$program" || missing+=("$program")
done
if [ ${#missing[@]} -eq 0 ]; then
  echo "  tmux, git, curl and python3 are already installed"
elif [ "$system" = Darwin ]; then
  has brew || { echo "Install Homebrew first: https://brew.sh" >&2; exit 1; }
  run brew install "${missing[@]}"
elif has apt-get; then
  run sudo apt-get update
  run sudo apt-get install -y "${missing[@]}"
elif has dnf; then
  run sudo dnf install -y "${missing[@]}"
elif has pacman; then
  run sudo pacman -S --needed --noconfirm "${missing[@]/python3/python}"
elif has zypper; then
  run sudo zypper install -y "${missing[@]}"
else
  echo "Install these with your distribution's package manager: ${missing[*]}" >&2
  exit 1
fi

# ---- macOS ----
if [ "$system" = Darwin ]; then
  step "Tailscale"
  if [ -d /Applications/Tailscale.app ] || has tailscale; then
    echo "  already installed"
  else
    run brew install --cask tailscale-app
  fi
  run open -a Tailscale
  echo "  Sign in from the Tailscale icon in the menu bar."
  if [ "$accept_ssh" = 1 ]; then
    step "SSH access"
    # The Tailscale app for macOS has no SSH server; the system's own one is used.
    echo "  Turn on System Settings > General > Sharing > Remote Login,"
    echo "  allowing only the user $(id -un)."
    echo "  Then, on the dashboard machine, copy your key with:"
    echo "      ssh-copy-id $(id -un)@THIS-MAC-NAME"
  fi
  exit 0
fi

# ---- Linux and WSL ----
if [ ! -d /run/systemd/system ]; then
  if [ "$wsl" = 0 ]; then
    echo "This script needs systemd. See https://tailscale.com/docs/install/linux" >&2
    exit 1
  fi
  step "Turn on systemd in WSL"
  if grep -Eqs '^[[:space:]]*systemd[[:space:]]*=[[:space:]]*true' /etc/wsl.conf; then
    echo "  /etc/wsl.conf already asks for systemd"
  elif grep -Eqs '^[[:space:]]*(\[boot\]|systemd[[:space:]]*=)' /etc/wsl.conf; then
    # There is a [boot] section already: don't risk breaking what the user wrote.
    warn "Edit /etc/wsl.conf and, in the [boot] section, set: systemd=true"
  else
    [ ! -f /etc/wsl.conf ] || run sudo cp /etc/wsl.conf /etc/wsl.conf.before-agentconvoy
    run sudo sh -c 'printf "\n[boot]\nsystemd=true\n" >> /etc/wsl.conf'
  fi
  warn "In PowerShell, run: wsl --shutdown"
  warn "Then open WSL and run this script again."
  exit 0
fi

step "Tailscale"
if has tailscale; then
  echo "  already installed"
elif [ "$dry_run" = 1 ]; then
  echo "  \$ curl -fsSL https://tailscale.com/install.sh | sh"
else
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  # Download first: a dropped connection never runs half a script.
  curl -fsSL https://tailscale.com/install.sh -o "$installer"
  sh "$installer"
fi
run sudo systemctl enable --now tailscaled
if [ "$wsl" = 1 ] && has tailscale.exe; then
  warn "Tailscale is also installed on Windows. Tailscale advises against running both:"
  warn "if WSL cannot reach the other machines, sign out of Tailscale on Windows."
fi

status() { sudo tailscale status --json 2>/dev/null | python3 -c "import json,sys; print($1)" 2>/dev/null || true; }
running=""
[ "$dry_run" = 1 ] || running=$(status 'json.load(sys.stdin)["BackendState"]')
options=()
[ "$accept_ssh" = 0 ] || options+=(--ssh)
[ -z "$name" ] || options+=("--hostname=$name")
if [ "$running" = Running ]; then
  if [ "$accept_ssh" = 1 ] && [ -n "${SSH_CONNECTION:-}" ]; then
    warn "If you are connected to this machine through Tailscale, this session may drop now. Just log in again."
  fi
  # "set" changes only these options and keeps the others the machine already had.
  [ ${#options[@]} -eq 0 ] || run sudo tailscale set "${options[@]}"
else
  echo "  Open the link that appears and sign in with the same account on every machine."
  run sudo tailscale up ${options[@]+"${options[@]}"}
fi

step "Done"
if [ "$dry_run" = 1 ]; then
  echo "  Nothing was changed."
  exit 0
fi
address=$(status 'json.load(sys.stdin)["Self"]["DNSName"].rstrip(".")')
echo "  This machine on Tailscale: ${address:-see: tailscale status}"
if [ "$accept_ssh" = 1 ]; then
  echo "  On the machine where you open the dashboard, run (with this machine's project folder):"
  echo "      agentconvoy --project ~/my-project --add-machine $(id -un)@${address:-NAME}:~/my-project"
fi
