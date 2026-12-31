"""Linear single-threaded AgentLoop with Append-only cache preservation and compaction."""

from __future__ import annotations

import json
import threading
import time
from typing import Callable, Sequence

from REAgent.errors import ModelError, REAgentError
from REAgent.agent.context import compact_with_summary, evict_old_images, evict_old_tool_outputs, has_compactable_history
from REAgent.agent.contracts import AgentConfig, AgentEvent, AgentResult, ToolExecutor
from REAgent.model.contracts import (
    Attachment,
    Message,
    ModelClient,
    ModelResponse,
    ToolCall,
    ToolDef,
    ToolResult,
    Usage,
)


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _batch_stop(recent_errors: Sequence[tuple[str, str, str]], cancel: threading.Event | None) -> str | None:
    if cancel is not None and cancel.is_set():
        return "cancelled"
    if len(recent_errors) >= 3 and recent_errors[-3] == recent_errors[-2] == recent_errors[-1]:
        return "stalled"
    return None


class AgentLoop:
    """Sequential CAD-agnostic tool loop keeping conversation history append-only by default."""

    def __init__(
        self,
        model: ModelClient,
        executor: ToolExecutor,
        *,
        tools: Sequence[ToolDef] = (),
        system_prompt: str = "",
        config: AgentConfig | None = None,
        snapshot_provider: Callable[[], str] | None = None,
        task_context_provider: Callable[[], str] | None = None,
        session_id: str | None = None,
    ) -> None:
        self._model = model
        self.executor = executor
        self._tools = tools
        self.config = config or AgentConfig()
        self._snapshot_provider = snapshot_provider
        self._task_context_provider = task_context_provider
        self._session_id = session_id
        self._messages: list[Message] = [Message(role="system", text=system_prompt)] if system_prompt else []
        self._original_goal: str | None = None
        self.usage = Usage()
        self.last_usage: Usage | None = None

    @property
    def messages(self) -> Sequence[Message]:
        """Return the current conversation history."""
        return self._messages

    def load_messages(self, messages: Sequence[Message]) -> None:
        """Replace conversation history from persisted messages (e.g. session resume)."""

        self._messages = list(messages)
        self.last_usage = None

    def append_exchange(self, user_text: str, assistant_text: str, *, usage: Usage | None = None) -> None:
        """Record a text-only exchange while preserving the modeling turn's context watermark."""
        self._messages.extend((Message(role="user", text=user_text), Message(role="assistant", text=assistant_text)))
        if usage is not None:
            self.usage = self.usage.add(usage)

    def set_original_goal(self, goal: str | None) -> None:
        """Record an explicit reconstruction goal to preserve across later compactions."""

        clean = (goal or "").strip()
        if clean:
            self._original_goal = clean

    def _retract_first_input(self, message: Message | None, step: int) -> None:
        if step == 1 and message is not None and self._messages[-1] is message:
            self._messages.pop()

    def _emit(self, on_event: Callable[[AgentEvent], None] | None, kind: str, step: int, data: dict) -> None:
        if on_event is not None:
            on_event(AgentEvent(kind=kind, step=step, data=data))

    def compact(
        self,
        *,
        reason: str = "manual",
        on_event: Callable[[AgentEvent], None] | None = None,
        cancel: threading.Event | None = None,
        step: int = 0,
    ) -> bool:
        """Compact conversation history via Stage 1 image eviction or Stage 2 summary reset."""

        started = time.monotonic()
        overflow = reason == "context_overflow"
        if reason != "manual" and (not overflow or not has_compactable_history(self._messages)):
            evicted_msgs, evicted_images = evict_old_images(self._messages, drop_all=overflow)
            candidate = evicted_msgs if evicted_msgs is not None else self._messages
            if not overflow:
                evicted_text_msgs, evicted_tools = evict_old_tool_outputs(candidate)
            else:
                evicted_text_msgs, evicted_tools = None, 0
            if evicted_images > 0 or evicted_tools > 0:
                self._messages = evicted_text_msgs if evicted_text_msgs is not None else candidate
                self.last_usage = None
                if overflow:
                    stage = "drop_overflow_images"
                elif evicted_tools > 0:
                    stage = "evict_stale_results"
                else:
                    stage = "evict_images"
                self._emit(on_event, "compacted", step, {"stage": stage, "duration_ms": _elapsed_ms(started)})
                return True

        if reason == "high_water" and not has_compactable_history(self._messages):
            self._emit(on_event, "warning", step, {"message": "Skipped high-water compaction: no older turns yet"})
            return False

        new_msgs, summary_usage = compact_with_summary(
            self._messages,
            self._model,
            context_window=self.config.context_window,
            snapshot_provider=self._snapshot_provider,
            task_context_provider=self._task_context_provider,
            original_goal=self._original_goal,
            reason=reason,
            drop_pending_images=overflow,
            cancel=cancel,
            on_warning=lambda msg: self._emit(on_event, "warning", step, {"message": msg}),
            session_id=self._session_id,
        )
        self._messages = new_msgs
        self.usage = self.usage.add(summary_usage)
        self.last_usage = None
        stage = "summary_drop_pending_images" if overflow else "summary_reset"
        self._emit(on_event, "compacted", step, {"stage": stage, "duration_ms": _elapsed_ms(started)})
        return True

    def _complete_step(
        self,
        *,
        step: int,
        on_event: Callable[[AgentEvent], None] | None,
        cancel: threading.Event | None,
    ) -> tuple[ModelResponse, int]:
        def handle_text(chunk: str) -> None:
            if chunk:
                self._emit(on_event, "text_delta", step, {"text": chunk})

        started = time.monotonic()
        try:
            resp = self._model.complete(
                self._messages, self._tools, on_text=handle_text, cancel=cancel, session_id=self._session_id,
            )
        except ModelError as exc:
            if exc.code != "context_overflow":
                raise
            warning_data = {"message": str(exc), "error_code": exc.code, "duration_ms": _elapsed_ms(started)}
            if retries := (exc.details or {}).get("retries"):
                warning_data["retries"] = retries
            self._emit(on_event, "warning", step, warning_data)
            self.compact(reason="context_overflow", on_event=on_event, cancel=cancel, step=step)
            started = time.monotonic()
            resp = self._model.complete(
                self._messages, self._tools, on_text=handle_text, cancel=cancel, session_id=self._session_id,
            )
        return resp, _elapsed_ms(started)

    def _append_tool_result(
        self,
        result: ToolResult,
        *,
        step: int,
        on_event: Callable[[AgentEvent], None] | None,
        stage: str | None = None,
        error: str | None = None,
    ) -> None:
        self._messages.append(Message(role="tool", tool_result=result))
        tool_data = {
            "call_id": result.call_id,
            "name": result.name,
            "is_error": result.is_error,
            "outcome_uncertain": result.outcome_uncertain,
            "has_attachments": bool(result.attachments),
        }
        if stage is not None:
            tool_data["stage"] = stage
        if error is not None:
            tool_data["error"] = error
        self._emit(on_event, "tool_end", step, tool_data)

    def _fill_skipped_calls(
        self,
        remaining: Sequence[ToolCall],
        reason_text: str,
        *,
        step: int,
        on_event: Callable[[AgentEvent], None] | None,
    ) -> None:
        for call in remaining:
            skipped = ToolResult(call_id=call.id, name=call.name, content=reason_text, is_error=True)
            self._append_tool_result(skipped, step=step, on_event=on_event, stage="skipped", error=reason_text)

    def run(
        self,
        user_text: str = "",
        *,
        attachments: Sequence[Attachment] = (),
        on_event: Callable[[AgentEvent], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> AgentResult:
        """Run the linear LLM <-> tool execution loop until completion or stop bound."""

        appended_msg: Message | None = None
        if user_text or attachments:
            appended_msg = Message(role="user", text=user_text, attachments=tuple(attachments))
            self._messages.append(appended_msg)

        recent_errors: list[tuple[str, str, str]] = []
        last_text = ""

        for step in range(1, self.config.max_steps + 1):
            if cancel is not None and cancel.is_set():
                self._retract_first_input(appended_msg, step)
                return AgentResult(status="cancelled", final_text=last_text, usage=self.usage, steps=step - 1)

            if self.last_usage is not None and self.last_usage.total_input_tokens >= self.config.context_window * 0.8:
                started = time.monotonic()
                try:
                    self.compact(reason="high_water", on_event=on_event, cancel=cancel, step=step)
                except ModelError as exc:
                    duration_ms = _elapsed_ms(started)
                    self._retract_first_input(appended_msg, step)
                    status = "cancelled" if exc.code == "cancelled" else "error"
                    self._emit(on_event, "error", step, {**exc.to_dict(), "duration_ms": duration_ms})
                    return AgentResult(status=status, final_text=last_text, usage=self.usage, steps=step - 1, error=str(exc))

            self._emit(on_event, "turn_start", step, {})
            started = time.monotonic()
            try:
                resp, model_duration_ms = self._complete_step(step=step, on_event=on_event, cancel=cancel)
            except ModelError as exc:
                duration_ms = _elapsed_ms(started)
                self._retract_first_input(appended_msg, step)
                status = "cancelled" if exc.code == "cancelled" else "error"
                self._emit(on_event, "error", step, {**exc.to_dict(), "duration_ms": duration_ms})
                self._emit(on_event, "turn_end", step, {"status": status})
                return AgentResult(status=status, final_text=last_text, usage=self.usage, steps=step, error=str(exc))

            self.last_usage = resp.usage
            self.usage = self.usage.add(resp.usage)
            message = resp.message
            last_text = message.text
            self._messages.append(message)
            calls = message.tool_calls
            assistant_data = {"text": last_text, "usage": resp.usage.to_dict(), "duration_ms": model_duration_ms}
            thinking = "\n\n".join(
                block["thinking"] for block in (message.provider_data or {}).get("blocks", ())
                if block["type"] == "thinking" and block["thinking"]
            )
            if thinking:
                assistant_data["thinking"] = thinking
            if resp.retries > 0:
                assistant_data["retries"] = resp.retries
            if calls:
                assistant_data["tool_calls"] = [call.name for call in calls]
            self._emit(on_event, "assistant_message", step, assistant_data)

            if not calls:
                self._emit(on_event, "turn_end", step, {"status": "completed"})
                return AgentResult(status="completed", final_text=last_text, usage=self.usage, steps=step)

            for idx, call in enumerate(calls):
                if cancel is not None and cancel.is_set():
                    self._fill_skipped_calls(
                        calls[idx:],
                        "Cancelled before tool execution.",
                        step=step,
                        on_event=on_event,
                    )
                    self._emit(on_event, "turn_end", step, {"status": "cancelled"})
                    return AgentResult(status="cancelled", final_text=last_text, usage=self.usage, steps=step)

                tool_data: dict[str, str] = {"name": call.name, "call_id": call.id}
                target = call.arguments.get("name") or call.arguments.get("object_name")
                if isinstance(target, str) and target:
                    tool_data["object"] = target
                self._emit(on_event, "tool_start", step, tool_data)
                if call.parse_error:
                    result = ToolResult(call_id=call.id, name=call.name, content=call.parse_error, is_error=True)
                else:
                    try:
                        result = self.executor.execute(call)
                    except REAgentError as exc:
                        err_text = f"{exc.code}: {exc}"
                        if details := exc.details:
                            err_text = f"{err_text}\ndetails: {json.dumps(details, ensure_ascii=False)}"
                        result = ToolResult(call_id=call.id, name=call.name, content=err_text, is_error=True)
                self._append_tool_result(
                    result, step=step, on_event=on_event,
                    stage="parse" if call.parse_error else None, error=call.parse_error or None,
                )

                if result.outcome_uncertain:
                    self._fill_skipped_calls(
                        calls[idx + 1 :],
                        "Skipped: preceding write operation outcome is uncertain.",
                        step=step,
                        on_event=on_event,
                    )
                    self._emit(on_event, "turn_end", step, {"status": "uncertain_outcome"})
                    return AgentResult(
                        status="uncertain_outcome",
                        final_text=result.content,
                        usage=self.usage,
                        steps=step,
                        error=result.content,
                    )

                if result.is_error:
                    args_key = call.raw_arguments if call.parse_error else json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)
                    recent_errors.append((call.name, args_key, result.content))
                else:
                    recent_errors.clear()

            stop_reason = _batch_stop(recent_errors, cancel)
            status = stop_reason or ("max_steps" if step == self.config.max_steps else "continue")
            self._emit(on_event, "turn_end", step, {"status": status})
            if stop_reason is not None:
                return AgentResult(
                    status=stop_reason,
                    final_text=last_text,
                    usage=self.usage,
                    steps=step,
                    error=recent_errors[-1][2] if stop_reason == "stalled" else None,
                )

        return AgentResult(status="max_steps", final_text=last_text, usage=self.usage, steps=self.config.max_steps)
