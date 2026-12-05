"""Main-thread dispatch and active-document context helpers."""

from __future__ import annotations

from concurrent.futures import Future, wait
from contextlib import contextmanager
from queue import Empty, SimpleQueue
from typing import Any, Callable, Iterator, TypeVar

from REAgent.errors import CadError

T = TypeVar("T")


class QtMainThreadDispatcher:
    """Queue bridge work from TCP threads onto the Qt main thread."""

    def __init__(self, qt_core: Any) -> None:
        self._queue: SimpleQueue[tuple[Callable[[], Any], Future[Any]]] = SimpleQueue()
        self._draining = False

        class _Notifier(qt_core.QObject):
            wakeup = qt_core.Signal()

        self._notifier = _Notifier()
        self._notifier.wakeup.connect(self._drain, qt_core.Qt.QueuedConnection)

    def call(self, fn: Callable[[], T], *, timeout: float = 30.0) -> T:
        """Submit from a worker thread and wait for the main thread to finish."""
        future: Future[T] = Future()
        self._queue.put((fn, future))
        self._notifier.wakeup.emit()
        if not wait((future,), timeout=timeout).done:
            if future.cancel():
                raise CadError("dispatch_timeout", f"FreeCAD main-thread call timed out after {timeout:.1f}s")
            raise CadError("dispatch_in_progress", f"FreeCAD main-thread call exceeded {timeout:.1f}s while executing")
        return future.result()

    def _drain(self) -> None:
        if self._draining:
            return
        self._draining = True
        try:
            while True:
                try:
                    fn, future = self._queue.get_nowait()
                except Empty:
                    return
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    result = fn()
                except BaseException as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(result)
        finally:
            self._draining = False


@contextmanager
def active_document(doc: Any, app: Any) -> Iterator[None]:
    """Temporarily activate the bound document and restore the previous name."""
    previous = app.ActiveDocument
    previous_name = previous.Name if previous is not None else None
    switched = previous_name != doc.Name
    if switched:
        app.setActiveDocument(doc.Name)
    try:
        yield
    finally:
        if switched and previous_name is not None:
            app.setActiveDocument(previous_name)
