"""Human-readable structured journal for CAD tasks."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any


def _now_time() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sanitize_text(text: str, max_len: int) -> str:
    """Normalize whitespace and truncate a single-line summary."""
    clean = " ".join(text.split())
    return clean[:max_len - 1].rstrip() + "…" if len(clean) > max_len else clean


class SessionJournal:
    """Keep the most recent 400 events in a readable journal.json file."""

    def __init__(self, path: Path | str, *, reset: bool = False) -> None:
        self.path = Path(path)
        loaded = None if reset else load_journal(self.path)
        self._data = loaded if loaded is not None else {
            "workflow": None,
            "started_at": _now_iso(),
            "source_path": None,
            "saved_path": None,
            "usage": None,
            "events": [],
        }

    def set_meta(self, **fields: Any) -> None:
        """Update named journal metadata fields."""
        self._data.update(fields)

    def record(self, kind: str, summary: str, *, max_summary_len: int = 320, **fields: Any) -> bool:
        """Append one bounded event and write the journal."""
        entry = {
            "ts": _now_time(),
            "kind": kind,
            "summary": sanitize_text(summary, max_summary_len),
            **{key: value for key, value in fields.items() if value is not None},
        }
        events = self._data["events"]
        events.append(entry)
        del events[:-400]
        return self.flush()

    def flush(self) -> bool:
        """Write the journal, returning False on an I/O error."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(self._data, ensure_ascii=False, indent=2) + "\n"
            self.path.write_text(payload, encoding="utf-8", errors="replace")
            return True
        except OSError:
            return False


def read_journal(path: Path | str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Read the journal and distinguish a missing file from a read or format error."""
    if path is None:
        return None, None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"Could not read journal: {exc}"
    except ValueError as exc:
        return None, f"Journal file is invalid: {exc}"
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return None, "Journal file is invalid: missing events list"
    return data, None


def load_journal(path: Path | str | None) -> dict[str, Any] | None:
    """Read a journal object with an events list, if present and valid."""
    return read_journal(path)[0]


def format_journal_summary(data: dict[str, Any]) -> str:
    """Format a human-readable task timeline for the journal viewer."""
    lines = [
        f"Workflow: {data.get('workflow') or 'chat'}",
        f"Started: {data.get('started_at') or '-'}",
    ]
    if data.get("source_path"):
        lines.append(f"Source: {data['source_path']}")
    if data.get("saved_path"):
        lines.append(f"Saved: {data['saved_path']}")
    usage = data.get("usage")
    if isinstance(usage, dict):
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        if in_tok or out_tok:
            lines.append(f"Tokens: input={in_tok:,}, output={out_tok:,}")

    lines.extend(("", "Timeline:"))
    if not data["events"]:
        lines.append("(No events recorded yet)")
    for event in data["events"]:
        if not isinstance(event, dict):
            continue
        ts = event.get("ts") or "--:--:--"
        summary = event.get("summary") or event.get("kind") or ""
        step = event.get("step")
        step_tag = f" [step {step}]" if isinstance(step, int) and step > 0 else ""
        status = event.get("status")
        status_tag = f" ({status.upper()})" if status in ("error", "uncertain", "skipped") else ""
        duration = event.get("duration_ms")
        duration_tag = f" ({duration} ms)" if isinstance(duration, int) else ""
        retries = event.get("retries")
        retries_tag = f" [retries={retries}]" if type(retries) is int and retries > 0 else ""
        lines.append(f"[{ts}]{step_tag} {summary}{status_tag}{duration_tag}{retries_tag}")
    return "\n".join(lines)
