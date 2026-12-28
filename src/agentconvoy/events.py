"""The event log: an append-only JSONL file with one line per thing that happened."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from .config import PROJECT_DIR


def now() -> datetime:
    return datetime.now().astimezone()


def events_file(project: Path) -> Path:
    return project / PROJECT_DIR / "events.jsonl"


def append_event(path: Path, event: dict, when: datetime | None = None) -> None:
    """Append one event.

    A single O_APPEND write lets several agents log at the same time without mixing lines.
    """
    line = json.dumps({"ts": (when or now()).isoformat(), **event}, ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (line + "\n").encode())
    finally:
        os.close(fd)


class EventDecoder:
    """Turns chunks of the file into events, holding back a line that is still incomplete."""

    def __init__(self) -> None:
        self.pending = b""
        self.invalid = 0

    def feed(self, data: bytes) -> list[dict]:
        *lines, self.pending = (self.pending + data).split(b"\n")
        events = []
        for line in filter(None, map(bytes.strip, lines)):
            try:
                event = json.loads(line)
                when = datetime.fromisoformat(event["ts"])
                events.append({**event, "ts": when.astimezone()})
            except (ValueError, KeyError, TypeError):
                self.invalid += 1
        return events


class EventReader:
    """Reads only what was appended to the file since the last call."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.position = 0
        self.decoder = EventDecoder()

    @property
    def invalid(self) -> int:
        return self.decoder.invalid

    def read_new(self) -> tuple[list[dict], bool]:
        """Return (events, restarted); ``restarted`` means the file was truncated."""
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            size = 0
        restarted = size < self.position
        if restarted:
            self.position, self.decoder = 0, EventDecoder()
        if size == self.position:
            return [], restarted
        with self.path.open("rb") as f:
            f.seek(self.position)
            data = f.read()
        self.position += len(data)
        return self.decoder.feed(data), restarted
