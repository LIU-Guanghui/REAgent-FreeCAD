"""CAD-agnostic local Bridge protocol dataclasses and role permissions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from REAgent.errors import ProtocolError

HOST = "127.0.0.1"
ROLE_PORTS = {"source": 9876, "target": 9877}
DEFAULT_MODEL_EXT = ".FCStd"

MAX_REQUEST_BYTES = 16 * 1024 * 1024
LONG_OP_TIMEOUT = 120.0

LONG_BRIDGE_OPS = frozenset({"session_open", "session_render", "cad_render", "cad_verify", "session_save"})
READONLY_OPS = frozenset({"ping", "session_render", "cad_inspect", "cad_render"})
MUTATING_CAD_OPS = frozenset({"cad_create", "cad_modify", "cad_sketch", "cad_delete", "cad_history"})
SOURCE_ALLOWED_OPS = frozenset({"ping", "session_open", "session_render", "session_close", "host_stop", "cad_inspect", "cad_render"})
TARGET_ALLOWED_OPS = frozenset({
    "ping",
    "session_open",
    "session_attach_images",
    "session_render",
    "session_save",
    "session_close",
    "host_stop",
    "cad_inspect",
    "cad_render",
    "cad_verify",
    "cad_create",
    "cad_modify",
    "cad_sketch",
    "cad_delete",
    "cad_history",
})


@dataclass(slots=True)
class SessionBinding:
    """Host-issued binding tying an instance, session, and active document."""

    instance_id: str
    session_id: str
    role: str
    document: str
    session_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""

        return {
            "instance_id": self.instance_id,
            "session_id": self.session_id,
            "role": self.role,
            "document": self.document,
            "session_dir": self.session_dir,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> SessionBinding:
        """Construct and validate a SessionBinding from a JSON object."""

        if not isinstance(raw, dict):
            raise ProtocolError("invalid_binding", "Session binding must be a JSON object")

        for key in ("instance_id", "session_id", "role", "document"):
            if not isinstance(raw.get(key), str) or not raw[key]:
                raise ProtocolError("invalid_binding", f"Session binding missing non-empty string field '{key}'")

        session_dir = raw.get("session_dir")
        if session_dir is not None and not isinstance(session_dir, str):
            raise ProtocolError("invalid_binding", "session_dir must be a string or null")

        return cls(
            instance_id=raw["instance_id"],
            session_id=raw["session_id"],
            role=raw["role"],
            document=raw["document"],
            session_dir=session_dir,
        )


@dataclass(slots=True)
class BridgeRequest:
    """Inbound RPC request envelope over localhost JSON-Lines."""

    op: str
    params: dict[str, Any]
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""

        return {"op": self.op, "params": self.params, "id": self.request_id}

    @classmethod
    def from_dict(cls, raw: Any) -> BridgeRequest:
        """Validate and decode a BridgeRequest mapping."""

        if not isinstance(raw, dict):
            raise ProtocolError("invalid_request", "Bridge request must be a JSON object")

        op = raw.get("op")
        if not isinstance(op, str):
            raise ProtocolError("invalid_request", "Request field 'op' must be a string")

        params = raw.get("params", {})
        if not isinstance(params, dict):
            raise ProtocolError("invalid_request", "Request field 'params' must be a JSON object")

        req_id = raw.get("id")
        if req_id is not None and not isinstance(req_id, str):
            raise ProtocolError("invalid_request", "Request field 'id' must be a string or null")

        return cls(op=op, params=params, request_id=req_id)


@dataclass(slots=True)
class BridgeResponse:
    """Outbound RPC response envelope over localhost JSON-Lines."""

    ok: bool
    payload: dict[str, Any]
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""

        raw: dict[str, Any] = {"ok": self.ok}
        if self.request_id is not None:
            raw["id"] = self.request_id
        raw["result" if self.ok else "error"] = self.payload
        return raw

    @classmethod
    def from_dict(cls, raw: Any) -> BridgeResponse:
        """Validate and decode a BridgeResponse mapping."""

        if not isinstance(raw, dict) or not isinstance(raw.get("ok"), bool):
            raise ProtocolError("invalid_response", "Bridge response must contain a boolean 'ok' field")

        ok = raw["ok"]
        key = "result" if ok else "error"
        payload = raw.get(key)
        if not isinstance(payload, dict):
            raise ProtocolError("invalid_response", f"Response field '{key}' must be a JSON object")

        return cls(ok=ok, payload=payload, request_id=raw.get("id"))
