"""Localhost JSON-Lines RPC server for FreeCAD Source and Target hosts."""

from __future__ import annotations

import json
import os
import socket
import threading
import uuid
from typing import Any, Callable

from REAgent.errors import CadError, ProtocolError, REAgentError
from REAgent.host.dispatch import active_document
from REAgent.host.primitives import (
    SessionState,
    cad_create,
    cad_delete,
    cad_history,
    cad_inspect,
    cad_modify,
    cad_sketch,
    check_doc_writable,
)
from REAgent.host.render import cad_render
from REAgent.host.verify import cad_verify
from REAgent.host.workspace import attach_reference_images, open_session, save_session
from REAgent.protocol import (
    HOST,
    LONG_BRIDGE_OPS,
    LONG_OP_TIMEOUT,
    MAX_REQUEST_BYTES,
    MUTATING_CAD_OPS,
    ROLE_PORTS,
    SOURCE_ALLOWED_OPS,
    TARGET_ALLOWED_OPS,
    BridgeRequest,
    BridgeResponse,
)
from REAgent.tools import normalize_tool_args

_CAD_HANDLERS = {
    "cad_inspect": cad_inspect,
    "cad_render": cad_render,
    "cad_verify": cad_verify,
    "cad_create": cad_create,
    "cad_modify": cad_modify,
    "cad_sketch": cad_sketch,
    "cad_delete": cad_delete,
    "cad_history": cad_history,
}


class BridgeServer:
    """Single local TCP JSON-Lines server dispatching host RPCs via a dispatcher."""

    def __init__(
        self,
        role: str,
        *,
        dispatcher: Any,
        app: Any,
        gui: Any,
        on_stop: Callable[[bool, tuple[Any, ...]], None] | None = None,
        port: int | None = None,
    ) -> None:
        default_port = ROLE_PORTS[role]
        self.role = role
        self.port = default_port if port is None else port
        self.dispatcher = dispatcher
        self._app = app
        self._gui = gui
        self._on_stop = on_stop
        self._state_lock = threading.Lock()
        self._session: SessionState | None = None
        self._opened_docs: list[Any] = []
        self._listener: socket.socket | None = None
        self._stopping = False

    def start(self) -> str:
        """Bind localhost socket and start background accept loop."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((HOST, self.port))
            listener.listen()
            listener.settimeout(0.15)
            self.port = listener.getsockname()[1]
        except OSError:
            listener.close()
            raise

        self.instance_id = uuid.uuid4().hex[:12]
        self._listener = listener
        threading.Thread(
            target=self._accept_loop, args=(listener,), name=f"REAgentBridge-{self.role}", daemon=True,
        ).start()
        return f"Bridge listening at {HOST}:{self.port}"

    def stop(self) -> None:
        """Stop accepting connections and release the active binding."""
        self._stopping = True
        with self._state_lock:
            self._session = None
        self._opened_docs.clear()
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()

    def _accept_loop(self, listener: socket.socket) -> None:
        while self._listener is listener:
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve_client, args=(conn,), daemon=True).start()

    def _serve_client(self, conn: socket.socket) -> None:
        deferred: list[tuple[bool, tuple[Any, ...]]] = []
        with conn, conn.makefile("rb") as reader:
            try:
                line = reader.readline(MAX_REQUEST_BYTES + 1)
            except OSError:
                return
            if len(line) > MAX_REQUEST_BYTES:
                resp = BridgeResponse(
                    ok=False,
                    payload={"code": "request_too_large", "message": "Request exceeded limit", "kind": "protocol"},
                )
            elif line.endswith(b"\n"):
                resp = self._handle_bytes(line, deferred)
            else:
                return
            payload = (json.dumps(resp.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                conn.sendall(payload)
            except OSError:
                pass
        if deferred and self._on_stop is not None:
            quit_app, opened_docs = deferred[0]
            self.dispatcher.call(lambda: self._on_stop(quit_app, opened_docs))

    def _handle_bytes(self, raw_bytes: bytes, deferred: list[tuple[bool, tuple[Any, ...]]]) -> BridgeResponse:
        req_id: str | None = None
        try:
            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return BridgeResponse(
                    ok=False, payload={"code": "invalid_json", "message": str(exc), "kind": "protocol"},
                )
            req = BridgeRequest.from_dict(data)
            req_id = req.request_id
            if req.op == "ping":
                return BridgeResponse(ok=True, payload=self._ping_payload(), request_id=req_id)
            timeout = LONG_OP_TIMEOUT if req.op in LONG_BRIDGE_OPS else 30.0
            result = self.dispatcher.call(lambda: self._dispatch(req, deferred), timeout=timeout)
            return BridgeResponse(ok=True, payload=result, request_id=req_id)
        except REAgentError as exc:
            return BridgeResponse(ok=False, payload=exc.to_dict(), request_id=req_id)
        except Exception as exc:
            return BridgeResponse(ok=False, payload={"code": "internal_error", "message": str(exc), "kind": "cad"}, request_id=req_id)

    def _ping_payload(self) -> dict[str, Any]:
        with self._state_lock:
            binding = self._session.binding.to_dict() if self._session is not None else None
        return {
            "role": self.role,
            "instance_id": self.instance_id,
            "process_id": os.getpid(),
            "cli_managed": os.environ.get("REAGENT_CLI_MANAGED") == "1",
            "addon_path": os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "user_cfg_source": os.environ.get("REAGENT_USER_CFG_SOURCE") or None,
            "host": HOST,
            "port": self.port,
            "binding": binding,
        }

    def _require_session(self, params: dict[str, Any]) -> SessionState:
        session = self._session
        if session is None:
            raise CadError("no_active_session", "No active session is bound on this host")
        if params.get("instance_id") != self.instance_id:
            raise CadError(
                "instance_changed",
                "Request instance_id does not match current host startup instance",
                details={"current_instance_id": self.instance_id},
            )
        binding = session.binding
        if params.get("session_id") != binding.session_id or params.get("document") != binding.document:
            raise CadError(
                "session_mismatch",
                "Request session_id or document does not match bound host session",
                details={"bound": binding.to_dict()},
            )
        return session

    def _dispatch(self, req: BridgeRequest, deferred: list[tuple[bool, tuple[Any, ...]]]) -> dict[str, Any]:
        op, params = req.op, req.params
        allowed = SOURCE_ALLOWED_OPS if self.role == "source" else TARGET_ALLOWED_OPS
        if op not in allowed:
            raise ProtocolError("role_forbidden", f"Operation '{op}' is forbidden on '{self.role}' role", details={"role": self.role, "op": op})
        if self._stopping:
            raise CadError("bridge_stopping", "Host bridge is stopped or stopping")
        if op == "host_stop":
            if params.get("instance_id") != self.instance_id:
                raise CadError("instance_changed", "host_stop instance_id does not match this host", details={"current_instance_id": self.instance_id})
            quit_app = params.get("quit", False)
            cleanup = params.get("cleanup_temp_docs", True)
            if not isinstance(quit_app, bool) or not isinstance(cleanup, bool):
                raise ProtocolError("invalid_request", "host_stop 'quit' and 'cleanup_temp_docs' must be booleans")
            if quit_app and os.environ.get("REAGENT_CLI_MANAGED") != "1":
                raise CadError("unmanaged_quit_refused", "Cannot quit a FreeCAD window that was not launched by REAgent CLI")
            self._stopping = True
            with self._state_lock:
                self._session = None
            opened_docs = tuple(self._opened_docs) if quit_app and cleanup else ()
            deferred.append((quit_app, opened_docs))
            return {"stopping": True, "role": self.role, "instance_id": self.instance_id}
        if op == "session_open":
            session, result = open_session(
                self.role, self.instance_id, self._app, params, active_session=self._session, gui=self._gui,
            )
            with self._state_lock:
                self._session = session
            self._opened_docs.append(session.document)
            return result

        session = self._require_session(params)
        binding = session.binding
        if op == "session_close":
            with self._state_lock:
                self._session = None
            return {"closed": True, "document": binding.document, "session_id": binding.session_id}
        if self._app.listDocuments().get(binding.document) is not session.document:
            raise CadError("document_closed", f"Bound document {binding.document!r} is no longer open")

        args = {key: value for key, value in params.items() if key not in ("instance_id", "session_id", "document")}
        with active_document(session.document, self._app):
            if op == "session_save":
                return save_session(session, args, gui=self._gui)
            if op == "session_attach_images":
                return attach_reference_images(session, args)
            if op == "session_render":
                frame_box = args.pop("frame_box", None)
                if args.get("mode", "four_view") not in ("single", "four_view"):
                    raise ProtocolError("invalid_request", "session_render supports only single or four_view mode")
                tool_args = normalize_tool_args("cad_render", args)
                tool_args.pop("workspace", None)
                return cad_render(session, **tool_args, frame_box=frame_box)

            if op == "cad_verify":
                workflow = args.pop("workflow", None)
                source_path = args.pop("source_path", None)
                normalize_tool_args("cad_verify", args)
                return cad_verify(session, workflow=workflow, source_path=source_path)

            tool_args = normalize_tool_args(op, args)
            tool_args.pop("workspace", None)
            if op in MUTATING_CAD_OPS:
                check_doc_writable(session, app=self._app, gui=self._gui)
            return _CAD_HANDLERS[op](session, **tool_args)
