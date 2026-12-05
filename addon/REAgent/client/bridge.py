"""Sole localhost JSON-Lines TCP client for communicating with REAgent host bridges."""

from __future__ import annotations

import json
import os
import socket
import uuid
from typing import Any, Sequence

from REAgent.errors import CadError, ProtocolError
from REAgent.protocol import (
    HOST,
    LONG_BRIDGE_OPS,
    LONG_OP_TIMEOUT,
    MAX_REQUEST_BYTES,
    READONLY_OPS,
    ROLE_PORTS,
    BridgeRequest,
    BridgeResponse,
    SessionBinding,
)


class BridgeClient:
    """Thread-safe localhost JSON-Lines RPC client pinning 127.0.0.1."""

    def __init__(
        self,
        role: str = "target",
        *,
        port: int | None = None,
        timeout: float = 30.0,
    ) -> None:
        default_port = ROLE_PORTS.get(role)
        if default_port is None:
            raise ProtocolError("invalid_role", f"BridgeClient role must be 'source' or 'target', got {role!r}")
        self.role = role
        self.port = default_port if port is None else port
        self.timeout = timeout

    def request(self, op: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one RPC request; retry transient socket errors on read-only ops only."""

        req = BridgeRequest(op=op, params=params or {}, request_id=uuid.uuid4().hex[:10])
        payload = (json.dumps(req.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(payload) > MAX_REQUEST_BYTES:
            raise ProtocolError("request_too_large", "Serialized bridge request exceeds limit")

        op_timeout = max(self.timeout, LONG_OP_TIMEOUT + 5.0) if op in LONG_BRIDGE_OPS else self.timeout
        attempts = 3 if op in READONLY_OPS else 1
        for attempt in range(attempts):
            try:
                raw = self._exchange(payload, timeout=op_timeout)
            except CadError:
                if attempt + 1 == attempts:
                    raise
            else:
                break

        try:
            resp = BridgeResponse.from_dict(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError("invalid_response", f"Malformed bridge JSON response: {exc}") from exc
        if resp.request_id != req.request_id:
            raise ProtocolError(
                "mismatched_response_id",
                f"Expected bridge response id {req.request_id!r}, got {resp.request_id!r}",
            )
        if resp.ok:
            return resp.payload

        err = resp.payload
        code, message = err.get("code"), err.get("message")
        if not isinstance(code, str) or not isinstance(message, str):
            raise ProtocolError("invalid_response", "Bridge error requires string 'code' and 'message' fields")
        details = err.get("details")
        err_cls = ProtocolError if err.get("kind") == "protocol" else CadError
        raise err_cls(code, message, details=details if isinstance(details, dict) else None)

    def _exchange(self, payload: bytes, *, timeout: float) -> bytes:
        try:
            sock = socket.create_connection((HOST, self.port), timeout=timeout)
        except OSError as exc:
            raise CadError("bridge_connect_error", f"{self.role} bridge connect failed on {HOST}:{self.port}: {exc}") from exc
        try:
            with sock, sock.makefile("rb") as reader:
                sock.sendall(payload)
                line = reader.readline(MAX_REQUEST_BYTES + 1)
                if len(line) > MAX_REQUEST_BYTES:
                    raise ProtocolError("response_too_large", "Bridge response exceeded limit")
                if not line.endswith(b"\n"):
                    raise ConnectionResetError("Bridge closed connection before sending a complete response")
                return line
        except OSError as exc:
            raise CadError("bridge_io_error", f"{self.role} bridge exchange failed: {exc}") from exc

    def ping(self) -> dict[str, Any]:
        """Query host role, instance_id, and current active binding."""
        return self.request("ping")

    def open_session(
        self,
        *,
        session_id: str | None = None,
        document_name: str | None = None,
        session_dir: str | None = None,
        source_path: str | None = None,
        reference_images: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Open a CAD document session and return binding, rev, source_info, warnings, and reference_images."""

        res = self.request("session_open", {
            "session_id": session_id,
            "document_name": document_name,
            "session_dir": os.path.abspath(session_dir) if session_dir is not None else None,
            "source_path": os.path.abspath(source_path) if source_path is not None else None,
            "reference_images": [os.path.abspath(p) for p in reference_images] if reference_images is not None else None,
        })
        res["binding"] = SessionBinding.from_dict(res.get("binding"))
        return res

    def attach_reference_images(
        self,
        binding: SessionBinding,
        reference_images: Sequence[str],
        *,
        session_dir: str | None = None,
    ) -> dict[str, Any]:
        """Normalize and stage reference images into an already-open Target session."""
        return self.call("session_attach_images", {
            "reference_images": [os.path.abspath(p) for p in reference_images],
            "session_dir": os.path.abspath(session_dir) if session_dir is not None else None,
        }, binding=binding)

    def close_session(self, binding: SessionBinding) -> dict[str, Any]:
        """Release host binding without closing the user's open document."""
        return self.call("session_close", binding=binding)

    def host_stop(self, instance_id: str, *, quit_app: bool = False, cleanup_temp_docs: bool = True) -> dict[str, Any]:
        """Request clean shutdown of the host bridge (and optional managed GUI)."""
        return self.request(
            "host_stop",
            {"instance_id": instance_id, "quit": quit_app, "cleanup_temp_docs": cleanup_temp_docs},
        )

    def call(
        self,
        op: str,
        params: dict[str, Any] | None = None,
        *,
        binding: SessionBinding,
    ) -> dict[str, Any]:
        """Invoke a bound host operation without modifying the caller's arguments."""
        return self.request(op, {
            **(params or {}),
            "instance_id": binding.instance_id,
            "session_id": binding.session_id,
            "document": binding.document,
        })
