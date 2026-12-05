"""CLI commands backed by the shared client session."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence

from REAgent.client.bridge import BridgeClient
from REAgent.client.executor import _render_attachment
from REAgent.client.profiles import load_model_client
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
    model_options: dict[str, Any] | None = None,
    require_source: bool = True,
    allow_source_offline: bool = False,
) -> CadSession:
    model, config = (None, None) if model_options is None else load_model_client(**model_options)
    sess = CadSession(
        bridge_factory("target"), source=bridge_factory("source") if require_source else None,
        model=model, agent_config=config,
    )
    sess.attach(require_source=require_source, allow_source_offline=allow_source_offline)
    return sess


def _run_turn(sess: CadSession, prompt: str = "") -> RunReceipt:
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


def cmd_status(*, bridge_factory: Callable[[str], BridgeClient] = BridgeClient) -> dict[str, Any]:
    """Read the active session and report the state of both hosts."""
    target, source = bridge_factory("target"), bridge_factory("source")
    hosts: dict[str, Any] = {}

    def observe(client: BridgeClient) -> dict[str, Any]:
        try:
            ping = client.ping()
        except (CadError, ProtocolError) as exc:
            hosts[client.role] = {"online": False, "port": client.port, "error": exc.to_dict()}
            raise
        hosts[client.role] = {"online": True, **ping}
        return ping

    try:
        session = CadSession(target, source=source).attach(allow_source_offline=True, ping=observe)
    except CadError as exc:
        if exc.code != "no_active_session":
            raise
        session = None
    for client in (target, source):
        if client.role not in hosts:
            try:
                observe(client)
            except (CadError, ProtocolError):
                pass
    return {"hosts": hosts, "session": session}


def cmd_open(
    *,
    session_dir: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Start a pure chat and optionally remember its future task directory."""
    return CadSession(bridge_factory("target")).start_chat(session_dir=session_dir)


def cmd_task(
    workflow: str,
    *,
    source_path: str | None = None,
    images: Sequence[str] | None = None,
    prompt: str = "",
    run_after: bool = False,
    session_dir: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
    **model_options: Any,
) -> RunReceipt:
    """Activate a reconstruction workflow and optionally run its first turn."""
    sess = _attach_session(bridge_factory, model_options=model_options if run_after else None)
    task = sess.start_task(
        workflow, source_path=source_path, reference_images=images, user_prompt=prompt, session_dir=session_dir,
    )
    if not run_after:
        return RunReceipt(True, {"task": task})
    run = _run_turn(sess)
    return RunReceipt(run.ok, {"task": task, "run": run.result}, run.error)


def cmd_run(
    *,
    prompt: str = "",
    compact: bool = False,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
    **model_options: Any,
) -> RunReceipt:
    """Run a chat or task turn, or compact the active history."""
    sess = _attach_session(bridge_factory, model_options=model_options)
    if compact:
        changed = sess.compact()
        status = sess.status()
        return RunReceipt(True, {
            "status": "compacted",
            "changed": changed,
            "usage": status["usage"],
            "session_dir": status["session_dir"],
        })
    return _run_turn(sess, prompt)


def cmd_compare(
    *,
    mode: str | None = None,
    view: str = "isometric",
    out_dir: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
) -> dict[str, Any]:
    """Export comparison PNGs under the task directory or an explicit output path."""
    sess = _attach_session(bridge_factory, require_source=mode in (None, "paired"), allow_source_offline=mode is None)
    if out_dir is not None:
        directory = Path(out_dir).resolve()
    elif sess.workflow is not None and sess.session_dir is not None:
        directory = sess.session_dir / "compare"
    else:
        raise ProtocolError("invalid_output_dir", "Provide --out-dir when there is no active task directory")

    chosen_mode = mode or ("paired" if sess.source_binding is not None else "four_view")
    rendered = sess.render(mode=chosen_mode, view=view)
    result: dict[str, Any] = {"mode": chosen_mode, "view": view}
    if chosen_mode == "paired":
        content = rendered["content"]
        images = [
            (image, image.label.replace(":", "_"), content[image.label.split(":", 1)[0]])
            for image in rendered["attachments"]
        ]
        result.update(source=content["source"], target=content["target"])
    else:
        image = _render_attachment(rendered, f"target:{chosen_mode}")
        name = f"target_{view}" if chosen_mode == "single" else "target_four_view"
        images = [(image, name, rendered)]
        result["rev"] = rendered.get("rev")
        if mode is None and (warnings := [warning for warning in sess.warnings if warning["code"] == "source_offline"]):
            result["warnings"] = warnings

    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for image, name, info in images:
        path = directory / f"{name}.png"
        path.write_bytes(image.data)
        files.append({
            "label": image.label, "path": str(path), "size_bytes": len(image.data),
            "width": info["width"], "height": info["height"],
        })
    return {**result, "files": files}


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
    try:
        sess.attach(closing=True)
    except CadError as exc:
        if exc.code != "no_active_session":
            raise
        return {"closed": {}, "already_closed": True}

    closed = sess.close()
    source_error = closed.pop("source_error", None)
    result = {"closed": closed, "already_closed": False}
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
