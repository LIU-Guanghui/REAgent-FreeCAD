"""CAD tool execution, render attachments, and tool journal events."""

from __future__ import annotations

import base64
from collections import Counter
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Sequence

from REAgent.agent.contracts import ToolExecutor
from REAgent.client.bridge import BridgeClient
from REAgent.client.calc import CALC_TOOL_NAME, evaluate_calc
from REAgent.client.journal import SessionJournal, sanitize_text
from REAgent.errors import CadError, ModelError, ProtocolError, REAgentError
from REAgent.model.contracts import Attachment, ToolCall, ToolResult
from REAgent.protocol import MUTATING_CAD_OPS, SessionBinding
from REAgent.tools import normalize_tool_args

_RENDER_SEQ_RE = re.compile(r"^(?:capture_)?(\d+)_")


class SourceRenderUnavailable(CadError):
    """The Source bridge or its bound document is unavailable for rendering."""


def check_verify_cancelled(cancel: Any) -> None:
    if cancel is not None and cancel.is_set():
        raise ModelError("cancelled", "Verification cancelled")


def _render_attachment(result: dict[str, Any], label: str) -> Attachment:
    encoded = result.pop("data_b64", None)
    if not isinstance(encoded, str) or not encoded:
        raise ProtocolError("invalid_png", "Render response requires non-empty base64 image data")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ProtocolError("invalid_png", f"Invalid base64 render payload: {exc}") from None
    return Attachment(data=data, label=label)


def render_workspace_view(
    workspace: tuple[BridgeClient, SessionBinding],
    *,
    view: str,
    frame_box: dict[str, Any] | None = None,
    cancel: Any = None,
) -> tuple[dict[str, Any], Attachment]:
    """Render a bound view and separate the PNG attachment from its receipt."""
    check_verify_cancelled(cancel)
    client, binding = workspace
    params: dict[str, Any] = {"mode": view} if view in ("four_view", "hlr") else {"mode": "single", "view": view}
    op = "cad_render"
    if frame_box is not None:
        op = "session_render"
        params["frame_box"] = frame_box
    try:
        result = client.call(op, params, binding=binding)
    except CadError as exc:
        if binding.role == "source" and exc.code in ("bridge_connect_error", "bridge_io_error", "document_closed"):
            raise SourceRenderUnavailable(exc.code, str(exc), details=exc.details) from exc
        raise
    return result, _render_attachment(result, f"{binding.role}:{view}")


def _bbox_bounds(bbox: dict[str, Any] | None) -> tuple[Sequence[float], Sequence[float]] | None:
    if not isinstance(bbox, dict):
        return None
    lower, upper = bbox.get("min"), bbox.get("max")
    if not all(
        isinstance(point, (list, tuple)) and len(point) == 3
        and all(type(axis) in (int, float) and math.isfinite(axis) for axis in point)
        for point in (lower, upper)
    ) or any(lo > hi for lo, hi in zip(lower, upper)):
        return None
    return lower, upper


def render_paired_views(
    source: tuple[BridgeClient, SessionBinding],
    target: tuple[BridgeClient, SessionBinding],
    *,
    view: str = "isometric",
    source_bbox: dict[str, Any] | None = None,
    target_bbox: dict[str, Any] | None = None,
    cancel: Any = None,
) -> tuple[dict[str, Any], tuple[Attachment, ...]]:
    """Use a shared world frame whenever both workspaces provide 3D bounds."""
    frame_box = None
    scale_reason = None
    source_bounds = _bbox_bounds(source_bbox)
    if source_bounds is None:
        scale_reason = "source_no_3d_bbox"
    else:
        if target_bbox is None:
            check_verify_cancelled(cancel)
            tgt_client, tgt_binding = target
            target_bbox = tgt_client.call("cad_inspect", {}, binding=tgt_binding).get("primary_bbox")
        target_bounds = _bbox_bounds(target_bbox)
        if target_bounds is None:
            scale_reason = "target_empty" if target_bbox is None else "target_no_3d_bbox"
        else:
            lower = [min(src, tgt) for src, tgt in zip(source_bounds[0], target_bounds[0])]
            upper = [max(src, tgt) for src, tgt in zip(source_bounds[1], target_bounds[1])]
            if lower == upper:
                scale_reason = "frame_box_zero_span"
            else:
                frame_box = {"min": lower, "max": upper}

    src_res, src_image = render_workspace_view(source, view=view, frame_box=frame_box, cancel=cancel)
    tgt_res, tgt_image = render_workspace_view(target, view=view, frame_box=frame_box, cancel=cancel)
    return {
        "mode": "paired",
        "view": view,
        "scale_mode": "shared_frame_box" if frame_box is not None else "independent_fit",
        "scale_reason": scale_reason,
        "frame_box": frame_box,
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
    stage: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a concise summary and details from tool arguments and the host receipt."""
    res = result or {}
    details: dict[str, Any] = {"workspace": workspace}
    name, object_name = args.get("name"), args.get("object_name")
    deleted = res.get("deleted")
    if isinstance(deleted, list):
        batch_objects = [item for item in deleted if isinstance(item, str)]
    elif isinstance(args.get("names"), list):
        batch_objects = [item for item in args["names"] if isinstance(item, str)]
    else:
        batch_objects = None
    obj_name = (
        (deleted if isinstance(deleted, str) else "")
        or (res.get("name") if isinstance(res.get("name"), str) else "")
        or (name if isinstance(name, str) else "")
        or (object_name if isinstance(object_name, str) else "")
    )
    if batch_objects is not None:
        details["objects"] = batch_objects
    elif obj_name:
        details["object"] = obj_name
    raw_intent = args.get("intent")
    intent = sanitize_text(raw_intent, 160) if isinstance(raw_intent, str) else ""
    if intent:
        details["intent"] = intent
    if error is not None:
        details["error"] = clean_error = sanitize_text(error, 300)
        stage_tag = f" [{stage}]" if stage is not None else ""
        return f"{tool} failed{stage_tag}: {clean_error}", details

    if "geometry" in res:
        details["geometry"] = res["geometry"]
    parts: list[str] = []
    if tool == CALC_TOOL_NAME and isinstance(args.get("expressions"), list):
        expression_count = len(args["expressions"])
        details["expression_count"] = expression_count
        parts.append(f"{expression_count} expressions")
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
    if "status" in res:
        details["status"] = res["status"]
        parts.append(f"status={res['status']}")
    if "checks" in res:
        checks = res["checks"]
        details["check_counts"] = counts = dict(Counter(check["status"] for check in checks))
        parts.extend(f"{status}={count}" for status, count in counts.items())
        failed = [check["id"] for check in checks if check["status"] != "pass" and check.get("id")]
        if failed:
            details["failed_checks"] = failed
            parts.append(f"issues={','.join(failed)}")
        sketch_dofs = next((
            check["details"]["sketch_dofs"]
            for check in checks
            if isinstance(check.get("details"), dict) and check["details"].get("sketch_dofs")
        ), None)
        if sketch_dofs:
            details["sketch_dofs"] = sketch_dofs
            labels = [f"{name} (dof={dof})" for name, dof in list(sketch_dofs.items())[:5]]
            if len(sketch_dofs) > 5:
                labels.append(f"+{len(sketch_dofs) - 5} more")
            parts.append(f"sketch_dofs={', '.join(labels)}")
    comparison = res.get("comparison")
    if isinstance(comparison, dict):
        comp = {
            key: round(value, 4) if isinstance(value, (int, float)) else value
            for key in (
                "iou", "volume_diff_pct", "missing_volume_mm3", "extra_volume_mm3",
                "worst_p95_mm", "skipped_reason", "fallback_reason",
            )
            if (value := comparison.get(key)) is not None
        }
        if comp:
            details["comparison"] = comp
            if "iou" in comp:
                parts.append(f"iou={comp['iou']}")
            if "worst_p95_mm" in comp:
                parts.append(f"p95={comp['worst_p95_mm']}mm")
            if "skipped_reason" in comp:
                parts.append(f"skipped={comp['skipped_reason']}")
            if "fallback_reason" in comp:
                parts.append(f"fallback={comp['fallback_reason']}")
    if isinstance(res.get("items"), list):
        details["returned"] = len(res["items"])
    offset = args.get("offset")
    if type(offset) is int and offset > 0:
        details["offset"] = offset
        parts.append(f"offset={offset}")
    region = args.get("region")
    if isinstance(region, dict):
        details["region"] = region
        parts.append("region")
    if "bbox" in res:
        details["bbox_mm"] = size = [round(axis, 3) for axis in res["bbox"]["size_mm"]]
        parts.append(f"bbox={size} mm")
    if saved_files:
        details["files"] = list(saved_files)
        parts.append(f"files={','.join(saved_files)}")

    if batch_objects is not None:
        target_tag = f"{workspace}:{len(batch_objects)} objects" if batch_objects else workspace
    else:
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
        source_bbox: dict[str, Any] | None = None,
        workflow: str | None = None,
        source_path: str | None = None,
        renders_dir: Path | None = None,
        journal: SessionJournal | None = None,
    ) -> None:
        self.target = target, target_binding
        self.source = (source, source_binding) if source is not None and source_binding is not None else None
        self.source_bbox = source_bbox
        self.workflow = workflow
        self.source_path = source_path
        self.renders_dir = renders_dir
        self.journal = journal
        self.current_step: int | None = None

    def _require_source(self) -> tuple[BridgeClient, SessionBinding]:
        if self.source is None:
            raise CadError("source_not_bound", "No active Source session is bound")
        return self.source

    def _record_tool(
        self,
        call: ToolCall,
        args: dict[str, Any],
        *,
        workspace: str,
        started: float,
        result: dict[str, Any] | None = None,
        saved_files: Sequence[str] = (),
        error: str | None = None,
        uncertain: bool = False,
        stage: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if self.journal is None:
            return
        summary, details = summarize_tool_event(
            call.name, args, workspace=workspace, result=result, saved_files=saved_files, error=error, stage=stage,
        )
        status = "uncertain" if uncertain else ("error" if error is not None else "ok")
        self.journal.record(
            "tool", summary, tool=call.name, call_id=call.id, step=self.current_step, status=status,
            stage=stage, error_code=error_code, details=details,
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
        try:
            if call.name == CALC_TOOL_NAME:
                result = evaluate_calc(call.arguments)
                self._record_tool(call, call.arguments, workspace="local", started=started, result=result)
                return ToolResult(call_id=call.id, name=call.name, content=json.dumps(result, ensure_ascii=False))
            args = normalize_tool_args(call.name, call.arguments)
        except REAgentError as exc:
            if self.journal is not None:
                clean_error = sanitize_text(f"{exc.code}: {exc}", 300)
                self.journal.record(
                    "tool", f"{call.name} failed [validation]: {clean_error}",
                    call_id=call.id, step=self.current_step, tool=call.name,
                    status="error", stage="validation", error_code=exc.code,
                    duration_ms=int((time.monotonic() - started) * 1000), details={"error": clean_error},
                )
            raise

        workspace = args.pop("workspace", "target")
        attachments: tuple[Attachment, ...] = ()
        stage = "client"
        try:
            if call.name == "cad_render" and args.get("mode") == "paired":
                workspace = "paired"
                source = self._require_source()
                stage = "rpc"
                result, attachments = render_paired_views(
                    source, self.target, view=args.get("view", "isometric"), source_bbox=self.source_bbox,
                )
            else:
                client, binding = self._require_source() if workspace == "source" else self.target
                stage = "rpc"
                params = {"workflow": self.workflow, "source_path": self.source_path} if call.name == "cad_verify" else args
                result = client.call(call.name, params, binding=binding)
                if call.name == "cad_render":
                    stage = "client"
                    mode = result.get("mode")
                    view = mode if mode in ("four_view", "hlr") else args.get("view", "isometric")
                    attachments = (_render_attachment(result, f"{workspace}:{view}"),)
        except REAgentError as exc:
            message = f"{exc.code}: {exc}"
            uncertain = (
                call.name in MUTATING_CAD_OPS
                and isinstance(exc, CadError)
                and (exc.code in ("dispatch_in_progress", "bridge_io_error") or bool((exc.details or {}).get("outcome_uncertain")))
            )
            self._record_tool(
                call, args, workspace=workspace, started=started,
                error=message, uncertain=uncertain, stage=stage, error_code=exc.code,
            )
            if uncertain:
                return ToolResult(call_id=call.id, name=call.name, content=message, is_error=True, outcome_uncertain=True)
            raise

        self._record_tool(
            call, args, workspace=workspace, started=started,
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
