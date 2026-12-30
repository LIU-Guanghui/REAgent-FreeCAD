"""Unified CAD session controller shared by GUI and CLI."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Sequence
import uuid

from REAgent.agent.contracts import AgentConfig, AgentEvent, AgentResult
from REAgent.agent.loop import AgentLoop
from REAgent.client.bridge import BridgeClient
from REAgent.client.calc import CALC_TOOL_NAME, CALC_TOOL_SPEC
from REAgent.client.executor import (
    CadToolExecutor,
    NoOpToolExecutor,
    SourceRenderUnavailable,
    check_verify_cancelled,
    render_paired_views,
    render_workspace_view,
)
from REAgent.client.journal import SessionJournal
from REAgent.client.prompts import (
    WORKFLOWS,
    build_system_prompt,
    build_task_prompt,
    build_verify_review_prompt,
    format_verify_summary,
)
from REAgent.client.store import CliStateStore
from REAgent.errors import CadError, ConfigError, ModelError, ProtocolError, REAgentError
from REAgent.model.contracts import Attachment, Message, ModelClient, ToolDef, Usage
from REAgent.protocol import DEFAULT_MODEL_EXT, SessionBinding
from REAgent.tools import TOOLS_BY_NAME

__all__ = ["CadSession"]

_VERIFY_STATUSES = ("pass", "warn", "needs_review", "fail")
_VERIFY_REVIEW_REQUEST = "[Verification review]"


def _review_context(messages: Sequence[Message]) -> list[tuple[str, str]]:
    """Keep recent conversation text and the latest user message for review."""
    # The latest instruction can follow the task guide in the same message.
    history = []
    previous_was_review = False
    for message in messages:
        role = message.role
        text = message.text.strip()
        review_reply = previous_was_review and role == "assistant"
        previous_was_review = role == "user" and text.startswith(_VERIFY_REVIEW_REQUEST)
        if previous_was_review or review_reply:
            continue
        if role in ("user", "assistant") and text:
            history.append((role, text[-600:]))
    recent = history[-4:]
    if not any(role == "user" for role, _ in recent):
        latest_user = next((row for row in reversed(history) if row[0] == "user"), None)
        if latest_user is not None:
            recent.insert(0, latest_user)
    return recent


def _review_check(check_id: str, summary: str, **details: Any) -> dict[str, Any]:
    return {"id": check_id, "status": "needs_review", "summary": summary, "details": details}


class CadSession:
    """Manage a logical chat and its optional Target and Source CAD bindings."""

    def __init__(
        self,
        target: BridgeClient,
        *,
        source: BridgeClient | None = None,
        model: ModelClient | None = None,
        agent_config: AgentConfig | None = None,
        persist_state: bool = True,
    ) -> None:
        self.target = target
        self.source = source
        self.model = model
        self.agent_config = agent_config or AgentConfig()
        self._store = CliStateStore(enabled=persist_state)
        self._reset_state()

    def _reset_state(self) -> None:
        self._session_id: str | None = None
        self.config_path: str | None = None
        self.workflow: str | None = None
        self.session_dir: Path | None = None
        self.target_binding: SessionBinding | None = None
        self.source_binding: SessionBinding | None = None
        self._stored_source_binding: SessionBinding | None = None
        self.source_info: dict[str, Any] | None = None
        self.warnings: list[dict[str, Any]] = []
        self.reference_images: list[dict[str, Any]] = []
        self._pending_task_prompt: str | None = None
        self._task_goal: str | None = None
        self._task_revisions: list[str] = []
        self._journal: SessionJournal | None = None
        self._loop: AgentLoop | None = None
        self._usage = Usage()

    def detach(self) -> None:
        """Clear the local session after remote host shutdown."""
        self._reset_state()

    @property
    def chat_active(self) -> bool:
        return self._session_id is not None

    @property
    def state_dir(self) -> Path | None:
        """Return the temporary CLI state directory when persistence is enabled."""
        return self._store.dir_for(self._session_id)

    @staticmethod
    def default_task_dir(workflow: str, parent: str | Path | None = None) -> Path:
        """Choose a new task subdirectory under the given or default output root."""
        root = Path(parent) if parent is not None else Path(tempfile.gettempdir()) / "reagent_sessions"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return root.resolve() / f"sess_{workflow}_{stamp}_{uuid.uuid4().hex[:6]}"

    def default_save_path(self) -> Path | None:
        """Suggest a model path inside the task directory when one is available."""
        if self.session_dir is not None and self.target_binding is not None:
            return self.session_dir / f"{self.target_binding.document}{DEFAULT_MODEL_EXT}"
        return None

    def start_chat(self, *, config_path: str | Path | None = None) -> dict[str, Any]:
        """Start a logical chat with an optional model configuration path."""
        previous_id = self._store.active_session_id()
        previous = self._store.load_session(previous_id)
        if self.chat_active or previous is not None:
            raise CadError("session_active", "Close the active session before starting a new chat")
        cfg = Path(config_path).expanduser().resolve() if config_path is not None else None
        if cfg is not None and not cfg.is_file():
            raise ConfigError("invalid_model_config", f"Model config file was not found: {cfg}")
        self._reset_state()
        self.config_path = str(cfg) if cfg is not None else None
        self._session_id = uuid.uuid4().hex[:12]
        self._init_loop()
        self._persist_session()
        self._store.activate(self._session_id)
        self._store.cleanup(previous_id)
        return self.status()

    @staticmethod
    def _validate_workflow_inputs(
        workflow: str,
        source_path: str | None,
        reference_images: Sequence[str] | None,
        user_prompt: str = "",
    ) -> None:
        if workflow not in WORKFLOWS:
            raise ConfigError("invalid_workflow", f"Unsupported workflow {workflow!r}")
        source_exts = {"stp2cad": (".stp", ".step"), "stl2cad": (".stl",), "drawing2cad": (".dxf",)}
        if workflow in source_exts:
            if not source_path or not source_path.strip():
                raise ConfigError("invalid_workflow_input", f"Workflow '{workflow}' requires 'source_path'")
            ext = Path(source_path).suffix.lower()
            if ext not in source_exts[workflow]:
                raise ConfigError(
                    "invalid_workflow_input",
                    f"Workflow '{workflow}' requires {source_exts[workflow]} source file, got {ext!r}",
                )
        elif source_path is not None:
            raise ConfigError("invalid_workflow_input", f"Workflow '{workflow}' does not accept a Source CAD file")
        has_images = bool(reference_images)
        if workflow == "image2cad" and not has_images:
            raise ConfigError("invalid_workflow_input", "Workflow 'image2cad' requires at least one reference image")
        if workflow != "image2cad" and has_images:
            raise ConfigError("invalid_workflow_input", f"Workflow '{workflow}' does not accept reference images")
        if workflow == "text2cad" and (not user_prompt or not user_prompt.strip()):
            raise ConfigError("invalid_workflow_input", "Workflow 'text2cad' requires a non-empty prompt")

    def start_task(
        self,
        workflow: str,
        *,
        source_path: str | None = None,
        reference_images: Sequence[str] | None = None,
        user_prompt: str = "",
        session_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Prepare a CAD task on the same logical session and preserve chat history."""
        session_id = self._session_id
        if session_id is None:
            raise CadError("no_active_session", "Start a chat before starting a CAD task")
        if self.workflow is not None:
            raise CadError("task_already_active", f"Session already has active workflow '{self.workflow}'")
        self._validate_workflow_inputs(workflow, source_path, reference_images, user_prompt)
        if source_path is not None and self.source is None:
            raise ConfigError("missing_source_bridge", "Source file requires a Source BridgeClient")

        previous_dir, previous_loop, previous_usage = self.session_dir, self._loop, self._usage
        config_path = self.config_path
        task_dir = Path(session_dir).resolve() if session_dir is not None else self.default_task_dir(workflow)
        task_dir.mkdir(parents=True, exist_ok=True)
        target_binding = source_binding = None
        try:
            if source_path is not None:
                source = self.source.open_session(
                    session_id=session_id, session_dir=str(task_dir), source_path=source_path,
                )
                source_binding = source["binding"]
                self.source_info = source["source_info"]
                self.warnings = source["warnings"]

            target = self.target.open_session(
                session_id=session_id,
                session_dir=str(task_dir),
                reference_images=reference_images,
            )
            target_binding = target["binding"]
            self.target_binding = target_binding
            self.source_binding = source_binding
            self._stored_source_binding = source_binding
            self.reference_images = target["reference_images"]
            self.workflow = workflow
            self.session_dir = task_dir
            self._task_goal = user_prompt.strip() or f"Workflow: {workflow}"
            self._pending_task_prompt = self._task_prompt(user_prompt)
            self._journal = SessionJournal(task_dir / "journal.json", reset=True)
            self._init_loop()
            self._persist_session()
        except Exception:
            for client, binding in ((self.source, source_binding), (self.target, target_binding)):
                if binding is not None:
                    try:
                        client.close_session(binding)
                    except REAgentError:
                        pass
            self._reset_state()
            self._session_id = session_id
            self.config_path = config_path
            self.session_dir, self._loop, self._usage = previous_dir, previous_loop, previous_usage
            raise

        self._journal.set_meta(workflow=workflow, source_path=source_path, usage=self.status()["usage"])
        self._journal.record("task", f"Started task: {workflow}", workflow=workflow, source_path=source_path)
        return self.status()

    def attach(
        self,
        *,
        require_source: bool = True,
        allow_source_offline: bool = False,
        closing: bool = False,
    ) -> dict[str, Any]:
        """Resume the active CLI session, checking its recorded CAD bindings."""
        session_id = self._store.active_session_id()
        if session_id is None:
            raise CadError("no_active_session", "No active CLI session")
        data = self._store.load_session(session_id)
        if (
            data is None
            or data.get("session_id") != session_id
            or "target" not in data
            or "config_path" not in data
            or (data["config_path"] is not None and not isinstance(data["config_path"], str))
        ):
            raise CadError("session_mismatch", "Active CLI session does not match its stored session metadata")

        workflow = data.get("workflow")
        if workflow is not None and (not isinstance(workflow, str) or workflow not in WORKFLOWS):
            raise ConfigError("invalid_workflow", f"Unsupported stored workflow {workflow!r}")
        target = self._stored_binding(data, "target", session_id)
        source = self._stored_binding(data, "source", session_id)
        if target is None and (workflow is not None or data.get("source") is not None):
            raise CadError("session_mismatch", "Stored CAD task requires a Target binding")

        target_binding = target
        source_binding = None
        warnings = data.get("warnings") or []
        if target is not None and not closing:
            target_binding = self._match_live(self.target, target)
        if require_source and source is not None:
            try:
                source_binding = source if closing else self._match_live(self.source, source)
            except CadError as exc:
                if not allow_source_offline or exc.code not in ("bridge_connect_error", "bridge_io_error"):
                    raise
                warnings = [*warnings, {"code": "source_offline", "message": "The bound Source bridge is offline"}]

        stored_dir = data.get("session_dir")
        if stored_dir is not None and not isinstance(stored_dir, str):
            raise CadError("session_mismatch", "Stored session directory must be a string or null")
        bound_dir = target_binding.session_dir if target_binding is not None else None
        if (
            bound_dir is not None
            and stored_dir is not None
            and Path(stored_dir).resolve() != Path(bound_dir).resolve()
        ):
            raise CadError("session_mismatch", f"Session directory does not match the active directory {bound_dir}")
        active_dir = Path(bound_dir or stored_dir).resolve() if (bound_dir or stored_dir) else None

        self._reset_state()
        self._session_id = session_id
        self.config_path = data["config_path"]
        self.session_dir = active_dir
        self.workflow = workflow
        self.target_binding = target_binding
        self.source_binding = source_binding
        self._stored_source_binding = source
        self.warnings = warnings
        self.source_info = data.get("source_info")
        self.reference_images = data.get("reference_images") or []
        self._pending_task_prompt = data.get("pending_task_prompt")
        self._task_goal = data.get("task_goal")
        self._task_revisions = list(data.get("task_revisions") or ())
        if isinstance(data.get("usage"), dict):
            self._usage = Usage.from_dict(data["usage"])
        if workflow is not None and self.session_dir is not None:
            self._journal = SessionJournal(self.session_dir / "journal.json")
        self._init_loop()
        self._reload_conversation()
        return self.status()

    @staticmethod
    def _stored_binding(data: dict[str, Any], role: str, session_id: str) -> SessionBinding | None:
        raw = data.get(role)
        if raw is None:
            return None
        try:
            binding = SessionBinding.from_dict(raw)
        except ProtocolError as exc:
            raise CadError("session_mismatch", f"Invalid stored {role.title()} binding: {exc}") from None
        if binding.role != role or binding.session_id != session_id:
            raise CadError("session_mismatch", f"Stored {role.title()} binding does not match the active CLI session")
        return binding

    @staticmethod
    def _match_live(client: BridgeClient | None, stored: SessionBinding) -> SessionBinding:
        if client is None:
            raise CadError("source_not_bound", "Stored session requires a Source bridge")
        status = client.ping()
        raw = status.get("binding")
        live = SessionBinding.from_dict(raw) if raw is not None else None
        if live is None or live.role != stored.role or not CliStateStore.binding_matches(stored, live):
            raise CadError("session_mismatch", f"Live {stored.role.title()} binding does not match the active CLI session")
        return live

    def _handle_event(self, event: AgentEvent, listener: Callable[[AgentEvent], None] | None) -> None:
        kind, data = event.kind, event.data
        if kind in ("turn_start", "turn_end") and self._loop is not None and isinstance(self._loop.executor, CadToolExecutor):
            self._loop.executor.current_step = event.step if kind == "turn_start" else None

        if self._journal is not None and kind in ("assistant_message", "tool_end", "compacted", "warning", "error"):
            step = event.step or None
            duration_ms = data.get("duration_ms")
            if kind == "assistant_message":
                text = data["text"].strip()
                tool_calls = data.get("tool_calls")
                if text or tool_calls:
                    self._journal.record(
                        "assistant", text or f"Requested {', '.join(tool_calls)}", step=step,
                        duration_ms=duration_ms, retries=data.get("retries"), usage=data.get("usage"),
                        tool_calls=tool_calls, max_summary_len=800,
                    )
            elif kind == "tool_end" and (stage := data.get("stage")) in ("parse", "skipped"):
                name, err = data["name"], data["error"]
                if stage == "parse":
                    summary, status, error_code = f"{name} failed [parse]: {err}", "error", "invalid_tool_args"
                else:
                    summary, status, error_code = f"{name} skipped: {err}", "skipped", None
                self._journal.record(
                    "tool", summary, step=step, tool=name, call_id=data["call_id"], status=status,
                    stage=stage, error_code=error_code,
                )
            elif kind == "compacted":
                stage = data["stage"]
                self._journal.record(
                    "compacted", f"Context compacted ({stage})", step=step, stage=stage,
                    duration_ms=duration_ms,
                )
            elif kind == "warning":
                self._journal.record(
                    "warning", data["message"], step=step, error_code=data.get("error_code"),
                    retries=data.get("retries"), duration_ms=duration_ms,
                )
            elif kind == "error":
                msg, code = data["message"], data.get("code")
                self._journal.record(
                    "error", f"{code}: {msg}" if code else msg, step=step, status="error",
                    stage=data.get("kind"), error_code=code,
                    retries=(data.get("details") or {}).get("retries"), duration_ms=duration_ms,
                )
        if listener is not None:
            if kind == "tool_end" and data.get("has_attachments"):
                event = AgentEvent(kind, event.step, {**data, "images": self.list_images()})
            listener(event)

    def _prepare_loop_for_turn(self) -> AgentLoop:
        if not self.chat_active:
            raise CadError("no_active_session", "No active chat or Target session")
        if self.model is None:
            raise ConfigError("missing_model_client", "This session requires a configured model client")
        if self._loop is None:
            self._init_loop()
            self._reload_conversation()
        return self._loop

    def run(
        self,
        user_text: str = "",
        *,
        on_event: Callable[[AgentEvent], None] | None = None,
        cancel: Any = None,
    ) -> AgentResult:
        """Run a user turn and persist the updated history and journal."""
        loop = self._prepare_loop_for_turn()
        clean_user = user_text.strip()
        prompt = clean_user
        pending = self._pending_task_prompt
        journal_prompt = clean_user or (self._task_goal if pending else None)
        if pending:
            prompt = f"{pending}\n\n{clean_user}" if clean_user else pending
        elif not prompt:
            raise ConfigError("empty_prompt", "Enter a prompt when there is no pending task")

        accepted = False

        def handle_event(ev: AgentEvent) -> None:
            nonlocal accepted
            if not accepted and ev.kind == "assistant_message" and ev.step == 1:
                accepted = True
                self._pending_task_prompt = None
                if self.workflow is not None and clean_user:
                    self._task_revisions.append(clean_user)
            self._handle_event(ev, on_event)

        started = time.monotonic()
        try:
            if self._journal is not None and journal_prompt:
                self._journal.record("user", journal_prompt)
            attachments = self._load_reference_attachments() if pending else ()
            result = loop.run(prompt, attachments=attachments, on_event=handle_event, cancel=cancel)
            self._store.persist_conversation(self._session_id, loop.messages, loop.usage)
            self._persist_session()
        except Exception as exc:
            if self._journal is not None:
                self._journal.set_meta(usage=loop.usage.to_dict())
                self._journal.record(
                    "run_finished", f"Run error: {exc}", status="error",
                    error_code=exc.code if isinstance(exc, REAgentError) else type(exc).__name__,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            raise
        else:
            if self._journal is not None:
                self._journal.set_meta(usage=loop.usage.to_dict())
                summary = f"Run {result.status} in {result.steps} step(s)"
                if result.error:
                    summary = f"{summary}: {result.error}"
                self._journal.record(
                    "run_finished", summary, status=result.status, steps=result.steps,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            return result
        finally:
            if isinstance(loop.executor, CadToolExecutor):
                loop.executor.current_step = None

    def compact(self, *, on_event: Callable[[AgentEvent], None] | None = None, cancel: Any = None) -> bool:
        """Compact older history and persist the updated conversation."""
        loop = self._prepare_loop_for_turn()
        try:
            changed = loop.compact(reason="manual", on_event=lambda ev: self._handle_event(ev, on_event), cancel=cancel)
        except ModelError as exc:
            if exc.code == "nothing_to_compact":
                return False
            raise
        if changed and self._journal is not None:
            self._journal.set_meta(usage=loop.usage.to_dict())
            self._journal.flush()
        self._store.persist_conversation(self._session_id, loop.messages, loop.usage)
        self._persist_session()
        return changed

    def verify(
        self,
        *,
        review: bool = False,
        user_note: str = "",
        model_factory: Callable[[], ModelClient | None] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        cancel: Any = None,
    ) -> dict[str, Any]:
        """Save deterministic verification evidence and optionally request a read-only review."""
        workflow = self.workflow
        if workflow is None:
            raise CadError("no_active_workflow", "Start a CAD task before verifying its result")
        target_binding = self._require_target()

        check_verify_cancelled(cancel)
        receipt = self.target.call(
            "cad_verify", {"workflow": workflow, "source_path": (self.source_info or {}).get("source_path")},
            binding=target_binding,
        )
        check_verify_cancelled(cancel)
        checks = list(receipt["checks"])
        if workflow == "drawing2cad" and any(
            warning.get("code") == "dxf_dimension_entities" or "DIMENSION" in warning.get("message", "").upper()
            for warning in self.warnings
        ):
            checks.append(_review_check("dxf_dimension_override", "Confirm DXF DIMENSION values and overrides against the drawing"))

        verify_dir = self.session_dir / "verify"
        verify_dir.mkdir(parents=True, exist_ok=True)
        report_version = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
        report = {
            **receipt,
            "workflow": workflow,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "report_version": report_version,
            "checks": checks,
            "warnings": [*self.warnings, *receipt["warnings"]],
            "review": None,
        }
        attachments = self._capture_verify_views(report, verify_dir, (self.target, target_binding), cancel)
        report["status"] = max((row["status"] for row in checks), key=_VERIFY_STATUSES.index, default="pass")
        report_path = verify_dir / "report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        summary = format_verify_summary(report)
        event_data = {
            "summary": summary, "report_path": str(report_path),
            "status": report["status"], "report_version": report_version,
        }
        if self._journal is not None:
            self._journal.record("verify", **event_data)
        if on_event is not None:
            on_event(AgentEvent("verify_summary", 0, event_data))

        if review:
            report["review"] = self._review_verification(report, attachments, summary, user_note, model_factory, on_event, cancel)
            if report["review"] is not None:
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {**report, "report_path": str(report_path)}

    def _capture_verify_views(
        self,
        report: dict[str, Any],
        verify_dir: Path,
        target: tuple[BridgeClient, SessionBinding],
        cancel: Any,
    ) -> tuple[Attachment, ...]:
        workflow = report["workflow"]
        view = "four_view"
        render_meta = {"scale_mode": "single_target", "reason": None}
        source_render = target_render = None
        source_issue = None
        if workflow in ("stp2cad", "stl2cad", "drawing2cad"):
            if self.source_binding is None:
                source_issue = "source_offline"
            else:
                source = self._binding_for("source")
                try:
                    if workflow == "drawing2cad":
                        source_render = render_workspace_view(source, view="top", cancel=cancel)
                        render_meta = {"scale_mode": "independent_fit", "reason": "source_no_3d_bbox"}
                    else:
                        paired, (source_image, target_image) = render_paired_views(
                            source, target, view=view, source_bbox=(self.source_info or {}).get("bbox"),
                            target_bbox=(report["target"] or {}).get("bbox"), cancel=cancel,
                        )
                        source_render = paired["source"], source_image
                        target_render = paired["target"], target_image
                        render_meta = {
                            "scale_mode": paired["scale_mode"], "reason": paired["scale_reason"],
                            "frame_box": paired["frame_box"],
                        }
                except SourceRenderUnavailable as exc:
                    source_issue = "source_document_closed" if exc.code == "document_closed" else "source_offline"
        if source_issue is not None:
            message = (
                "The bound Source document is closed" if source_issue == "source_document_closed"
                else "The bound Source bridge is offline"
            )
            report["checks"].append(_review_check("source_render", message, reason=source_issue))
            if not any(warning.get("code") == source_issue for warning in report["warnings"]):
                report["warnings"].append({"code": source_issue, "message": message})
            render_meta["reason"] = source_issue
        if target_render is None:
            target_render = render_workspace_view(target, view=view, cancel=cancel)

        hlr_requested = workflow == "drawing2cad"
        hlr_render = None
        if not hlr_requested:
            hlr_reason = "disabled_by_default"
        elif report["target"] is None:
            hlr_reason = "no_target_solid"
        else:
            try:
                hlr_render = render_workspace_view(target, view="hlr", cancel=cancel)
            except CadError as exc:
                if exc.code not in ("hlr_unavailable", "no_target_solid"):
                    raise
                hlr_reason = exc.code
            else:
                hlr_reason = None
        check_verify_cancelled(cancel)

        files = []
        attachments = []

        def save_view(render: tuple[dict[str, Any], Attachment]) -> str:
            metadata, image = render
            role, direction = image.label.split(":", 1)
            kind = "hlr" if direction == "hlr" else "render"
            filename = "target_hlr_three_view.png" if kind == "hlr" else f"{role}_{direction}.png"
            path = verify_dir / filename
            path.write_bytes(image.data)
            files.append({
                "label": image.label, "role": role, "kind": kind, "path": str(path),
                "width": metadata["width"], "height": metadata["height"], "size_bytes": len(image.data),
            })
            attachments.append(image)
            return str(path)

        source_path = save_view(source_render) if source_render is not None else None
        target_path = save_view(target_render)
        hlr_path = save_view(hlr_render) if hlr_render is not None else None
        left_views = []
        right_path, right_title = target_path, "TARGET"
        if source_path is not None:
            if workflow == "drawing2cad":
                left_views.append((source_path, "SOURCE DXF (top)"))
                right_path, right_title = (hlr_path, "TARGET HLR (3-view)") if hlr_path else (target_path, f"TARGET {view}")
            else:
                left_views.append((source_path, "SOURCE"))
        elif workflow == "image2cad":
            for index, item in enumerate(self.reference_images, 1):
                path = Path(item["path"])
                if path.is_file():
                    left_views.append((str(path.resolve()), f"REFERENCE #{index}"))

        report.update(
            render_meta=render_meta, files=files,
            hlr={"requested": hlr_requested, "available": hlr_path is not None, "file": hlr_path, "reason": hlr_reason},
            pairs=[{
                "label": f"{left_title} ↔ {right_title}", "left": left_path, "left_title": left_title,
                "right": right_path, "right_title": right_title,
            } for left_path, left_title in left_views],
        )
        return tuple(attachments)

    def _review_verification(
        self,
        report: dict[str, Any],
        attachments: tuple[Attachment, ...],
        summary: str,
        user_note: str,
        model_factory: Callable[[], ModelClient | None] | None,
        on_event: Callable[[AgentEvent], None] | None,
        cancel: Any,
    ) -> dict[str, Any] | None:
        if cancel is not None and cancel.is_set():
            return {"status": "cancelled", "text": "", "usage": None, "error": "Cancelled before semantic review"}

        partial_text = []

        def on_text(text: str) -> None:
            if text:
                partial_text.append(text)
                if on_event is not None:
                    on_event(AgentEvent("text_delta", 0, {"text": text}))

        try:
            if self.model is None and model_factory is not None:
                self.model = model_factory()
                if self.model is None:
                    return None
                if self._loop is not None:
                    self._loop._model = self.model
            loop = self._prepare_loop_for_turn()
            workflow = report["workflow"]
            if workflow == "image2cad":
                attachments = (*attachments, *self._load_reference_attachments())

            check_verify_cancelled(cancel)
            system_prompt, user_text = build_verify_review_prompt(
                report, workflow=workflow, task_goal=self._task_goal or "", user_note=user_note,
                user_revisions=self._task_revisions,
                conversation_context=_review_context(loop.messages),
            )
            messages = (
                Message(role="system", text=system_prompt),
                Message(role="user", text=user_text, attachments=attachments),
            )
            response = self.model.complete(messages, (), cancel=cancel, on_text=on_text, session_id=self._session_id)
            check_verify_cancelled(cancel)

            request = f"{_VERIFY_REVIEW_REQUEST}\n{summary}"
            if user_note.strip():
                request += f"\nReview focus: {user_note.strip()}"
            loop.append_exchange(request, response.message.text, usage=response.usage)
            self._usage = loop.usage
            self._store.persist_conversation(self._session_id, loop.messages, loop.usage)
            self._persist_session()
            if self._journal is not None:
                self._journal.set_meta(usage=self._usage.to_dict())
                self._journal.flush()
        except (REAgentError, OSError) as exc:
            code = getattr(exc, "code", None)
            cancelled = code == "cancelled" or (cancel is not None and cancel.is_set())
            return {
                "status": "cancelled" if cancelled else "error", "text": "".join(partial_text),
                "usage": None, "error": str(exc), "error_code": code,
            }
        return {"status": "completed", "text": response.message.text, "usage": response.usage.to_dict(), "error": None}

    def call(self, op: str, params: dict[str, Any] | None = None, *, workspace: str = "target") -> dict[str, Any]:
        """Call a bound workspace directly, routing model saves through save()."""
        if workspace not in ("target", "source"):
            raise ProtocolError("invalid_workspace", f"Unsupported workspace {workspace!r}")
        if op == "session_save":
            if workspace == "source":
                raise ProtocolError("role_forbidden", "session_save is forbidden on Source")
            return self.save((params or {}).get("path"))
        client, binding = self._binding_for(workspace)
        if op == "cad_verify" and workspace == "target":
            params = dict(params or {})
            params.setdefault("workflow", self.workflow)
            params.setdefault("source_path", (self.source_info or {}).get("source_path"))
        return client.call(op, params, binding=binding)

    def save(self, path: str | Path | None = None) -> dict[str, Any]:
        """Save the Target model and record the path in the journal."""
        target_binding = self._require_target()
        output = self.default_save_path() if path is None else path
        if output is None or (isinstance(output, str) and not output.strip()):
            raise ProtocolError("invalid_save_path", "Provide a model save path")
        result = self.target.call("session_save", {"path": os.path.abspath(output)}, binding=target_binding)
        saved_path = result["path"]
        if self._journal is not None:
            self._journal.set_meta(saved_path=saved_path)
            self._journal.record("saved", f"Saved model: {Path(saved_path).name}", path=saved_path)
        return result

    def close(self) -> dict[str, Any]:
        """Release this session's bindings and clean up its temporary CLI state."""
        closed: dict[str, Any] = {}
        for role, client, binding in (
            ("source", self.source, self.source_binding), ("target", self.target, self.target_binding),
        ):
            if binding is None:
                continue
            try:
                closed[role] = client.close_session(binding)
            except REAgentError as exc:
                if role == "target" and exc.code == "no_active_session":
                    closed[role] = {"ended": False, "already_closed": True}
                elif role == "source" or exc.code in ("bridge_connect_error", "instance_changed", "session_mismatch"):
                    closed[f"{role}_error"] = str(exc)
                else:
                    raise
            if role == "source":
                self.source_binding = None
                self._stored_source_binding = None
        if self._journal is not None:
            self._journal.record("session_closed", "Session closed")
        self._store.cleanup(self._session_id)
        self._reset_state()
        return closed

    def update_model(self, model: ModelClient | None, agent_config: AgentConfig | None = None) -> None:
        """Update the existing loop's model and configuration while it is idle."""
        self.model = model
        if agent_config is not None:
            self.agent_config = agent_config
        if self._loop is not None:
            if model is not None:
                self._loop._model = model
            self._loop.config = self.agent_config
            self._loop.last_usage = None

    def status(self) -> dict[str, Any]:
        """Return the logical session, workspace bindings, and usage for display."""
        usage = self._loop.usage if self._loop is not None else self._usage
        last_usage = self._loop.last_usage if self._loop is not None else None
        return {
            "chat_active": self.chat_active,
            "session_id": self._session_id,
            "config_path": self.config_path,
            "workflow": self.workflow,
            "session_dir": str(self.session_dir) if self.session_dir is not None else None,
            "target": self.target_binding.to_dict() if self.target_binding is not None else None,
            "source": self.source_binding.to_dict() if self.source_binding is not None else None,
            "source_info": self.source_info,
            "warnings": self.warnings,
            "reference_images": self.reference_images,
            "usage": usage.to_dict(),
            "last_usage": last_usage.to_dict() if last_usage is not None else None,
        }

    def list_images(self) -> list[dict[str, str]]:
        """List reference images, modeling renders, and the latest default verification artifacts."""
        entries = []
        for item in self.reference_images:
            path = Path(item["path"])
            if path.is_file():
                entries.append({"label": item.get("label") or path.name, "path": str(path), "kind": "reference"})
        if self.workflow is not None and self.session_dir is not None:
            for png in sorted((self.session_dir / "renders").glob("*.png")):
                entries.append({"label": png.stem, "path": str(png), "kind": "render"})
            entries.extend(self._verify_image_entries(self.session_dir / "verify" / "report.json"))
        return entries

    @staticmethod
    def _verify_image_entries(report_path: Path) -> list[dict[str, str]]:
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            version = report["report_version"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        if not isinstance(version, str) or not version:
            return []

        def image_rows(key: str, fields: tuple[str, ...]) -> list[dict[str, str]]:
            rows = report.get(key)
            if not isinstance(rows, list):
                return []
            return [
                row for row in rows if isinstance(row, dict)
                and all(isinstance(row.get(field), str) for field in fields)
            ]

        entries = []
        paired_paths = set()
        for pair in image_rows("pairs", ("left", "right", "label", "left_title", "right_title")):
            left, right = pair["left"], pair["right"]
            if Path(left).is_file() and Path(right).is_file():
                entries.append({
                    "kind": "verify_pair", "label": pair["label"], "path": right,
                    "left_path": left, "left_title": pair["left_title"], "right_path": right,
                    "right_title": pair["right_title"], "artifact_version": version,
                })
                paired_paths.update((left, right))
        for item in image_rows("files", ("path", "label", "role")):
            path = item["path"]
            if path not in paired_paths and Path(path).is_file():
                entries.append({
                    "kind": "verify", "role": item["role"], "label": item["label"], "path": path,
                    "artifact_version": version,
                })
        return entries

    def _require_target(self) -> SessionBinding:
        if self.target_binding is None:
            raise CadError("no_active_session", "No Target session is bound")
        return self.target_binding

    def _binding_for(self, workspace: str) -> tuple[BridgeClient, SessionBinding]:
        if workspace == "target":
            return self.target, self._require_target()
        if self.source is None or self.source_binding is None:
            raise CadError("source_not_bound", "No active Source session is bound")
        return self.source, self.source_binding

    def _task_prompt(self, user_prompt: str = "") -> str:
        if self.workflow is None:
            return ""
        return build_task_prompt(
            self.workflow, user_prompt,
            source_info=self.source_info,
            warnings=self.warnings,
            has_source=self.source_binding is not None,
            revisions=self._task_revisions,
        )

    def _snapshot_provider(self) -> str:
        snapshot = {"target": self.call("cad_inspect")}
        if self.source_binding is not None:
            snapshot["source"] = self.call("cad_inspect", workspace="source")
        return json.dumps(snapshot, ensure_ascii=False)

    @staticmethod
    def _sync_system_prompt(loop: AgentLoop, system_prompt: str) -> None:
        messages = loop.messages
        if (
            messages
            and messages[0].role == "system"
            and messages[0].text == system_prompt
            and all(message.role != "system" for message in messages[1:])
        ):
            return
        loop.load_messages([
            Message(role="system", text=system_prompt),
            *(message for message in messages if message.role != "system"),
        ])

    def _init_loop(self) -> None:
        previous = self._loop
        model = self.model if previous is None or self.model is not None else previous._model
        if model is None:
            return
        system_prompt = build_system_prompt(include_references=self.workflow is not None)
        if self.target_binding is not None:
            executor = CadToolExecutor(
                self.target, self.target_binding,
                source=self.source, source_binding=self.source_binding,
                source_bbox=(self.source_info or {}).get("bbox"),
                workflow=self.workflow, source_path=(self.source_info or {}).get("source_path"),
                renders_dir=self.session_dir / "renders" if self.session_dir is not None else None,
                journal=self._journal,
            )
            tools = tuple(
                ToolDef(name, spec.description, spec.input_schema) for name, spec in TOOLS_BY_NAME.items()
            ) + (ToolDef(CALC_TOOL_NAME, CALC_TOOL_SPEC.description, CALC_TOOL_SPEC.input_schema),)
            snapshot = self._snapshot_provider
        else:
            executor = NoOpToolExecutor()
            tools = ()
            snapshot = None
        loop = AgentLoop(
            model, executor,
            tools=tools,
            system_prompt=system_prompt if previous is None else "",
            config=self.agent_config,
            snapshot_provider=snapshot,
            task_context_provider=self._task_prompt,
            session_id=self._session_id,
        )
        if previous is not None:
            loop.load_messages(previous.messages)
            self._sync_system_prompt(loop, system_prompt)
            loop.usage = previous.usage
            loop.last_usage = previous.last_usage
        else:
            loop.usage = self._usage
        loop.set_original_goal(self._task_goal)
        self._loop = loop

    def _load_reference_attachments(self) -> list[Attachment]:
        attachments = []
        for item in self.reference_images:
            raw_path = item.get("path")
            if not raw_path:
                raise CadError("missing_reference_image", "Reference image has no path")
            try:
                data = Path(raw_path).read_bytes()
            except FileNotFoundError:
                raise CadError("missing_reference_image", f"Reference image file missing: {raw_path}") from None
            attachments.append(Attachment(
                data, item.get("media_type") or "image/png", item.get("label") or "", pinned=True,
            ))
        return attachments

    def _persist_session(self) -> None:
        payload = self.status()
        payload.pop("last_usage")
        if source := self.source_binding or self._stored_source_binding:
            payload["source"] = source.to_dict()
        payload["pending_task_prompt"] = self._pending_task_prompt
        payload["task_goal"] = self._task_goal
        payload["task_revisions"] = list(self._task_revisions)
        self._store.persist_session(self._session_id, payload)

    def _reload_conversation(self) -> None:
        if self._loop is None:
            return
        loaded = self._store.reload_conversation(self._session_id)
        if loaded is not None:
            messages, usage = loaded
            if messages:
                self._loop.load_messages(messages)
                self._sync_system_prompt(self._loop, build_system_prompt(include_references=self.workflow is not None))
            if usage is not None:
                self._loop.usage = usage
