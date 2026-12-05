"""Unified exception hierarchy for REAgent."""

from __future__ import annotations

from typing import Any


class REAgentError(Exception):
    """Base structured error with code and optional contextual details."""

    error_kind: str

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of this error."""
        return {"code": self.code, "message": str(self), "kind": self.error_kind, "details": self.details}


class ProtocolError(REAgentError):
    """Invalid RPC message, role permission violation, or bad tool arguments."""

    error_kind = "protocol"


class CadError(REAgentError):
    """CAD host modeling, metadata validation, transaction, or binding failure."""

    error_kind = "cad"


class ModelError(REAgentError):
    """LLM transport, HTTP status, or response decoding error."""

    error_kind = "model"


class ConfigError(REAgentError):
    """Configuration, credential, or model preset failure."""

    error_kind = "config"
