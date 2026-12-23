"""Anthropic Messages protocol adapter with signed thinking replay and cache breakpoints."""

from __future__ import annotations

import base64
import json
import threading
from typing import Any, Callable, Sequence

from REAgent.errors import ModelError
from REAgent.model.contracts import (
    Attachment,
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


def _content_blocks(text: str, attachments: Sequence[Attachment]) -> list[dict[str, Any]]:
    blocks = [{"type": "text", "text": text}] if text else []
    for att in attachments:
        if att.label:
            blocks.append({"type": "text", "text": att.label})
        encoded = base64.b64encode(att.data).decode("ascii")
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": att.media_type, "data": encoded}})
    return blocks


def _normalize_usage(raw_usage: dict[str, Any]) -> Usage:
    base = usage_int(raw_usage.get("input_tokens"))
    cache_read = usage_int(raw_usage.get("cache_read_input_tokens"))
    cache_write = usage_int(raw_usage.get("cache_creation_input_tokens"))
    return Usage(
        input_tokens=base,
        output_tokens=usage_int(raw_usage.get("output_tokens")),
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        total_input_tokens=base + cache_read + cache_write,
    )


class AnthropicClient:
    """Anthropic Messages client with prompt caching and signed thinking block preservation."""

    def __init__(
        self,
        config: ModelConfig,
        *,
        endpoint_url: str,
        opener: Any = None,
    ) -> None:
        self.config = config
        self.endpoint_url = endpoint_url
        self.identity = ["anthropic", endpoint_url, config.model]
        self._opener = opener

    def encode_messages(self, messages: Sequence[Message]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Project neutral messages into Anthropic system blocks and conversation rows."""

        system_blocks: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == "system":
                if msg.text:
                    system_blocks.append({"type": "text", "text": msg.text})
                continue

            if msg.role == "tool":
                tr = msg.tool_result
                tr_content = _content_blocks(tr.content, tr.attachments) if tr.attachments else tr.content
                block: dict[str, Any] = {"type": "tool_result", "tool_use_id": tr.call_id, "content": tr_content}
                if tr.is_error:
                    block["is_error"] = True
                rows.append({"role": "user", "content": [block]})
                continue

            if msg.role == "assistant":
                parts = self._encode_assistant_blocks(msg)
            else:
                parts = _content_blocks(msg.text, msg.attachments)
            if parts:
                rows.append({"role": msg.role, "content": parts})

        if self.config.enable_cache and system_blocks:
            system_blocks[-1]["cache_control"] = {"type": "ephemeral"}
        return system_blocks, rows

    def _encode_assistant_blocks(self, msg: Message) -> list[dict[str, Any]]:
        pdata = msg.provider_data
        if pdata is not None and pdata.get("identity") == self.identity:
            replay = pdata.get("blocks")
            if isinstance(replay, list):
                return list(replay)

        blocks: list[dict[str, Any]] = []
        if msg.text:
            blocks.append({"type": "text", "text": msg.text})
        for tc in msg.tool_calls:
            blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})

        return blocks

    def build_payload(self, messages: Sequence[Message], tools: Sequence[ToolDef]) -> dict[str, Any]:
        """Build the Anthropic Messages request body."""

        system_blocks, rows = self.encode_messages(messages)
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": rows,
            "max_tokens": self.config.max_tokens if self.config.max_tokens is not None else 16384,
            "stream": True,
        }

        if system_blocks:
            body["system"] = system_blocks

        if self.config.temperature is not None:
            body["temperature"] = self.config.temperature

        if self.config.reasoning_effort and self.config.reasoning_effort != "default":
            body["output_config"] = {"effort": self.config.reasoning_effort}

        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]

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
        """Execute one completion request against an Anthropic Messages endpoint."""

        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "anthropic-version": "2023-06-01",
            **self.config.extra_headers,
        }
        if self.config.api_key:
            headers["x-api-key"] = self.config.api_key
        return execute_http_request(
            self.endpoint_url,
            headers,
            self.build_payload(messages, tools),
            timeout=self.config.timeout,
            cancel=cancel,
            opener=self._opener,
            handle_sse=lambda resp, on_event: self._parse_sse(resp, on_text=on_text, cancel=cancel, mark_started=on_event),
            handle_json=lambda raw: self._parse_json(raw, on_text=on_text),
            session_id=session_id,
        )

    def _parse_sse(
        self,
        resp: Any,
        *,
        on_text: Callable[[str], None] | None,
        cancel: threading.Event | None,
        mark_started: Callable[[], None],
    ) -> ModelResponse:
        opened_index: int | None = None
        blocks: list[dict[str, Any]] = []
        stop_reason: str | None = None
        raw_usage: dict[str, Any] = {}
        for raw_data in iter_sse_events(resp, cancel=cancel):
            try:
                value = json.loads(raw_data)
            except json.JSONDecodeError as exc:
                raise ModelError("invalid_stream", f"Invalid JSON in Anthropic SSE stream: {exc.msg}") from None
            if not isinstance(value, dict) or not isinstance(value.get("type"), str):
                raise ModelError("invalid_stream", "Anthropic SSE event missing type")

            kind = value["type"]
            if kind == "error":
                raise_response_error(value.get("error"), raw_data)

            if kind == "message_start":
                msg = value.get("message")
                if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
                    raw_usage.update(msg["usage"])

            elif kind == "content_block_start":
                idx, block = value.get("index"), value.get("content_block")
                if opened_index is not None or type(idx) is not int or idx != len(blocks) or not isinstance(block, dict):
                    raise ModelError("invalid_stream", "Invalid Anthropic content_block_start")
                btype = block.get("type")
                if btype == "text":
                    initial = block.setdefault("text", "")
                    if not isinstance(initial, str):
                        raise ModelError("invalid_stream", "Invalid text block in Anthropic stream")
                    if initial and on_text is not None:
                        on_text(initial)
                elif btype == "thinking":
                    if not isinstance(block.get("thinking"), str):
                        block["thinking"] = ""
                    if not isinstance(block.setdefault("signature", ""), str):
                        raise ModelError("invalid_stream", "Invalid signature in Anthropic thinking block")
                elif btype not in ("tool_use", "redacted_thinking"):
                    raise ModelError("unsupported_response", f"Unsupported Anthropic content block {btype!r}")
                blocks.append(block)
                opened_index = idx

            elif kind == "content_block_delta":
                idx = value.get("index")
                delta = value.get("delta")
                if type(idx) is not int or idx != opened_index or not isinstance(delta, dict):
                    raise ModelError("invalid_stream", "Invalid Anthropic content_block_delta")
                block = blocks[idx]
                dtype = delta.get("type")
                if dtype == "text_delta" and block["type"] == "text" and isinstance(delta.get("text"), str):
                    block["text"] += delta["text"]
                    if delta["text"] and on_text is not None:
                        on_text(delta["text"])
                elif dtype == "thinking_delta" and block["type"] == "thinking" and isinstance(delta.get("thinking"), str):
                    block["thinking"] += delta["thinking"]
                elif dtype == "signature_delta" and block["type"] == "thinking" and isinstance(delta.get("signature"), str):
                    block["signature"] += delta["signature"]
                elif dtype == "input_json_delta" and block["type"] == "tool_use" and isinstance(delta.get("partial_json"), str):
                    block["input_json"] = block.get("input_json", "") + delta["partial_json"]
                else:
                    raise ModelError("unsupported_response", f"Unsupported Anthropic delta {dtype!r}")

            elif kind == "content_block_stop":
                idx = value.get("index")
                if type(idx) is not int or idx != opened_index:
                    raise ModelError("invalid_stream", "Invalid Anthropic content_block_stop")
                opened_index = None

            elif kind == "message_delta":
                delta = value.get("delta")
                if opened_index is not None or not isinstance(delta, dict):
                    raise ModelError("invalid_stream", "Invalid Anthropic message_delta")
                if isinstance(delta.get("stop_reason"), str) and delta["stop_reason"]:
                    stop_reason = delta["stop_reason"]
                if isinstance(value.get("usage"), dict):
                    raw_usage.update(value["usage"])

            elif kind == "message_stop":
                if opened_index is None:
                    return self._finalize_turn(blocks=blocks, stop_reason=stop_reason, raw_usage=raw_usage)
                break
            if blocks or stop_reason is not None:
                mark_started()

        raise ModelError("incomplete_stream", "Anthropic SSE stream ended before clean message_stop")

    def _parse_json(self, raw_bytes: bytes, *, on_text: Callable[[str], None] | None) -> ModelResponse:

        raw_text = raw_bytes.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ModelError("invalid_response", f"Invalid JSON response from Anthropic endpoint: {exc.msg}") from None

        if not isinstance(data, dict):
            raise ModelError("invalid_response", "Anthropic JSON response must be an object")
        if data.get("type") == "error" or data.get("error") is not None:
            raise_response_error(data.get("error"), raw_text)

        raw_blocks = data.get("content")
        if not isinstance(raw_blocks, list):
            raise ModelError("invalid_response", "Anthropic JSON response missing content list")

        return self._finalize_turn(
            blocks=raw_blocks,
            stop_reason=data.get("stop_reason"),
            raw_usage=data.get("usage") if isinstance(data.get("usage"), dict) else {},
            on_text=on_text,
        )

    def _finalize_turn(
        self,
        *,
        blocks: list[Any],
        stop_reason: str | None,
        raw_usage: dict[str, Any],
        on_text: Callable[[str], None] | None = None,
    ) -> ModelResponse:

        if stop_reason not in ("end_turn", "tool_use"):
            raise ModelError(
                "incomplete_response",
                f"Anthropic response finished with unsupported stop_reason {stop_reason!r}",
                details={"stop_reason": stop_reason},
            )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        replay_blocks: list[dict[str, Any]] = []
        for block in blocks:
            if not isinstance(block, dict):
                raise ModelError("invalid_response", "Anthropic content block must be a JSON object")
            btype = block.get("type")
            if btype == "text":
                text = block.get("text")
                if isinstance(text, str):
                    text_parts.append(text)
                    replay_blocks.append({"type": "text", "text": text})
                    if text and on_text is not None:
                        on_text(text)

            elif btype == "tool_use":
                cid, cname = block.get("id"), block.get("name")
                if not isinstance(cid, str) or not cid or not isinstance(cname, str) or not cname:
                    raise ModelError("invalid_stream", "Anthropic tool_use block missing string id or name")
                raw_args = block.get("input_json", "")
                if raw_args:
                    parsed_args, parse_err = parse_tool_arguments(raw_args)
                elif "input" in block:
                    native_input = block["input"]
                    raw_args = json.dumps(native_input, ensure_ascii=False)
                    if isinstance(native_input, dict):
                        parsed_args, parse_err = native_input, None
                    else:
                        parsed_args, parse_err = {}, f"Tool input must be JSON object, got {type(native_input).__name__}"
                else:
                    parsed_args, parse_err = {}, "Anthropic tool_use block missing input object"
                tool_calls.append(ToolCall(id=cid, name=cname, arguments=parsed_args, raw_arguments=raw_args, parse_error=parse_err))
                replay_blocks.append({"type": "tool_use", "id": cid, "name": cname, "input": parsed_args})

            elif btype == "thinking":
                sig = block.get("signature")
                if not isinstance(sig, str) or not sig:
                    raise ModelError("invalid_stream", "Anthropic thinking block missing signature")
                thinking = block.get("thinking")
                replay_blocks.append({"type": "thinking", "thinking": thinking if isinstance(thinking, str) else "", "signature": sig})

            elif btype == "redacted_thinking":
                data = block.get("data")
                if not isinstance(data, str):
                    raise ModelError("invalid_stream", "Invalid redacted_thinking block")
                replay_blocks.append({"type": "redacted_thinking", "data": data})

            else:
                raise ModelError("unsupported_response", f"Unsupported Anthropic content block {btype!r}")

        if stop_reason == "end_turn" and tool_calls:
            raise ModelError(
                "incomplete_response",
                f"Anthropic stop_reason {stop_reason!r} inconsistent with {len(tool_calls)} tool_use block(s)",
                details={"stop_reason": stop_reason},
            )
        has_thinking = any(b.get("type") in ("thinking", "redacted_thinking") for b in replay_blocks)
        provider_data = {"identity": list(self.identity), "blocks": replay_blocks} if has_thinking else None

        return ModelResponse(
            message=Message(role="assistant", text="".join(text_parts), tool_calls=tuple(tool_calls), provider_data=provider_data),
            usage=_normalize_usage(raw_usage),
        )
