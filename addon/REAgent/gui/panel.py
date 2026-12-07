"""Target dock panel backed by the shared CAD session controller."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any, Callable

from REAgent.client.bridge import BridgeClient
from REAgent.client.profiles import ModelProfile, build_profile_client, default_models_path, resolve_provider
from REAgent.client.prompts import WORKFLOWS
from REAgent.client.session import AgentEvent, AgentResult, CadSession
from REAgent.errors import REAgentError
from REAgent.gui import QtCore, QtWidgets
from REAgent.gui.dialogs import ImageViewerDialog, JournalDialog, StatusDialog, TaskDialog
from REAgent.gui.settings import KeyMap, SettingsDialog, read_settings_profiles
from REAgent.gui.transcript import TranscriptWidget
from REAgent.gui.worker import SessionWorker
from REAgent.protocol import DEFAULT_MODEL_EXT

SLASH_COMMANDS: tuple[str, ...] = ("stp2cad", "stl2cad", "drawing2cad", "image2cad", "text2cad", "verify", "compact", "status")


def _format_tokens(count: int) -> str:
    if count >= 1048576 and count % 1048576 == 0:
        return f"{count // 1048576}M"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if count >= 1000:
        return f"{count / 1000:.1f}".rstrip("0").rstrip(".") + "K"
    return str(count)


@dataclass(slots=True)
class _SessionResult:
    value: Any
    status: dict[str, Any]
    images: list[dict[str, str]] | None


class MessageInput(QtWidgets.QPlainTextEdit):
    """Use Enter to send, or Shift/Alt+Enter to insert a newline."""

    submitted = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        self._composing = False
        self._placeholder = ""

    @property
    def composing(self) -> bool:
        return self._composing

    def setPlaceholderText(self, text: str) -> None:
        self._placeholder = text
        if not self._composing:
            super().setPlaceholderText(text)

    def inputMethodEvent(self, event: Any) -> None:
        self._composing = bool(event.preeditString())
        super().setPlaceholderText("" if self._composing else self._placeholder)
        super().inputMethodEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter) and not self._composing:
            if event.modifiers() & (QtCore.Qt.AltModifier | QtCore.Qt.ShiftModifier):
                self.insertPlainText("\n")
            elif not event.isAutoRepeat():
                self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class TargetPanel(QtWidgets.QDockWidget):
    """Control chat, CAD tasks, and model settings in the Target window."""

    def __init__(
        self,
        parent: Any,
        *,
        config_path: Path | None = None,
        bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
    ) -> None:
        super().__init__("REAgent", parent)
        self.setObjectName("REAgentMasterDock")
        self._config_path = config_path if config_path is not None else default_models_path()
        self._session = CadSession(bridge_factory("target"), source=bridge_factory("source"), persist_state=False)
        self._worker = SessionWorker(self)
        self._worker.event_received.connect(self._on_worker_event)
        self._worker.finished.connect(self._on_worker_finished)

        self._active_profile: ModelProfile | None = None
        self._active_keys: KeyMap = {}
        self._closing = False
        self._shutdown_close_target = True
        self._shutdown_callbacks: list[Callable[[], None]] = []
        self._last_outcome = ""
        self._active_tool = ""
        self._image_dlg: ImageViewerDialog | None = None
        self._view_status = self._session.status()
        self._cached_images: list[dict[str, str]] = []

        body = QtWidgets.QWidget()
        self.setWidget(body)
        layout = QtWidgets.QVBoxLayout(body)

        top = QtWidgets.QHBoxLayout()
        self.status_label = QtWidgets.QLabel("Ready")
        top.addWidget(self.status_label)
        self.profile_label = QtWidgets.QLabel("Model: (not set)")
        self.profile_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        top.addWidget(self.profile_label, 1)
        self.settings_btn = QtWidgets.QPushButton("Settings")
        self.settings_btn.clicked.connect(self.open_settings)
        top.addWidget(self.settings_btn)
        layout.addLayout(top)

        self.transcript = TranscriptWidget()
        layout.addWidget(self.transcript, 1)

        self._suggestions = QtWidgets.QListWidget()
        self._suggestions.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._suggestions.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._suggestions.setFocusPolicy(QtCore.Qt.NoFocus)
        self._suggestions.itemClicked.connect(self._activate_suggestion)
        self._suggestions.hide()
        layout.addWidget(self._suggestions)

        ctx_row = QtWidgets.QHBoxLayout()
        ctx_title = QtWidgets.QLabel("Context used")
        ctx_title.setStyleSheet("color: #57606a;")
        self.context_percent = QtWidgets.QLabel()
        self.context_count = QtWidgets.QLabel()
        self.context_count.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        ctx_row.addWidget(ctx_title)
        ctx_row.addWidget(self.context_percent)
        ctx_row.addStretch(1)
        ctx_row.addWidget(self.context_count)
        layout.addLayout(ctx_row)

        in_row = QtWidgets.QHBoxLayout()
        self.input = MessageInput()
        self.input.setMaximumHeight(88)
        self.input.textChanged.connect(self._on_input_changed)
        self.input.submitted.connect(self._submit_input)
        self.input.installEventFilter(self)
        in_row.addWidget(self.input, 1)

        btns = QtWidgets.QVBoxLayout()
        self.send_btn = QtWidgets.QPushButton("Send")
        self.send_btn.clicked.connect(self._submit_input)
        btns.addWidget(self.send_btn)
        self.pause_btn = QtWidgets.QPushButton("Pause")
        self.pause_btn.clicked.connect(self.pause_run)
        btns.addWidget(self.pause_btn)
        in_row.addLayout(btns)
        layout.addLayout(in_row)

        actions = QtWidgets.QHBoxLayout()
        self.new_btn = QtWidgets.QPushButton("New chat")
        self.new_btn.clicked.connect(self.new_session)
        actions.addWidget(self.new_btn)

        self.end_btn = QtWidgets.QPushButton("End chat")
        self.end_btn.clicked.connect(self.end_session)
        actions.addWidget(self.end_btn)

        self.save_btn = QtWidgets.QPushButton("Save")
        self.save_btn.clicked.connect(self.save_session)
        actions.addWidget(self.save_btn)

        self.image_btn = QtWidgets.QPushButton("Image")
        self.image_btn.clicked.connect(self.open_images)
        actions.addWidget(self.image_btn)

        self.journal_btn = QtWidgets.QPushButton("Journal")
        self.journal_btn.clicked.connect(self.open_journal)
        actions.addWidget(self.journal_btn)
        layout.addLayout(actions)

        if parent is not None:
            parent.addDockWidget(QtCore.Qt.RightDockWidgetArea, self)

        self._load_saved_profile()
        self._update_context_bar()
        self._sync_controls()

    @property
    def busy(self) -> bool:
        return self._worker.busy

    def _submit(self, action: str, fn: Callable[[Callable[[AgentEvent], None], Event], Any]) -> bool:
        if self._closing and action != "close":
            return False

        def job(emit: Callable[[AgentEvent], None], cancel: Event) -> _SessionResult:
            value = fn(emit, cancel)
            status = value if action == "new" else self._session.status()
            images = None
            if action in ("run", "task", "verify"):
                images = self._session.list_images()
            elif action in ("new", "close"):
                images = []
            return _SessionResult(value, status, images)

        if not self._worker.submit(action, job):
            return False
        self._last_outcome = ""
        self._active_tool = ""
        self._sync_controls()
        return True

    def _show_profile(self, profile: ModelProfile) -> None:
        self._active_profile = profile
        self.profile_label.setText(f"{profile.name} ({profile.model})")

    def _load_saved_profile(self) -> None:
        try:
            profiles, selected = read_settings_profiles(self._config_path)
            if selected:
                profile = profiles[selected]
                self._show_profile(profile)
                self._session.update_model(*build_profile_client(profile))
        except (OSError, UnicodeError, REAgentError):
            return

    def _is_slash_available(self, cmd: str) -> bool:
        if self.busy or self._closing:
            return False
        st = self._view_status
        if cmd == "verify":
            return st["chat_active"] and st["workflow"] is not None
        if cmd == "compact":
            return st["chat_active"]
        if cmd in WORKFLOWS:
            return st["chat_active"] and st["workflow"] is None
        return cmd == "status"

    def _sync_controls(self) -> None:
        st = self._view_status
        busy = self.busy
        locked = busy or self._closing
        cancellable = self._worker.active_action in ("run", "task", "compact", "verify")
        pausing = cancellable and self._worker.cancel_requested
        chat_active = st["chat_active"]

        self._update_send_state()
        self.pause_btn.setEnabled(cancellable and not pausing and not self._closing)
        self.settings_btn.setEnabled(not locked)
        self.new_btn.setEnabled(not locked and not chat_active)
        self.end_btn.setEnabled(not locked and chat_active)
        self.save_btn.setEnabled(not locked and st["target"] is not None)
        self.image_btn.setEnabled(bool(self._cached_images) and not self._closing)
        self.journal_btn.setEnabled(st["workflow"] is not None and not self._closing)
        self.input.setPlaceholderText(
            "Type a message or /command (e.g. /stp2cad)"
            if chat_active
            else "Click 'New chat' to start a conversation (or type /status)"
        )

        if self._closing:
            status = "Closing"
        elif pausing:
            status = "Pausing"
        elif busy:
            status = f"Working · {self._active_tool}" if self._active_tool else "Working"
        else:
            status = self._last_outcome or "Ready"
        self.status_label.setText(status)
        workflow = st["workflow"] or ("chat" if chat_active else "no active session")
        self.status_label.setToolTip(f"Session: {workflow}\nFolder: {st['session_dir'] or 'none'}")

        if not self._suggestions.isHidden():
            self._update_suggestions()

    def _update_context_bar(self) -> None:
        window = self._session.agent_config.context_window
        last_usage = self._view_status["last_usage"]
        used = last_usage["total_input_tokens"] if last_usage is not None else 0
        self.context_percent.setText(f"{round(min(100, used * 100 / window))}%" if used else "—")
        self.context_count.setText(f"{_format_tokens(used) if used else '—'} / {_format_tokens(window)}")

    def _set_images(self, images: list[dict[str, str]]) -> None:
        self._cached_images = images
        if self._image_dlg is not None and self._image_dlg.isVisible():
            self._image_dlg.update_entries(images)

    def eventFilter(self, watched: Any, event: Any) -> bool:
        if watched is self.input:
            if event.type() == QtCore.QEvent.FocusOut:
                self._suggestions.hide()
            elif event.type() == QtCore.QEvent.KeyPress and self._suggestions.isVisible() and not self.input.composing:
                key = event.key()
                if key in (QtCore.Qt.Key_Up, QtCore.Qt.Key_Down):
                    self._move_suggestion(-1 if key == QtCore.Qt.Key_Up else 1)
                elif key in (QtCore.Qt.Key_Tab, QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                    item = self._suggestions.currentItem()
                    if item is not None and item.flags() & QtCore.Qt.ItemIsEnabled:
                        self._activate_suggestion(item)
                elif key == QtCore.Qt.Key_Escape:
                    self._suggestions.hide()
                else:
                    return super().eventFilter(watched, event)
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def _move_suggestion(self, step: int) -> None:
        rows = [
            idx
            for idx in range(self._suggestions.count())
            if self._suggestions.item(idx).flags() & QtCore.Qt.ItemIsEnabled
        ]
        if rows:
            current = self._suggestions.currentRow()
            target = rows[(rows.index(current) + step) % len(rows)] if current in rows else rows[0 if step > 0 else -1]
            self._suggestions.setCurrentRow(target)

    def _update_send_state(self) -> None:
        raw = self.input.toPlainText().strip()
        self.send_btn.setEnabled(
            not self.busy and not self._closing and bool(raw)
            and (self._view_status["chat_active"] or raw.split(maxsplit=1)[0].lower() == "/status")
        )

    def _on_input_changed(self) -> None:
        self._update_send_state()
        self._update_suggestions()

    def _update_suggestions(self) -> None:
        text = self.input.toPlainText()
        matches = [cmd for cmd in SLASH_COMMANDS if cmd.startswith(text[1:].lower())] if text.startswith("/") else []
        if not matches:
            self._suggestions.hide()
            return

        self._suggestions.clear()
        first_enabled = -1
        for idx, cmd in enumerate(matches):
            item = QtWidgets.QListWidgetItem(f"/{cmd}")
            item.setData(QtCore.Qt.UserRole, cmd)
            if not self._is_slash_available(cmd):
                item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEnabled)
            elif first_enabled < 0:
                first_enabled = idx
            self._suggestions.addItem(item)
        height = self._suggestions.sizeHintForRow(0) * len(matches) + 2 * self._suggestions.frameWidth()
        self._suggestions.setFixedHeight(height)
        self._suggestions.setCurrentRow(first_enabled)
        self._suggestions.show()

    def _activate_suggestion(self, item: QtWidgets.QListWidgetItem) -> None:
        command = item.data(QtCore.Qt.UserRole)
        if self._is_slash_available(command):
            self.input.clear()
            self._dispatch_slash(command, "")

    def _submit_input(self) -> None:
        if self.busy or self._closing:
            return
        raw = self.input.toPlainText().strip()
        if not raw:
            return
        if raw.startswith("/"):
            head, *args = raw.split(maxsplit=1)
            self.input.clear()
            self._dispatch_slash(head[1:].lower(), args[0] if args else "")
        elif not self._view_status["chat_active"]:
            self.transcript.append_message("system", "Click 'New chat' to start a conversation first.")
        elif self.send_text(raw):
            self.input.clear()

    def _dispatch_slash(self, cmd: str, rest: str) -> None:
        if cmd in WORKFLOWS:
            if self._is_slash_available(cmd):
                self.open_task_dialog(cmd, initial_prompt=rest)
            elif not self._view_status["chat_active"]:
                self.transcript.append_message("error", f"Click 'New chat' before running /{cmd}.")
            else:
                workflow = self._view_status["workflow"]
                self.transcript.append_message("error", f"Command '/{cmd}' unavailable while '{workflow}' is active.")
        elif cmd == "verify":
            if self._is_slash_available(cmd):
                self.verify_session(user_note=rest)
            elif not self._view_status["chat_active"]:
                self.transcript.append_message("error", "Click 'New chat' before running /verify.")
            else:
                self.transcript.append_message("error", "Start a CAD task before running /verify.")
        elif cmd == "compact":
            if self._is_slash_available(cmd):
                self.compact_session()
            else:
                self.transcript.append_message("error", "Click 'New chat' before running /compact.")
        elif cmd == "status":
            self.open_status()
        else:
            self.transcript.append_message("error", f"Unknown command '/{cmd}'")

    def open_settings(self) -> bool:
        if self.busy or self._closing:
            return False
        dlg = SettingsDialog(self, config_path=self._config_path, active_keys=self._active_keys)
        if dlg.exec() != QtWidgets.QDialog.Accepted or self.busy or self._closing:
            return False
        profile, client, self._active_keys = dlg.saved
        self._show_profile(profile)
        self._session.update_model(*client)
        self._view_status = self._session.status()
        self._update_context_bar()
        self._sync_controls()
        return True

    def _has_model(self) -> bool:
        if self._session.model is not None:
            return True
        self.transcript.append_message("system", "Model is not configured. Open Settings to configure a profile.")
        return False

    def send_text(self, text: str) -> bool:
        clean = text.strip()
        if not clean or self.busy or self._closing or not self._view_status["chat_active"] or not self._has_model():
            return False

        def job(emit: Callable[[AgentEvent], None], cancel: Event) -> AgentResult:
            return self._session.run(clean, on_event=emit, cancel=cancel)

        if not self._submit("run", job):
            return False
        self.transcript.append_message("user", clean)
        return True

    def open_task_dialog(self, workflow: str, *, initial_prompt: str = "") -> bool:
        if workflow not in WORKFLOWS or not self._is_slash_available(workflow) or not self._has_model():
            return False
        dlg = TaskDialog(self, workflow, initial_prompt=initial_prompt)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return False
        inputs = dlg.result_data()

        def job(emit: Callable[[AgentEvent], None], cancel: Event) -> AgentResult:
            self._session.start_task(workflow, **inputs)
            return self._session.run(on_event=emit, cancel=cancel)

        if not self._submit("task", job):
            return False
        self.transcript.append_message("system", f"Starting task: {workflow}")
        return True

    def new_session(self) -> bool:
        if self._view_status["chat_active"]:
            return False
        return self._submit("new", lambda _emit, _cancel: self._session.start_chat())

    def verify_session(self, user_note: str = "") -> bool:
        """Verify the active CAD task and review the evidence when a model is configured."""
        if not self._is_slash_available("verify"):
            return False
        clean_note = user_note.strip()

        def job(emit: Callable[[AgentEvent], None], cancel: Event) -> dict[str, Any]:
            review = self._session.model is not None

            def wrapped_emit(event: AgentEvent) -> None:
                if event.kind == "verify_summary":
                    images = self._session.list_images()
                    event = AgentEvent("verify_summary", event.step, {**event.data, "images": images})
                emit(event)

            return self._session.verify(review=review, user_note=clean_note, on_event=wrapped_emit, cancel=cancel)

        if not self._submit("verify", job):
            return False
        self.transcript.append_message("user", f"/verify {clean_note}" if clean_note else "/verify")
        return True

    def compact_session(self) -> bool:
        if not self._is_slash_available("compact") or not self._has_model():
            return False

        def job(emit: Callable[[AgentEvent], None], cancel: Event) -> bool:
            return self._session.compact(on_event=emit, cancel=cancel)

        return self._submit("compact", job)

    def save_session(self) -> bool:
        if self.busy or self._closing or self._view_status["target"] is None:
            return False
        default_path = self._session.default_save_path()
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save CAD Model", str(default_path) if default_path is not None else "", f"FreeCAD (*{DEFAULT_MODEL_EXT})",
        )
        return bool(path) and self._submit("save", lambda _emit, _cancel: self._session.save(path))

    def _close_job(self, _emit: Callable[[AgentEvent], None], _cancel: Event) -> dict[str, Any]:
        return self._session.close()

    def end_session(self) -> bool:
        if self._closing or not self._view_status["chat_active"]:
            return False
        return self._submit("close", self._close_job)

    def pause_run(self) -> None:
        self._worker.cancel()
        self._sync_controls()

    def open_images(self) -> None:
        if not self._cached_images or self._closing:
            return
        if self._image_dlg is None:
            self._image_dlg = ImageViewerDialog(self)
        self._image_dlg.update_entries(self._cached_images)
        self._image_dlg.show()
        self._image_dlg.raise_()

    def open_journal(self) -> None:
        if self._view_status["workflow"] is not None:
            JournalDialog(self, Path(self._view_status["session_dir"]) / "journal.json").exec()

    def open_status(self) -> None:
        st = self._view_status
        profile = self._active_profile
        if profile is not None:
            provider = resolve_provider(profile.provider)
            model = f"{profile.name} ({provider.name}/{profile.model})"
        else:
            model = "(not set)"
        workflow = st["workflow"] or ("chat" if st["chat_active"] else "(none)")
        lines = [
            f"State: {self.status_label.text()}",
            f"Model: {model}",
            f"Workflow: {workflow}",
            f"Session folder: {st['session_dir'] or '(not started)'}",
            f"Target: {st['target']['document'] if st['target'] else '(unbound)'}",
            f"Source: {st['source']['document'] if st['source'] else '(unbound)'}",
            f"Saved FCStd: {st['saved_path'] or '(unsaved)'}",
            f"Images: {len(self._cached_images)}",
            f"Context: {self.context_percent.text()} ({self.context_count.text()})",
        ]
        StatusDialog(self, "\n".join(lines)).exec()

    def _close_image_viewer(self) -> None:
        if self._image_dlg is not None:
            self._image_dlg.close()
            self._image_dlg.deleteLater()
            self._image_dlg = None

    def request_shutdown(self, on_done: Callable[[], None], *, close_target: bool = True) -> None:
        """Wait for work to finish before closing or detaching the session."""
        self._closing = True
        self._shutdown_close_target = self._shutdown_close_target and close_target
        self._shutdown_callbacks.append(on_done)
        self._close_image_viewer()
        self._advance_shutdown()

    def _advance_shutdown(self, *, close_finished: bool = False) -> None:
        if self.busy:
            self._worker.cancel()
            self._sync_controls()
            return
        if self._shutdown_close_target and not close_finished and self._view_status["chat_active"]:
            self._submit("close", self._close_job)
            return
        if not self._shutdown_close_target:
            self._session.detach()
            self._view_status = self._session.status()
            self._set_images([])
        self._sync_controls()
        callbacks, self._shutdown_callbacks = self._shutdown_callbacks, []
        for callback in callbacks:
            callback()

    @QtCore.Slot(object)
    def _on_worker_event(self, event: AgentEvent) -> None:
        data = event.data
        if event.kind == "turn_start" and self._active_tool:
            self._active_tool = ""
            self._sync_controls()
        elif event.kind == "verify_summary":
            self.transcript.append_message("system", data["summary"])
            self._set_images(data["images"])
            self._sync_controls()
        elif event.kind == "text_delta":
            self.transcript.append_stream_delta(data["text"])
        elif event.kind == "assistant_message":
            self.transcript.finish_stream(data["text"])
            if "usage" in data:
                self._view_status["last_usage"] = data["usage"]
                self._update_context_bar()
        elif event.kind == "tool_start" and (name := data.get("name")):
            self._active_tool = f"{name} {obj}" if (obj := data.get("object")) else name
            self._sync_controls()
        elif event.kind == "tool_end" and data["has_attachments"]:
            self._set_images(data["images"])
            self._sync_controls()
        elif event.kind == "compacted":
            self.transcript.append_message("system", f"Context compacted ({data['stage']}).")
            self._view_status["last_usage"] = None
            self._update_context_bar()
        elif event.kind == "warning":
            self.transcript.append_message("system", f"Warning: {data['message']}")

    def _show_outcome(self, status: str, message: str | None) -> None:
        if status == "cancelled":
            self._last_outcome = "Paused"
            self.transcript.append_message("system", "Paused.")
        elif status != "completed":
            failed = status in ("error", "uncertain_outcome")
            self._last_outcome = "Error" if failed else "Paused"
            self.transcript.append_message("error" if failed else "system", message or f"Run ended with status '{status}'")

    @QtCore.Slot(str, object, object)
    def _on_worker_finished(self, action: str, result: _SessionResult | None, error: dict[str, Any] | None) -> None:
        review = result.value.get("review") if action == "verify" and error is None else None
        review_text = review.get("text") if review is not None and review["status"] == "completed" else None
        if review_text:
            # A response without deltas still needs an assistant row to finalize.
            self.transcript.append_stream_delta("")
        self.transcript.finish_stream(review_text or None)
        if error is not None:
            self._view_status = self._session.status()
            status = "cancelled" if error["code"] == "cancelled" else "error"
            self._show_outcome(status, f"{error['code']}: {error['message']}")
        else:
            self._view_status = result.status
            if result.images is not None:
                self._set_images(result.images)
            if action in ("run", "task"):
                self._show_outcome(result.value.status, result.value.error)
            elif action == "verify":
                if review is None:
                    self.transcript.append_message("system", "Model is not configured; skipped AI semantic review.")
                elif review["status"] == "cancelled":
                    self._show_outcome("cancelled", None)
                elif review["status"] == "error":
                    self._show_outcome(
                        "error",
                        f"{review.get('error_code') or 'review_failed'}: "
                        f"{review.get('error') or 'Verification review failed'}",
                    )
            elif action == "new":
                self._close_image_viewer()
                self.transcript.clear_messages()
                self.transcript.append_message("system", "Started new chat session.")
            elif action == "compact" and not result.value:
                self.transcript.append_message("system", "Nothing to compact.")
            elif action == "save":
                self.transcript.append_message("system", f"Saved: {result.value['path']}")
            elif action == "close":
                self._close_image_viewer()
                self.transcript.append_message("system", "Chat session ended.")
                if source_error := result.value.get("source_error"):
                    self.transcript.append_message("system", f"Warning: Source close failed: {source_error}")

        self._active_tool = ""
        self._update_context_bar()
        if self._closing:
            self._advance_shutdown(close_finished=action == "close")
            return
        self._sync_controls()
