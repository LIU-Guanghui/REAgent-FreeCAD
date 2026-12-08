"""Temporary CLI state for the active logical session and its conversation."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
from typing import Any, Sequence

from REAgent.errors import CadError, ModelError
from REAgent.model.contracts import Message, Usage
from REAgent.protocol import SessionBinding


def _state_root() -> Path:
    return Path(tempfile.gettempdir()) / "reagent_cli_state"


def cli_state_dir(session_id: str) -> Path:
    """Return the dedicated temporary directory for a logical session."""
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in session_id)
    return _state_root() / safe


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CadError("invalid_cli_state", f"Could not read {path}: {exc}") from None
    if not isinstance(data, dict):
        raise CadError("invalid_cli_state", f"{path} must contain a JSON object")
    return data


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class CliStateStore:
    """Track the active CLI session ID and persist metadata and conversation by ID."""

    def __init__(self, *, enabled: bool) -> None:
        self.enabled = enabled

    def active_session_id(self) -> str | None:
        if self.enabled:
            try:
                return (_state_root() / "active").read_text(encoding="utf-8").strip() or None
            except FileNotFoundError:
                pass
        return None

    def activate(self, session_id: str) -> None:
        if self.enabled:
            path = _state_root() / "active"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(session_id + "\n", encoding="utf-8")

    def dir_for(self, session_id: str | None) -> Path | None:
        return cli_state_dir(session_id) if self.enabled and session_id else None

    def persist_session(self, session_id: str | None, payload: dict[str, Any]) -> None:
        if (directory := self.dir_for(session_id)) is not None:
            _write_json(directory / "session.json", payload)

    def load_session(self, session_id: str | None) -> dict[str, Any] | None:
        directory = self.dir_for(session_id)
        return _read_json(directory / "session.json") if directory is not None else None

    def persist_conversation(self, session_id: str | None, messages: Sequence[Message], usage: Usage) -> None:
        if (directory := self.dir_for(session_id)) is not None:
            _write_json(directory / "conversation.json", {
                "messages": [message.to_dict() for message in messages],
                "usage": usage.to_dict(),
            })

    def reload_conversation(self, session_id: str | None) -> tuple[list[Message], Usage | None] | None:
        if (directory := self.dir_for(session_id)) is None:
            return None
        data = _read_json(directory / "conversation.json")
        if data is None:
            return None
        messages = data.get("messages")
        if not isinstance(messages, list):
            raise CadError("invalid_cli_state", "Stored conversation requires a 'messages' list")
        try:
            restored = [Message.from_dict(item) for item in messages]
        except ModelError as exc:
            raise CadError("invalid_cli_state", str(exc)) from None
        usage = data.get("usage")
        return restored, Usage.from_dict(usage) if isinstance(usage, dict) else None

    def cleanup(self, session_id: str | None) -> None:
        """Remove the closed session and its active marker."""
        if (directory := self.dir_for(session_id)) is not None:
            if self.active_session_id() == session_id:
                (_state_root() / "active").unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)

    @staticmethod
    def binding_matches(persisted: SessionBinding, live: SessionBinding) -> bool:
        return (persisted.instance_id, persisted.session_id, persisted.document) == (
            live.instance_id, live.session_id, live.document,
        )
