"""Stdlib HTTP POST transport, SSE framing, and model error classification."""

from __future__ import annotations

from dataclasses import replace
import http.client
import json
import threading
import time
from typing import Any, Callable, Iterator, NoReturn
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid

from REAgent import __version__
from REAgent.errors import ModelError
from REAgent.model.contracts import ModelResponse

_DEFAULT_USER_AGENT = f"REAgent/{__version__}" if __version__ else "REAgent"
_OVERFLOW_PHRASES = (
    "context_length_exceeded",
    "context length",
    "prompt is too long",
    "prompt too long",
    "maximum context",
    "input is too long",
    "request_too_large",
    "exceeds the context window",
)
_UNREDIRECTED_HEADERS = frozenset({"authorization", "x-api-key"})
_TRANSPORT_RETRY_DELAYS = (1.0, 3.0, 8.0)
_RETRYABLE_MODEL_ERRORS = frozenset({"incomplete_stream", "stream_error", "rate_limit", "server_error", "transport_error"})
_SSE_IDLE_TIMEOUT = 45.0


def extract_error_message(body_text: str) -> str:
    """Extract error.message from a model API error body."""

    stripped = body_text.strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return stripped

    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
    return stripped


def classify_http_error(status: int, body_text: str) -> ModelError:
    """Map an HTTP status and error body to a typed ModelError."""

    message = extract_error_message(body_text) or f"HTTP {status}"
    details = {"status": status}
    if status in (401, 403):
        return ModelError("auth_error", message, details=details)
    if status == 429:
        return ModelError("rate_limit", message, details=details)

    text = f"{body_text}\n{message}".lower()
    if status == 413 or any(phrase in text for phrase in _OVERFLOW_PHRASES):
        return ModelError("context_overflow", message, details=details)
    if 500 <= status < 600:
        return ModelError("server_error", message, details=details)
    return ModelError("bad_request", message, details=details)


def raise_response_error(raw_error: Any, body_text: str) -> NoReturn:
    """Convert an error carried in a JSON response or SSE frame."""

    classified = classify_http_error(400, body_text)
    if classified.code == "context_overflow":
        raise classified
    details = raw_error if isinstance(raw_error, dict) else {"raw": raw_error}
    raise ModelError("stream_error", str(classified), details=details)


def _set_response_timeout(resp: Any, seconds: float) -> None:
    """Apply a read timeout to the underlying socket of an open HTTP response."""

    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(seconds)


def iter_sse_events(resp: Any, *, cancel: threading.Event | None = None) -> Iterator[str]:
    """Yield joined data lines only after the blank line ending their SSE frame."""

    data_lines: list[str] = []
    while True:
        if cancel is not None and cancel.is_set():
            raise ModelError("cancelled", "Model request cancelled during stream")

        raw_line = resp.readline()
        if cancel is not None and cancel.is_set():
            raise ModelError("cancelled", "Model request cancelled during stream")
        if not raw_line:
            break

        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_lines:
                yield "\n".join(data_lines)
                data_lines.clear()
        else:
            field, _, value = line.partition(":")
            if field == "data":
                data_lines.append(value.removeprefix(" "))


def execute_http_request(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    timeout: float,
    cancel: threading.Event | None,
    opener: Any,
    handle_sse: Callable[[Any], ModelResponse],
    handle_json: Callable[[bytes], ModelResponse],
    session_id: str | None = None,
) -> ModelResponse:
    """Execute one model POST with the standard urllib opener by default."""

    if cancel is not None and cancel.is_set():
        raise ModelError("cancelled", "Model request cancelled")

    active_opener = opener if opener is not None else urllib.request.build_opener()
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    resolved_headers = dict(headers)
    present = {key.lower() for key in resolved_headers}
    if "user-agent" not in present:
        resolved_headers["User-Agent"] = _DEFAULT_USER_AGENT
    parsed = urlsplit(url)
    if (
        parsed.hostname == "opencode.ai"
        and parsed.path.startswith("/inference/go/")
        and "x-opencode-session" not in present
    ):
        resolved_headers["x-opencode-session"] = f"ses_{session_id or uuid.uuid4().hex[:12]}"
    request = urllib.request.Request(url, data=body, method="POST")
    for key, value in resolved_headers.items():
        if key.lower() in _UNREDIRECTED_HEADERS:
            request.add_unredirected_header(key, value)
        else:
            request.add_header(key, value)

    for attempt in range(len(_TRANSPORT_RETRY_DELAYS) + 1):
        try:
            try:
                with active_opener.open(request, timeout=timeout) as resp:
                    if cancel is not None and cancel.is_set():
                        raise ModelError("cancelled", "Model request cancelled")
                    if "text/event-stream" in resp.headers.get("Content-Type", "").lower():
                        _set_response_timeout(resp, min(timeout, _SSE_IDLE_TIMEOUT))
                        result = handle_sse(resp)
                    else:
                        raw_body = resp.read()
                        if cancel is not None and cancel.is_set():
                            raise ModelError("cancelled", "Model request cancelled after response read")
                        result = handle_json(raw_body)
                    if cancel is not None and cancel.is_set():
                        raise ModelError("cancelled", "Model request cancelled before publishing response")
                    return replace(result, retries=attempt) if attempt > 0 else result
            except urllib.error.HTTPError as exc:
                try:
                    if cancel is not None and cancel.is_set():
                        raise ModelError("cancelled", "Model request cancelled") from None
                    err_raw = exc.read()
                except (OSError, http.client.HTTPException):
                    err_raw = b""
                finally:
                    try:
                        exc.close()
                    except OSError:
                        pass
                raise classify_http_error(exc.code, err_raw.decode("utf-8", errors="replace")) from None
            except (OSError, http.client.HTTPException) as exc:
                if cancel is not None and cancel.is_set():
                    raise ModelError("cancelled", "Model request cancelled") from None
                raise ModelError(
                    "transport_error",
                    f"HTTP transport error calling model endpoint: {exc}",
                ) from None
        except ModelError as exc:
            retryable = (
                exc.code in _RETRYABLE_MODEL_ERRORS
                and (cancel is None or not cancel.is_set())
                and attempt < len(_TRANSPORT_RETRY_DELAYS)
            )
            if retryable and cancel is not None and cancel.wait(_TRANSPORT_RETRY_DELAYS[attempt]):
                raise ModelError(
                    "cancelled",
                    "Model request cancelled",
                    details={"retries": attempt} if attempt > 0 else None,
                ) from None
            if retryable:
                if cancel is None:
                    time.sleep(_TRANSPORT_RETRY_DELAYS[attempt])
                continue
            details = exc.details or {}
            if attempt > 0 and "retries" not in details:
                exc.details = {**details, "retries": attempt}
            raise
