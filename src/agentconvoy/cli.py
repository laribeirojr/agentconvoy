"""Command line: open the dashboard, set up a project or log an event."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import __version__
from .config import MAX_NAME_LENGTH, load_agents, save_project_name
from .events import append_event, events_file, now
from .hooks import install, remove
from .i18n import LANGUAGES, detect_language, set_language, t
from .state import State


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agentconvoy",
        description=t("Terminal dashboard for Claude Code, Codex and Antigravity agents, on one or many machines."),
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--project", type=Path, default=Path("."), help=t("project folder (default: current folder)"))
    p.add_argument("--demo", action="store_true", help=t("show a simulated task"))
    p.add_argument("--lang", choices=LANGUAGES, help=t("interface language (default: the system's)"))
    p.add_argument("--event", metavar="JSON", help=t("log an event and exit, without opening the dashboard"))
    p.add_argument(
        "--install-hooks", action="store_true",
        help=t("connect Claude Code, Codex and Antigravity to the dashboard in this project"),
    )
    p.add_argument("--remove-hooks", action="store_true", help=t("undo --install-hooks"))
    p.add_argument("--add-machine", metavar="USER@HOST:FOLDER", help=t("also show the agents of another machine"))
    p.add_argument("--name", default="", help=t("the machine's name in the dashboard, with --add-machine"))
    p.add_argument("--remove-machine", metavar="NAME", help=t("undo --add-machine"))
    p.add_argument(
        "--project-name", metavar="NAME",
        help=t("set the project's name: one word, up to {limit} characters", limit=MAX_NAME_LENGTH),
    )
    return p


def main() -> None:
    # The language must be known before the help text is built.
    lang = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--lang"), None)
    set_language(lang if lang in LANGUAGES else detect_language())

    parser = build_parser()
    args = parser.parse_args()
    project = args.project.resolve()
    if not project.is_dir():
        parser.error(t("the folder {folder} does not exist", folder=project))

    if args.project_name is not None:
        try:
            print(t("✓ This project is now called {name}", name=save_project_name(project, args.project_name)))
        except ValueError as error:
            parser.error(str(error))
        return

    if args.install_hooks or args.remove_hooks:
        messages = remove(project) if args.remove_hooks else install(project, load_agents(project))
        print("\n".join(messages))
        return

    if args.add_machine or args.remove_machine:
        from . import remote

        if args.add_machine:
            remote.add_machine(project, args.add_machine, args.name)
        else:
            remote.remove_machine(project, args.remove_machine)
        return

    if args.event:
        try:
            event = json.loads(args.event)
        except ValueError as error:
            parser.error(t("invalid JSON: {error}", error=error))
        # Steps depend on the open task, so only the dashboard can check them.
        if not isinstance(event, dict) or (
            event.get("type") != "step" and not State().apply({**event, "ts": now()})
        ):
            parser.error(t("unknown or incomplete event; see the event types in the README"))
        append_event(events_file(project), event)
        return

    # Imported here so that hooks and remote machines never need Textual.
    from .ui.app import Dashboard

    if args.demo:
        with tempfile.TemporaryDirectory(prefix="agentconvoy-demo-") as folder:
            Dashboard(project, Path(folder)).run()
    else:
        Dashboard(project).run()
