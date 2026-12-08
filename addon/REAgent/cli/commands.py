"""CLI commands backed by the shared client session."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence

from REAgent.client.bridge import BridgeClient
from REAgent.client.profiles import ModelClient, load_model_client
from REAgent.client.session import CadSession
from REAgent.errors import CadError, ProtocolError, REAgentError
from REAgent.protocol import SessionBinding
from REAgent.tools import TOOLS_BY_NAME

CALL_ALLOWED_OPS = frozenset(TOOLS_BY_NAME) | {"session_save"}


class RunReceipt(NamedTuple):
    ok: bool
    result: dict[str, Any]
    error: dict[str, Any] | None = None


def _attach_session(
    bridge_factory: Callable[[str], BridgeClient],
    *,
    load_model: bool = False,
    require_source: bool = True,
    allow_source_offline: bool = False,
) -> CadSession:
    sess = CadSession(bridge_factory("target"), source=bridge_factory("source") if require_source else None)
    sess.attach(require_source=require_source, allow_source_offline=allow_source_offline)
    if load_model:
        model, config = load_model_client(sess.config_path)
        sess.update_model(model, config)
    return sess


def cmd_open(
    *,
    config_path: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Start a pure chat and remember its model configuration path."""
    return CadSession(bridge_factory("target")).start_chat(config_path=config_path)


def cmd_task(
    workflow: str,
    *,
    source_path: str | None = None,
    images: Sequence[str] | None = None,
    prompt: str = "",
    session_dir: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Activate a reconstruction workflow in the current chat."""
    sess = _attach_session(bridge_factory)
    task = sess.start_task(
        workflow, source_path=source_path, reference_images=images, user_prompt=prompt, session_dir=session_dir,
    )
    return {"task": task}


def cmd_run(
    *,
    prompt: str = "",
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> RunReceipt:
    """Run one chat or task turn with the session's model."""
    sess = _attach_session(bridge_factory, load_model=True)
    res = sess.run(prompt)
    payload = {
        "status": res.status,
        "final_text": res.final_text,
        "steps": res.steps,
        "usage": res.usage.to_dict(),
        "error": res.error,
        "session_dir": str(sess.session_dir) if sess.session_dir is not None else None,
    }
    if res.status != "completed":
        return RunReceipt(False, payload, {
            "code": res.status,
            "message": res.error or f"Agent run ended with status '{res.status}'",
        })
    return RunReceipt(True, payload)


def cmd_compact(
    *,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Compact the active conversation with the session's model."""
    sess = _attach_session(bridge_factory, load_model=True)
    changed = sess.compact()
    status = sess.status()
    return {
        "status": "compacted",
        "changed": changed,
        "usage": status["usage"],
        "session_dir": status["session_dir"],
    }


def cmd_verify(
    *,
    prompt: str | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any] | RunReceipt:
    """Save verification evidence, then review it if a model is configured."""
    sess = _attach_session(bridge_factory, allow_source_offline=True)

    def load_review_model() -> ModelClient | None:
        loaded = load_model_client(sess.config_path, allow_unconfigured=sess.config_path is None)
        return loaded[0] if loaded is not None else None

    report = sess.verify(review=True, user_note=prompt or "", model_factory=load_review_model)
    outcome = report["review"]
    if outcome is not None and outcome["status"] in ("error", "cancelled"):
        return RunReceipt(ok=False, result=report, error={
            "code": outcome.get("error_code") or "review_failed",
            "message": outcome.get("error") or "Verification review failed",
            "details": {"report_path": report["report_path"]},
        })
    return report


def cmd_save(
    *,
    path: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Save the active Target, using the shared task path when omitted."""
    return _attach_session(bridge_factory, require_source=False).save(path)


class _CloseTargetBridge(BridgeClient):
    """Keep CLI state when a Target close fails without confirming release."""

    def __init__(self, client: BridgeClient) -> None:
        super().__init__(client.role, port=client.port, timeout=client.timeout)
        self._client = client

    def close_session(self, binding: SessionBinding) -> dict[str, Any]:
        try:
            return self._client.close_session(binding)
        except REAgentError as exc:
            # CadSession treats these errors as release warnings for GUI shutdown.
            if exc.code in ("bridge_connect_error", "instance_changed", "session_mismatch"):
                raise CadError("target_close_failed", str(exc), details=exc.to_dict()) from exc
            raise


def cmd_close(*, bridge_factory: Callable[[str], BridgeClient] = BridgeClient) -> dict[str, Any]:
    """Close only the active logical session and its own CAD bindings."""
    sess = CadSession(_CloseTargetBridge(bridge_factory("target")), source=bridge_factory("source"))
    sess.attach(closing=True)
    closed = sess.close()
    source_error = closed.pop("source_error", None)
    result = {"closed": closed}
    if source_error is not None:
        result["errors"] = {"source": source_error}
    return result


def cmd_call(
    op: str,
    *,
    params: dict[str, Any] | None = None,
    workspace: str = "target",
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Execute one allowlisted CAD primitive or session_save."""
    if op not in CALL_ALLOWED_OPS:
        raise ProtocolError(
            "forbidden_call_op",
            f"CLI call allows only CAD primitives and session_save, got {op!r}",
            details={"allowed": sorted(CALL_ALLOWED_OPS)},
        )
    sess = _attach_session(bridge_factory, require_source=workspace == "source")
    return sess.call(op, params, workspace=workspace)
