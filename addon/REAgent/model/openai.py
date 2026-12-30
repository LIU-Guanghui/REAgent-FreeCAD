"""OpenAI Chat Completions protocol adapter covering OpenAI-compatible endpoints."""

from __future__ import annotations

import base64
import json
import threading
from typing import Any, Callable, Sequence

from REAgent.errors import ModelError
from REAgent.model.contracts import (
    Message,
    ModelConfig,
    ModelResponse,
    ToolCall,
    ToolDef,
    Usage,
    parse_tool_arguments,
    usage_int,
)
from REAgent.model.http import execute_http_request, iter_sse_events, raise_response_error


def _encode_image_url_part(media_type: str, data: bytes) -> dict[str, Any]:
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{encoded}"}}


def _extract_usage(raw_usage: Any) -> Usage:
    if not isinstance(raw_usage, dict):
        return Usage()

    prompt_tokens = usage_int(raw_usage.get("prompt_tokens"))
    details = raw_usage.get("prompt_tokens_details")
    cached = usage_int(details.get("cached_tokens")) if isinstance(details, dict) else 0

    return Usage(
        input_tokens=prompt_tokens,
        output_tokens=usage_int(raw_usage.get("completion_tokens")),
        cache_read_tokens=cached,
        total_input_tokens=prompt_tokens,
    )


class OpenAIClient:
    """Chat Completions client with batched tool-image encoding and unified reasoning replay."""

    def __init__(
        self,
        config: ModelConfig,
        *,
        endpoint_url: str,
        opener: Any = None,
    ) -> None:
        self.config = config
        self.endpoint_url = endpoint_url
        self.identity = ["openai", endpoint_url, config.model]
        self._opener = opener

    def encode_messages(self, messages: Sequence[Message]) -> list[dict[str, Any]]:
        """Project neutral messages into Chat Completions payload rows."""
        rows: list[dict[str, Any]] = []
        idx = 0
        total = len(messages)
        while idx < total:
            msg = messages[idx]
            if msg.role == "tool":
                batch_images: list[tuple[str, Any]] = []
                while idx < total and messages[idx].role == "tool":
                    tr = messages[idx].tool_result
                    rows.append({"role": "tool", "tool_call_id": tr.call_id, "content": tr.content})
                    for att in tr.attachments:
                        batch_images.append((tr.call_id, att))
                    idx += 1
                if batch_images:
                    parts: list[dict[str, Any]] = [{"type": "text", "text": "Images produced by the preceding tool call(s):"}]
                    for call_id, att in batch_images:
                        tag = f"[tool_result:{call_id}] {att.label}".strip()
                        parts.append({"type": "text", "text": tag})
                        parts.append(_encode_image_url_part(att.media_type, att.data))
                    rows.append({"role": "user", "content": parts})
                continue

            if msg.role == "assistant":
                rows.append(self._encode_assistant(msg))

            elif msg.role == "user" and msg.attachments:
                parts = []
                if msg.text:
                    parts.append({"type": "text", "text": msg.text})
                for att in msg.attachments:
                    if att.label:
                        parts.append({"type": "text", "text": att.label})
                    parts.append(_encode_image_url_part(att.media_type, att.data))
                rows.append({"role": "user", "content": parts})

            else:
                rows.append({"role": msg.role, "content": msg.text})

            idx += 1

        return rows

    def _encode_assistant(self, msg: Message) -> dict[str, Any]:
        entry: dict[str, Any] = {"role": "assistant", "content": msg.text}
        pdata = msg.provider_data
        if pdata is None or pdata.get("identity") != self.identity:
            pdata = {}
        call_extras = pdata.get("call_extras")
        if not isinstance(call_extras, dict):
            call_extras = {}

        if msg.tool_calls:
            encoded_calls: list[dict[str, Any]] = []
            for tc in msg.tool_calls:
                raw_args = tc.raw_arguments if tc.raw_arguments else json.dumps(tc.arguments, ensure_ascii=False)
                item: dict[str, Any] = {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": raw_args},
                }
                if tc.id in call_extras:
                    item["extra_content"] = call_extras[tc.id]
                encoded_calls.append(item)
            entry["tool_calls"] = encoded_calls

        if "reasoning_content" in pdata:
            entry["reasoning_content"] = pdata["reasoning_content"]
        if "extra_content" in pdata:
            entry["extra_content"] = pdata["extra_content"]

        return entry

    def build_payload(self, messages: Sequence[Message], tools: Sequence[ToolDef]) -> dict[str, Any]:
        """Build the Chat Completions request body."""

        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": self.encode_messages(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        if self.config.max_tokens is not None:
            body["max_tokens"] = self.config.max_tokens

        if self.config.temperature is not None:
            body["temperature"] = self.config.temperature

        if self.config.reasoning_effort and self.config.reasoning_effort != "default":
            body["reasoning_effort"] = self.config.reasoning_effort

        if tools:
            body["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in tools
            ]

        return body

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDef] = (),
        *,
        on_text: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
        session_id: str | None = None,
    ) -> ModelResponse:
        """Execute one completion request against a Chat Completions endpoint."""

        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            **self.config.extra_headers,
        }
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return execute_http_request(
            self.endpoint_url,
            headers,
            self.build_payload(messages, tools),
            timeout=self.config.timeout,
            cancel=cancel,
            opener=self._opener,
            handle_sse=lambda resp: self._parse_sse(resp, on_text=on_text, cancel=cancel),
            handle_json=lambda raw: self._parse_json(raw, on_text=on_text),
            session_id=session_id,
        )

    def _parse_sse(
        self,
        resp: Any,
        *,
        on_text: Callable[[str], None] | None,
        cancel: threading.Event | None,
    ) -> ModelResponse:
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        msg_extra: dict[str, Any] | None = None
        calls: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        raw_usage: dict[str, Any] | None = None
        saw_done = False
        for raw_data in iter_sse_events(resp, cancel=cancel):
            if raw_data == "[DONE]":
                saw_done = True
                break
            try:
                chunk = json.loads(raw_data)
            except json.JSONDecodeError as exc:
                raise ModelError("invalid_stream", f"Invalid JSON chunk in OpenAI SSE stream: {exc.msg}") from None
            if not isinstance(chunk, dict):
                raise ModelError("invalid_stream", "OpenAI SSE chunk must decode to a JSON object")
            if chunk.get("error") is not None:
                raise_response_error(chunk["error"], raw_data)
            if isinstance(chunk.get("usage"), dict):
                raw_usage = chunk["usage"]
            choices = chunk.get("choices")
            if choices == []:
                continue
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ModelError("invalid_stream", "OpenAI SSE chunk missing valid choices")
            choice = choices[0]
            fr = choice.get("finish_reason")
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                raise ModelError("invalid_stream", "OpenAI SSE delta must be a JSON object")
            if isinstance(fr, str) and fr:
                finish_reason = fr
            if delta.get("refusal"):
                raise ModelError("refusal", str(delta["refusal"]))
            rc = delta.get("reasoning_content")
            if isinstance(rc, str) and rc:
                reasoning_parts.append(rc)
            ec = delta.get("extra_content")
            if isinstance(ec, dict):
                msg_extra = (msg_extra or {}) | ec
            txt = delta.get("content")
            if isinstance(txt, str) and txt:
                text_parts.append(txt)
                if on_text is not None:
                    on_text(txt)
            tc_frags = delta.get("tool_calls") or []
            if not isinstance(tc_frags, list):
                raise ModelError("invalid_stream", "OpenAI SSE tool_calls must be a list")
            for frag in tc_frags:
                _merge_tool_fragment(frag, calls)

        if not saw_done:
            calls_complete = all(
                isinstance(call["id"], str)
                and call["id"]
                and isinstance(call["name"], str)
                and call["name"]
                and call["arg_type_error"] is None
                and parse_tool_arguments(call["arguments"])[1] is None
                for call in calls.values()
            )
            if finish_reason not in ("stop", "tool_calls") or not calls_complete:
                raise ModelError("incomplete_stream", "OpenAI SSE stream ended without [DONE] marker")
        return self._finalize_turn(
            text="".join(text_parts),
            reasoning="".join(reasoning_parts),
            msg_extra=msg_extra,
            calls=[calls[i] for i in sorted(calls)],
            finish_reason=finish_reason,
            raw_usage=raw_usage,
        )

    def _parse_json(self, raw_bytes: bytes, *, on_text: Callable[[str], None] | None) -> ModelResponse:
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ModelError("invalid_response", f"Invalid JSON response from OpenAI endpoint: {exc.msg}") from None
        if not isinstance(data, dict):
            raise ModelError("invalid_response", "OpenAI JSON response must be an object")
        if data.get("error") is not None:
            raise_response_error(data["error"], raw_text)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelError("invalid_response", "OpenAI JSON response missing choices")
        choice = choices[0]
        msg = choice.get("message")
        if not isinstance(msg, dict):
            raise ModelError("invalid_response", "OpenAI JSON choice missing message")
        if msg.get("refusal"):
            raise ModelError("refusal", str(msg["refusal"]))
        content = msg.get("content")
        text = content if isinstance(content, str) else ""
        reasoning = msg.get("reasoning_content")
        extra = msg.get("extra_content")
        if text and on_text is not None:
            on_text(text)
        calls: list[dict[str, Any]] = []
        for raw_tc in msg.get("tool_calls") or ():
            if not isinstance(raw_tc, dict):
                raise ModelError("invalid_response", "Invalid tool call entry in OpenAI JSON response")
            fn = raw_tc.get("function") if isinstance(raw_tc.get("function"), dict) else {}
            raw_arg_val = fn.get("arguments")
            if raw_arg_val is None:
                arg_str = ""
                arg_err = "Tool call arguments missing or null"
            elif isinstance(raw_arg_val, str):
                arg_str = raw_arg_val
                arg_err = None
            else:
                arg_str = json.dumps(raw_arg_val, ensure_ascii=False)
                arg_err = f"Tool arguments must be JSON string, got {type(raw_arg_val).__name__}"
            calls.append(
                {
                    "id": raw_tc.get("id"),
                    "name": fn.get("name"),
                    "arguments": arg_str,
                    "arg_type_error": arg_err,
                    "extra_content": raw_tc.get("extra_content"),
                }
            )
        return self._finalize_turn(
            text=text,
            reasoning=reasoning if isinstance(reasoning, str) else "",
            msg_extra=extra if isinstance(extra, dict) else None,
            calls=calls,
            finish_reason=choice.get("finish_reason"),
            raw_usage=data.get("usage"),
        )

    def _finalize_turn(
        self,
        *,
        text: str,
        reasoning: str,
        msg_extra: dict[str, Any] | None,
        calls: list[dict[str, Any]],
        finish_reason: str | None,
        raw_usage: Any,
    ) -> ModelResponse:
        if finish_reason not in ("stop", "tool_calls"):
            raise ModelError(
                "incomplete_response",
                f"Model finished with unsupported reason {finish_reason!r}",
                details={"finish_reason": finish_reason},
            )

        tool_calls: list[ToolCall] = []
        call_extras: dict[str, Any] = {}
        for call in calls:
            cid, cname, raw_args = call["id"], call["name"], call["arguments"]
            if not isinstance(cid, str) or not cid or not isinstance(cname, str) or not cname:
                raise ModelError("invalid_stream", "Tool call missing string id or name")
            if call["arg_type_error"] is not None:
                parsed_args, parse_err = {}, call["arg_type_error"]
            else:
                parsed_args, parse_err = parse_tool_arguments(raw_args)
            tool_calls.append(ToolCall(id=cid, name=cname, arguments=parsed_args, raw_arguments=raw_args, parse_error=parse_err))
            if isinstance(call["extra_content"], dict):
                call_extras[cid] = call["extra_content"]

        provider_data: dict[str, Any] | None = None
        if reasoning or msg_extra is not None or call_extras:
            provider_data = {"identity": list(self.identity)}
            if reasoning:
                provider_data["reasoning_content"] = reasoning
            if msg_extra is not None:
                provider_data["extra_content"] = msg_extra
            if call_extras:
                provider_data["call_extras"] = call_extras

        return ModelResponse(
            message=Message(role="assistant", text=text, tool_calls=tuple(tool_calls), provider_data=provider_data),
            usage=_extract_usage(raw_usage),
        )


def _merge_tool_fragment(frag: Any, calls: dict[int, dict[str, Any]]) -> None:
    if not isinstance(frag, dict):
        raise ModelError("invalid_stream", "Tool call fragment must be a JSON object")
    idx = frag.get("index", len(calls))
    if type(idx) is not int or idx < 0:
        raise ModelError("invalid_stream", "Tool call index must be a non-negative integer")

    slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": "", "extra_content": None, "arg_type_error": None})
    if isinstance(frag.get("id"), str) and frag["id"]:
        slot["id"] = frag["id"]
    if isinstance(frag.get("extra_content"), dict):
        slot["extra_content"] = (slot["extra_content"] or {}) | frag["extra_content"]

    fn = frag.get("function")
    if isinstance(fn, dict):
        if isinstance(fn.get("name"), str) and fn["name"]:
            slot["name"] += fn["name"]
        if "arguments" in fn and fn["arguments"] is not None:
            if isinstance(fn["arguments"], str):
                slot["arguments"] += fn["arguments"]
            else:
                slot["arg_type_error"] = f"Tool arguments must be JSON string, got {type(fn['arguments']).__name__}"
