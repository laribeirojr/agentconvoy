"""Machines reached over SSH (through Tailscale or any other network)."""

from __future__ import annotations

import io
import json
import shlex
import subprocess
import tarfile
import threading
from pathlib import Path

from .config import PROJECT_DIR
from .events import EventDecoder, now
from .hooks import ignore_own_files
from .i18n import current_language, t
from .machine import Machine, Unreachable, parse_worktrees

# What the other machine needs for the hooks and tmux. It only depends on the Python
# that ships with the system.
FILES = [
    "__init__.py", "__main__.py", "cli.py", "config.py", "events.py", "hook_handler.py",
    "hooks.py", "i18n.py", "machine.py", "state.py", "tmux.conf", "locales/pt-BR.json",
]
DESTINATION = ".local/share/agentconvoy"
SEPARATOR = "@@agentconvoy@@"
START = "@@start@@"  # anything printed before this came from the user's .bashrc or similar

# The PATH of an SSH command usually lacks nvm, Homebrew and ~/.local/bin, where the agent
# CLIs live. Ask the user's own shell which PATH a real terminal would have.
DISCOVER = f"""
for mode in -lic -lc; do
  p=$("${{SHELL:-/bin/sh}}" $mode 'printf "\\n{SEPARATOR}%s\\n" "$PATH"' </dev/null 2>/dev/null | sed -n 's/^{SEPARATOR}//p' | tail -n 1)
  [ -n "$p" ] && break
done
[ -n "$p" ] && PATH=$p
export PATH
printf '%s\\n' "$PATH" "$HOME"
"""


def machines_file(project: Path) -> Path:
    return project / PROJECT_DIR / "machines.json"


def _quote(path: str) -> str:
    """Quote a path for the shell while keeping a leading ~ working."""
    if path == "~" or path.startswith("~/"):
        return '"$HOME"' + shlex.quote(path[1:])
    return shlex.quote(path)


class RemoteMachine(Machine):
    is_remote = True

    def __init__(self, name: str, ssh: str, project: str) -> None:
        super().__init__(project, Path("/dev/null"), name)
        self.ssh = ssh
        self.error = t("connecting…")
        self.connecting = True
        self.path = ""  # the other machine's PATH; empty until the first connection
        self.decoder = EventDecoder()
        self.position = 0
        self.queue: list[tuple[list[dict], bool]] = []
        self.notifier_queue: list[tuple[list[dict], bool]] = []
        self.lock = threading.Lock()
        self.processes: set[subprocess.Popen] = set()
        self.closed = False

    def ssh_options(self) -> list[str]:
        # A single connection is shared by every command, the agent terminals included.
        folder = Path.home() / ".cache" / "agentconvoy"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        options = [
            "ControlMaster=auto", f"ControlPath={folder}/%C", "ControlPersist=60",
            "ConnectTimeout=6", "ServerAliveInterval=10", "ServerAliveCountMax=2",
        ]
        return [part for option in options for part in ("-o", option)]

    def execute(self, script: str, stdin: bytes = b"", timeout: float = 20) -> subprocess.CompletedProcess[bytes]:
        """Run an sh script on the other side without prompting. Raises Unreachable if it can't."""
        script = f"echo {START}\n{script}"
        # Through stdin the script skips the user's login shell, which may be fish.
        # When there is data to send, stdin carries it and the script goes as an argument.
        remote = shlex.join(["sh", "-c", script]) if stdin else "sh -s"
        command = ["ssh", *self.ssh_options(), "-o", "BatchMode=yes", "-T", self.ssh, remote]
        with self.lock:
            if self.closed:
                raise Unreachable(t("dashboard closed"))
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.processes.add(process)
        try:
            out, err = process.communicate(stdin or script.encode(), timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            _, err = process.communicate()
            raise Unreachable(self.reason(err) or t("did not answer in time")) from None
        finally:
            self.processes.discard(process)
        if process.returncode == 255 or process.returncode < 0:
            raise Unreachable(self.reason(err) or t("the connection dropped"))
        return subprocess.CompletedProcess(command, process.returncode, out.partition(f"{START}\n".encode())[2], err)

    @staticmethod
    def reason(stderr: bytes) -> str:
        """The most useful line of SSH's error output."""
        lines = [x.strip(" #\r") for x in stderr.decode(errors="replace").splitlines()]
        # Tailscale may ask for a confirmation in the browser and wait for it.
        link = next((p for x in lines for p in x.split() if p.startswith("https://login.tailscale.com/")), "")
        if link:
            return t("Tailscale asks for a confirmation in the browser: {link}", link=link)
        return next((x for x in reversed(lines) if x), "")

    def prepare(self) -> None:
        r = self.execute(f"{DISCOVER}\ncd {_quote(self.project)} && pwd -P")
        lines = r.stdout.decode(errors="replace").splitlines()
        if r.returncode or len(lines) < 3:
            raise Unreachable(t("the folder {folder} does not exist on {machine}", folder=self.project, machine=self.name))
        self.tmux_conf = f"{lines[1]}/{DESTINATION}/agentconvoy/tmux.conf"
        self.project = lines[2]
        self.path = lines[0]

    def _environment(self) -> str:
        if not self.path:
            self.prepare()
        return f'PATH={shlex.quote(self.path)}; LANG="${{LANG:-C.UTF-8}}"; export PATH LANG\n'

    def run(self, *args: str, cwd: str = "", timeout: float = 0) -> subprocess.CompletedProcess[str]:
        enter = f"cd {shlex.quote(cwd)} || exit 1\n" if cwd else ""
        r = self.execute(f"{self._environment()}{enter}{shlex.join(args)}", timeout=timeout or 20)
        out, err = (x.decode(errors="replace") for x in (r.stdout, r.stderr))
        return subprocess.CompletedProcess(args, r.returncode, out, err)

    def poll(self) -> None:
        """In a single round trip: sessions, worktrees and what was appended to the event log."""
        try:
            environment = self._environment()
            r = self.execute(f"""{environment}cd {shlex.quote(self.project)} || exit 3
{shlex.join(self.tmux)} list-sessions -F '#{{session_name}}' 2>/dev/null
echo {SEPARATOR}
git worktree list --porcelain 2>/dev/null
echo {SEPARATOR}
f={PROJECT_DIR}/events.jsonl; n={self.position}
s=$(wc -c 2>/dev/null <"$f" || echo 0)
[ "$s" -lt "$n" ] && n=0
echo $n
[ "$s" -gt "$n" ] && tail -c +$((n + 1)) "$f"
exit 0""")
            if r.returncode:
                self.path = ""  # the folder moved; check again next time
                raise Unreachable(t("the folder {folder} does not exist on {machine}", folder=self.project, machine=self.name))
        except Unreachable as error:
            self.error, self.connecting = str(error), False
            raise
        marker = f"{SEPARATOR}\n".encode()
        sessions, worktrees, rest = r.stdout.split(marker, 2)
        start, data = rest.split(b"\n", 1)
        restarted = int(start) < self.position
        if restarted:
            self.decoder = EventDecoder()
        self.position = int(start) + len(data)
        events = self.decoder.feed(data)
        with self.lock:
            if events or restarted:
                self.queue.append((events, restarted))
                self.notifier_queue.append((events, restarted))
        self.open_sessions = set(sessions.decode().splitlines())
        self.worktrees = parse_worktrees(worktrees.decode(errors="replace"))
        self.error, self.connecting = "", False

    def read_new(self) -> tuple[list[dict], bool]:
        with self.lock:
            return self.queue.pop(0) if self.queue else ([], False)

    def read_new_for_notifier(self) -> tuple[list[dict], bool]:
        with self.lock:
            return self.notifier_queue.pop(0) if self.notifier_queue else ([], False)

    @property
    def invalid(self) -> int:
        return self.decoder.invalid

    def log(self, event: dict) -> None:
        line = json.dumps({"ts": now().isoformat(), **event}, ensure_ascii=False)
        self.execute(
            f"umask 077; cd {shlex.quote(self.project)} && mkdir -p {PROJECT_DIR} && "
            f"printf '%s\\n' {shlex.quote(line)} >> {PROJECT_DIR}/events.jsonl"
        )

    def agent_command(self, command: str) -> str:
        # A tmux server that is already running may have been started with another PATH.
        return f"PATH={shlex.quote(self.path)}; export PATH; {command}"

    def attach(self, session: str) -> None:
        # xterm-256color exists everywhere; the local TERM (ghostty, kitty…) may not.
        remote = ["env", f"PATH={self.path}", "TERM=xterm-256color", *self.tmux, "attach-session", "-t", f"={session}"]
        subprocess.run(["ssh", *self.ssh_options(), "-t", self.ssh, shlex.join(remote)])

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for process in list(self.processes):
                process.kill()

    # ---- installation ----

    def upload(self) -> None:
        """Copy the files the hooks need to the other machine."""
        source, archive = Path(__file__).parent, io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name in FILES:
                tar.add(source / name, f"agentconvoy/{name}")
        r = self.execute(f'mkdir -p "$HOME/{DESTINATION}" && tar xzf - -C "$HOME/{DESTINATION}"', archive.getvalue(), 60)
        if r.returncode:
            raise Unreachable(t("could not copy the files: {reason}", reason=self.reason(r.stderr)))

    def run_cli(self, option: str) -> subprocess.CompletedProcess[str]:
        """Run this package's command line on the other machine."""
        folder = str(Path(self.tmux_conf).parents[1])
        return self.run(
            "python3", "-m", "agentconvoy", "--lang", current_language(), "--project", self.project, option, cwd=folder,
        )


def load_machines(project: Path) -> list[RemoteMachine]:
    path = machines_file(project)
    if not path.exists():
        return []
    try:
        return [RemoteMachine(m["name"], m["ssh"], m["project"]) for m in json.loads(path.read_text(encoding="utf-8"))]
    except (ValueError, KeyError, TypeError) as error:
        raise SystemExit(t("Invalid configuration in {path}: {error}", path=path, error=repr(error))) from error


def _save(project: Path, machines: list[dict]) -> None:
    path = machines_file(project)
    ignore_own_files(project)
    path.write_text(json.dumps(machines, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _listing(project: Path) -> list[dict]:
    return [{"name": m.name, "ssh": m.ssh, "project": m.project} for m in load_machines(project)]


def add_machine(project: Path, target: str, name: str = "") -> None:
    """Check the other machine, copy our files there, install the hooks and save it to the list."""
    ssh, _, folder = target.partition(":")
    if not ssh or not folder or ssh.startswith("-"):
        raise SystemExit(t("Use the format user@machine:~/project-folder"))
    name = name or ssh.rpartition("@")[2].partition(".")[0]
    machine = RemoteMachine(name, ssh, folder)
    print(t("Connecting to {ssh}…", ssh=ssh))
    # The first connection may ask something: a password, a new host key or a Tailscale check.
    if subprocess.run(["ssh", *machine.ssh_options(), ssh, "true"]).returncode:
        raise SystemExit(t("Could not log in to {ssh}. Try: ssh {ssh}", ssh=ssh))
    try:
        machine.prepare()
        if machine.run("python3", "-c", "import sys; sys.exit(sys.version_info < (3, 9))").returncode:
            raise SystemExit(t("{machine} needs Python 3.9 or newer.", machine=name))
        if not machine.has("tmux"):
            raise SystemExit(t("{machine} needs tmux. The setup-machine.sh script installs it.", machine=name))
        missing = [cli for cli in ("claude", "codex", "agy") if not machine.has(cli)]
        machine.upload()
        r = machine.run_cli("--install-hooks")
        if r.returncode:
            raise SystemExit(t("The hooks were not installed on {machine}: {error}", machine=name, error=r.stderr.strip()))
    except Unreachable as error:
        raise SystemExit(f"{name}: {error}") from error
    print(r.stdout.strip())
    if missing:
        print(t("! not found on {machine}: {programs}", machine=name, programs=", ".join(missing)))
    others = [m for m in _listing(project) if m["name"] != name]
    _save(project, [*others, {"name": name, "ssh": ssh, "project": machine.project}])
    print(t("✓ {machine} added. Open the dashboard to see it.", machine=name))


def remove_machine(project: Path, name: str) -> None:
    machine = next((m for m in load_machines(project) if m.name == name), None)
    if machine is None:
        raise SystemExit(t("There is no machine called {machine}.", machine=name))
    try:
        machine.prepare()
        print(machine.run_cli("--remove-hooks").stdout.strip())
    except Unreachable as error:
        print(t("! the hooks are still on {machine}, because it could not be reached: {error}", machine=name, error=error))
    _save(project, [m for m in _listing(project) if m["name"] != name])
    print(t("✓ {machine} removed.", machine=name))
