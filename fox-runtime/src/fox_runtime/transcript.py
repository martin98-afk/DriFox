"""Transcript stores with no external dependencies."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Mapping

from .models import Message


class InMemoryTranscriptStore:
    def __init__(self) -> None:
        self._messages: dict[str, list[Message]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def load(self, session_id: str) -> list[Message]:
        with self._lock:
            return [Message.from_dict(message.to_dict()) for message in self._messages.get(session_id, [])]

    def append(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> None:
        with self._lock:
            self._messages.setdefault(session_id, []).extend(
                Message.from_dict(message.to_dict()) for message in messages
            )
            self._metadata[session_id] = dict(metadata)

    def save_snapshot(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> None:
        with self._lock:
            self._messages[session_id] = [Message.from_dict(message.to_dict()) for message in messages]
            self._metadata[session_id] = dict(metadata)


class JsonlTranscriptStore:
    """Append-only JSONL store. Writes are atomic per line and easy to inspect."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, session_id: str) -> Path:
        safe = "".join(char if char.isalnum() or char in "-_ ." else "_" for char in session_id).strip()
        if not safe:
            raise ValueError("session_id cannot be empty")
        return self.root / f"{safe}.jsonl"

    def load(self, session_id: str) -> list[Message]:
        path = self._path(session_id)
        if not path.exists():
            return []
        messages: list[Message] = []
        with self._lock, path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                if record.get("kind") == "snapshot":
                    messages = [Message.from_dict(value) for value in record.get("messages", [])]
                elif record.get("kind") == "append":
                    messages.extend(Message.from_dict(value) for value in record.get("messages", []))
        return messages

    def append(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> None:
        self._write(session_id, {"kind": "append", "messages": [message.to_dict() for message in messages], "metadata": dict(metadata)})

    def save_snapshot(self, session_id: str, messages: list[Message], *, metadata: Mapping[str, Any]) -> None:
        self._write(session_id, {"kind": "snapshot", "messages": [message.to_dict() for message in messages], "metadata": dict(metadata)})

    def _write(self, session_id: str, record: dict[str, Any]) -> None:
        path = self._path(session_id)
        with self._lock, path.open("a", encoding="utf-8", newline="") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

