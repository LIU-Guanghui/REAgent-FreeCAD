"""Run one session job at a time and deliver its results to the GUI thread."""

from __future__ import annotations

import threading
from typing import Any, Callable

from REAgent.errors import REAgentError
from REAgent.gui import QtCore


class SessionWorker(QtCore.QObject):
    event_received = QtCore.Signal(object)
    finished = QtCore.Signal(str, object, object)
    _completed = QtCore.Signal(str, object, object)

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._action: str | None = None
        self._cancel: threading.Event | None = None
        self._completed.connect(self._finish, QtCore.Qt.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._action is not None

    @property
    def active_action(self) -> str | None:
        return self._action

    @property
    def cancel_requested(self) -> bool:
        return self._cancel is not None and self._cancel.is_set()

    def submit(self, action: str, fn: Callable[[Callable[[Any], None], threading.Event], Any]) -> bool:
        """Refuse another job until Qt has delivered the current result."""
        if self.busy:
            return False
        cancel = threading.Event()
        self._action = action
        self._cancel = cancel

        def run() -> None:
            result = error = None
            try:
                result = fn(self.event_received.emit, cancel)
            except REAgentError as exc:
                error = exc.to_dict()
            except Exception as exc:
                error = {"code": type(exc).__name__, "message": str(exc)}
            self._completed.emit(action, result, error)

        threading.Thread(target=run, name=f"REAgentWorker-{action}", daemon=True).start()
        return True

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    @QtCore.Slot(str, object, object)
    def _finish(self, action: str, result: Any, error: dict[str, Any] | None) -> None:
        self._action = self._cancel = None
        self.finished.emit(action, result, error)
