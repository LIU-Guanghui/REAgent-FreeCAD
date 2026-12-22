"""CAD-agnostic model contracts and usage accounting."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import threading
from typing import Any, Callable, Protocol, Sequence

from REAgent.errors import ModelError

_VALID_ROLES = ("system", "user", "assistant", "tool")


def usage_int(raw: Any) -> int:
    """Read a non-negative integer token count from an API response."""
    return max(0, raw) if type(raw) is int else 0


def parse_tool_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Parse raw JSON tool arguments into a dict, returning a structured parse error instead of crashing."""

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, f"Invalid tool arguments JSON: {exc.msg}"

    if not isinstance(parsed, dict):
        return {}, f"Tool arguments must decode to a JSON object, got {type(parsed).__name__}"

    return parsed, None


@dataclass(frozen=True, slots=True)
class Attachment:
    """Binary image attachment attached to a user turn or tool result."""

    data: bytes
    media_type: str = "image/png"
    label: str = ""
    pinned: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize attachment to JSON-safe dictionary."""

        return {
            "data": base64.b64encode(self.data).decode("ascii"),
            "media_type": self.media_type,
            "label": self.label,
            "pinned": self.pinned,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Attachment:
        """Deserialize an Attachment from dictionary form."""

        if not isinstance(raw, dict) or not isinstance(raw.get("data"), str):
            raise ModelError("invalid_message", "Attachment requires a JSON object with base64 string 'data'")

        try:
            decoded = base64.b64decode(raw["data"], validate=True)
        except ValueError as exc:
            raise ModelError("invalid_message", f"Invalid attachment base64 data: {exc}") from None

        return cls(
            data=decoded,
            media_type=raw.get("media_type", "image/png"),
            label=raw.get("label", ""),
            pinned=raw.get("pinned", False),
        )


@dataclass(frozen=True, slots=True)
class ToolDef:
    """Protocol-neutral tool definition passed to model adapters."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Model-emitted tool invocation with parsed dict and optional JSON error."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""
    parse_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize ToolCall to JSON-safe dictionary."""

        return {
            "id": self.id,
            "name": self.name,
            "arguments": self.arguments,
            "raw_arguments": self.raw_arguments,
            "parse_error": self.parse_error,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> ToolCall:
        """Deserialize ToolCall from dictionary form."""

        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("name"), str):
            raise ModelError("invalid_message", "ToolCall requires string 'id' and 'name'")

        args = raw.get("arguments", {})
        if not isinstance(args, dict):
            raise ModelError("invalid_message", "ToolCall 'arguments' must be a JSON object")

        parse_error = raw.get("parse_error")
        if parse_error is not None and not isinstance(parse_error, str):
            raise ModelError("invalid_message", "ToolCall 'parse_error' must be a string or null")

        return cls(
            id=raw["id"],
            name=raw["name"],
            arguments=args,
            raw_arguments=raw.get("raw_arguments", ""),
            parse_error=parse_error,
        )


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Tool execution output fed back to the model and session loop."""

    call_id: str
    name: str
    content: str
    is_error: bool = False
    attachments: tuple[Attachment, ...] = ()
    outcome_uncertain: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize ToolResult to JSON-safe dictionary."""

        return {
            "call_id": self.call_id,
            "name": self.name,
            "content": self.content,
            "is_error": self.is_error,
            "attachments": [att.to_dict() for att in self.attachments],
            "outcome_uncertain": self.outcome_uncertain,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> ToolResult:
        """Deserialize ToolResult from dictionary form."""

        if not isinstance(raw, dict) or not isinstance(raw.get("call_id"), str) or not isinstance(raw.get("name"), str):
            raise ModelError("invalid_message", "ToolResult requires string 'call_id' and 'name'")

        raw_atts = raw.get("attachments")
        if not isinstance(raw_atts, list):
            raise ModelError("invalid_message", "ToolResult 'attachments' must be a list")

        return cls(
            call_id=raw["call_id"],
            name=raw["name"],
            content=raw.get("content", ""),
            is_error=raw.get("is_error", False),
            attachments=tuple(Attachment.from_dict(item) for item in raw_atts),
            outcome_uncertain=raw.get("outcome_uncertain", False),
        )


@dataclass(frozen=True, slots=True)
class Usage:
    """API-measured token usage with normalized total_input_tokens."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    total_input_tokens: int = 0

    def add(self, other: Usage) -> Usage:
        """Return summed token usage across multiple model turns."""

        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            total_input_tokens=self.total_input_tokens + other.total_input_tokens,
        )

    def to_dict(self) -> dict[str, int]:
        """Serialize Usage to JSON-safe dictionary."""

        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "total_input_tokens": self.total_input_tokens,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Usage:
        """Deserialize Usage from dictionary form."""

        return cls(
            input_tokens=raw.get("input_tokens", 0),
            output_tokens=raw.get("output_tokens", 0),
            cache_read_tokens=raw.get("cache_read_tokens", 0),
            cache_write_tokens=raw.get("cache_write_tokens", 0),
            total_input_tokens=raw.get("total_input_tokens", 0),
        )


@dataclass(frozen=True, slots=True)
class Message:
    """Protocol-neutral conversation message with optional opaque provider_data."""

    role: str
    text: str = ""
    attachments: tuple[Attachment, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    tool_result: ToolResult | None = None
    provider_data: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize Message to JSON-safe dictionary for cross-process persistence."""

        return {
            "role": self.role,
            "text": self.text,
            "attachments": [att.to_dict() for att in self.attachments],
            "tool_calls": [tc.to_dict() for tc in self.tool_calls],
            "tool_result": self.tool_result.to_dict() if self.tool_result is not None else None,
            "provider_data": self.provider_data,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Message:
        """Deserialize Message from JSON dictionary."""

        if not isinstance(raw, dict) or raw.get("role") not in _VALID_ROLES:
            raise ModelError("invalid_message", f"Message requires role in {sorted(_VALID_ROLES)}")

        raw_atts = raw.get("attachments")
        raw_calls = raw.get("tool_calls")
        if not isinstance(raw_atts, list) or not isinstance(raw_calls, list):
            raise ModelError("invalid_message", "Message 'attachments' and 'tool_calls' must be lists")

        tr_raw = raw.get("tool_result")
        pdata = raw.get("provider_data")
        if pdata is not None and not isinstance(pdata, dict):
            raise ModelError("invalid_message", "Message 'provider_data' must be a JSON object or null")

        return cls(
            role=raw["role"],
            text=raw.get("text", ""),
            attachments=tuple(Attachment.from_dict(item) for item in raw_atts),
            tool_calls=tuple(ToolCall.from_dict(item) for item in raw_calls),
            tool_result=ToolResult.from_dict(tr_raw) if tr_raw is not None else None,
            provider_data=pdata,
        )


@dataclass(frozen=True, slots=True)
class ModelConfig:
    """Configuration for instantiating a provider-backed ModelClient."""

    provider: str
    model: str
    api_key: str = ""
    base_url: str | None = None
    protocol: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: str | None = None
    timeout: float = 120.0
    enable_cache: bool = True
    extra_headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """Completed assistant turn returned by ModelClient.complete()."""

    message: Message
    usage: Usage
    retries: int = 0


class ModelClient(Protocol):
    """Protocol implemented by OpenAI and Anthropic adapters and test doubles."""

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDef] = (),
        *,
        on_text: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
        session_id: str | None = None,
    ) -> ModelResponse:
        """Send one completion request and return a complete ModelResponse."""
        ...
