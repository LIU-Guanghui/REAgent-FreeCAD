"""CAD tool execution, render attachments, and tool journal events."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import time
from typing import Any, Sequence

from REAgent.agent.contracts import ToolExecutor
from REAgent.client.bridge import BridgeClient
from REAgent.client.journal import SessionJournal, sanitize_text
from REAgent.errors import CadError, ProtocolError
from REAgent.model.contracts import Attachment, ToolCall, ToolResult
from REAgent.protocol import MUTATING_CAD_OPS, SessionBinding
from REAgent.tools import normalize_tool_args

_RENDER_SEQ_RE = re.compile(r"^(?:capture_)?(\d+)_")


def _render_attachment(result: dict[str, Any], label: str) -> Attachment:
    encoded = result.pop("data_b64", None)
    if not isinstance(encoded, str) or not encoded:
        raise ProtocolError("invalid_png", "Render response requires non-empty base64 image data")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ProtocolError("invalid_png", f"Invalid base64 render payload: {exc}") from None
    return Attachment(data=data, label=label)


def render_paired_views(
    source: tuple[BridgeClient, SessionBinding],
    target: tuple[BridgeClient, SessionBinding],
    *,
    view: str = "isometric",
) -> tuple[dict[str, Any], tuple[Attachment, ...]]:
    """Render Source and Target at independent fit scales and full resolution."""
    params = {"mode": "four_view"} if view == "four_view" else {"mode": "single", "view": view}
    src_client, src_binding = source
    tgt_client, tgt_binding = target
    src_res = src_client.call("cad_render", params, binding=src_binding)
    src_image = _render_attachment(src_res, f"source:{view}")
    tgt_res = tgt_client.call("cad_render", params, binding=tgt_binding)
    tgt_image = _render_attachment(tgt_res, f"target:{view}")
    return {
        "mode": "paired",
        "view": view,
        "independent_fit_scale": True,
        "source": src_res,
        "target": tgt_res,
    }, (src_image, tgt_image)


def summarize_tool_event(
    tool: str,
    args: dict[str, Any],
    *,
    workspace: str,
    result: dict[str, Any] | None = None,
    saved_files: Sequence[str] = (),
    error: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a concise summary and details from tool arguments and the host receipt."""
    res = result or {}
    details: dict[str, Any] = {"workspace": workspace}
    obj_name = res.get("deleted") or res.get("name") or args.get("name") or args.get("object_name")
    if obj_name:
        details["object"] = obj_name
    intent = sanitize_text(args.get("intent", ""), 160)
    if intent:
        details["intent"] = intent
    if error is not None:
        details["error"] = clean_error = sanitize_text(error, 300)
        return f"{tool} failed: {clean_error}", details

    if "geometry" in res:
        details["geometry"] = res["geometry"]
    parts: list[str] = []
    for key in ("mode", "view", "action"):
        value = res.get(key) or args.get(key)
        if value:
            details[key] = value
            parts.append(value)
    if "total" in res:
        details["total"] = res["total"]
        parts.append(f"{details.get('geometry', 'items')}={res['total']}")
    if "objects" in res:
        details["object_count"] = len(res["objects"])
        if "total" not in res:
            parts.append(f"{details['object_count']} objects")
    if "fully_constrained" in res:
        details["fully_constrained"] = res["fully_constrained"]
        parts.append(f"fully_constrained={res['fully_constrained']}")
    if "bbox" in res:
        details["bbox_mm"] = size = [round(axis, 3) for axis in res["bbox"]["size_mm"]]
        parts.append(f"bbox={size} mm")
    if saved_files:
        details["files"] = list(saved_files)
        parts.append(f"files={','.join(saved_files)}")

    target_tag = f"{workspace}:{obj_name}" if obj_name else workspace
    suffix = f" ({', '.join(parts)})" if parts else ""
    goal = f" — {intent}" if intent else ""
    return f"{tool} [{target_tag}]{suffix}{goal}", details


class CadToolExecutor(ToolExecutor):
    """Execute CAD primitives on the bound workspaces and record their receipts."""

    def __init__(
        self,
        target: BridgeClient,
        target_binding: SessionBinding,
        *,
        source: BridgeClient | None = None,
        source_binding: SessionBinding | None = None,
        renders_dir: Path | None = None,
        journal: SessionJournal | None = None,
    ) -> None:
        self.target = target, target_binding
        self.source = (source, source_binding) if source is not None and source_binding is not None else None
        self.renders_dir = renders_dir
        self.journal = journal

    def _require_source(self) -> tuple[BridgeClient, SessionBinding]:
        if self.source is None:
            raise CadError("source_not_bound", "No active Source session is bound")
        return self.source

    def _record_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        workspace: str,
        started: float,
        result: dict[str, Any] | None = None,
        saved_files: Sequence[str] = (),
        error: str | None = None,
        uncertain: bool = False,
    ) -> None:
        if self.journal is None:
            return
        summary, details = summarize_tool_event(
            name, args, workspace=workspace, result=result, saved_files=saved_files, error=error,
        )
        status = "uncertain" if uncertain else ("error" if error is not None else "ok")
        self.journal.record(
            "tool", summary, tool=name, status=status, details=details,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _save_renders(self, attachments: Sequence[Attachment], *, paired: bool = False) -> list[str]:
        if not attachments or self.renders_dir is None:
            return []
        directory = self.renders_dir
        files = []
        try:
            directory.mkdir(parents=True, exist_ok=True)
            seq = 1
            for path in directory.glob("*.png"):
                if match := _RENDER_SEQ_RE.match(path.name):
                    seq = max(seq, int(match.group(1)) + 1)
            for image in attachments:
                label = image.label.replace(":", "_")
                name = f"{seq:03d}_paired_{label}.png" if paired else f"{seq:03d}_{label}.png"
                (directory / name).write_bytes(image.data)
                files.append(name)
        except OSError as exc:
            if self.journal is not None:
                self.journal.record("warning", f"Failed to persist render images: {exc}")
        return files

    def execute(self, call: ToolCall) -> ToolResult:
        """Route a tool call and stop the turn only when a write outcome is unknown."""
        started = time.monotonic()
        args = normalize_tool_args(call.name, call.arguments)
        workspace = args.pop("workspace", "target")
        attachments: tuple[Attachment, ...] = ()
        try:
            if call.name == "cad_render" and args.get("mode") == "paired":
                workspace = "paired"
                result, attachments = render_paired_views(self._require_source(), self.target, view=args.get("view", "isometric"))
            else:
                client, binding = self._require_source() if workspace == "source" else self.target
                result = client.call(call.name, args, binding=binding)
                if call.name == "cad_render":
                    view = "four_view" if result.get("mode") == "four_view" else args.get("view", "isometric")
                    attachments = (_render_attachment(result, f"{workspace}:{view}"),)
        except (CadError, ProtocolError) as exc:
            message = f"{exc.code}: {exc}"
            uncertain = (
                call.name in MUTATING_CAD_OPS
                and isinstance(exc, CadError)
                and (exc.code in ("dispatch_in_progress", "bridge_io_error") or bool((exc.details or {}).get("outcome_uncertain")))
            )
            self._record_tool(call.name, args, workspace=workspace, started=started, error=message, uncertain=uncertain)
            if uncertain:
                return ToolResult(call_id=call.id, name=call.name, content=message, is_error=True, outcome_uncertain=True)
            raise

        self._record_tool(
            call.name, args, workspace=workspace, started=started,
            result=result, saved_files=self._save_renders(attachments, paired=result.get("mode") == "paired"),
        )
        return ToolResult(call_id=call.id, name=call.name, content=json.dumps(result, ensure_ascii=False), attachments=attachments)


class NoOpToolExecutor(ToolExecutor):
    """Reject CAD tool calls during pure chat."""

    def execute(self, call: ToolCall) -> ToolResult:
        return ToolResult(
            call_id=call.id,
            name=call.name,
            content="no_active_workflow: Start a CAD workflow before calling CAD tools.",
            is_error=True,
        )
