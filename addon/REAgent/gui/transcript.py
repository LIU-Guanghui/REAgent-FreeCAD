"""Selectable conversation transcript retaining the latest message rows."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import ceil
from typing import Any

from REAgent.gui import QtCore, QtGui, QtWidgets

_MAX_ROWS = 120


@dataclass(slots=True)
class _MessageRow:
    role: str
    frame: QtWidgets.QFrame
    editor: QtWidgets.QTextEdit
    bubble: QtWidgets.QFrame | None
    text: str = ""


class TranscriptWidget(QtWidgets.QScrollArea):
    """Display conversation messages and update the active assistant row as text arrives."""

    def __init__(self) -> None:
        super().__init__()
        self._rows: deque[_MessageRow] = deque()
        self._stream_row: _MessageRow | None = None

        self.setObjectName("REAgentTranscript")
        self.setStyleSheet(
            "QScrollArea#REAgentTranscript {background:#ffffff; border:1px solid #c5c9d0; border-radius:4px;}"
            "QWidget#REAgentMessages {background:#ffffff; color:#1f2328;}"
            "QFrame#REAgentMessageRow {border:none; border-bottom:1px solid #eef0f3;}"
        )
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)

        body = QtWidgets.QWidget()
        body.setObjectName("REAgentMessages")
        body.setAutoFillBackground(True)
        self.setWidget(body)

        self._layout = QtWidgets.QVBoxLayout(body)
        self._layout.setSpacing(4)
        self._layout.addStretch(1)

        bar = self.verticalScrollBar()
        self._scroll_max = bar.maximum()
        bar.rangeChanged.connect(self._follow_bottom)
        self.viewport().installEventFilter(self)

    def _follow_bottom(self, _minimum: int, maximum: int) -> None:
        bar = self.verticalScrollBar()
        at_bottom = bar.value() == self._scroll_max
        self._scroll_max = maximum
        if at_bottom:
            bar.setValue(maximum)

    def clear_messages(self) -> None:
        while self._rows:
            self._remove_oldest()

    def append_message(self, role: str, text: str) -> None:
        self._stream_row = None
        if not (clean := text.strip()):
            return
        self._set_row_text(self._create_row(role), clean)

    def append_stream_delta(self, chunk: str) -> None:
        if self._stream_row is None:
            self._stream_row = self._create_row("assistant")
        row = self._stream_row
        self._set_row_text(row, row.text + chunk)

    def finish_stream(self, final_text: str | None = None) -> None:
        row, self._stream_row = self._stream_row, None
        if row is None:
            return
        clean = (row.text if final_text is None else final_text).strip()
        if not clean:
            self._remove_row(row)
        elif clean != row.text:
            self._set_row_text(row, clean)

    def eventFilter(self, watched: Any, event: Any) -> bool:
        if watched is self.viewport() and event.type() == QtCore.QEvent.Resize:
            for row in self._rows:
                self._reflow_row(row)
        return super().eventFilter(watched, event)

    def _create_row(self, role: str) -> _MessageRow:
        frame = QtWidgets.QFrame()
        frame.setObjectName("REAgentMessageRow")
        line = QtWidgets.QHBoxLayout(frame)
        line.setContentsMargins(4, 6, 4, 6)

        editor = QtWidgets.QTextEdit()
        editor.setFrameShape(QtWidgets.QFrame.NoFrame)
        editor.setReadOnly(True)
        editor.setFocusPolicy(QtCore.Qt.ClickFocus)
        editor.setLineWrapMode(QtWidgets.QTextEdit.WidgetWidth)
        editor.setWordWrapMode(QtGui.QTextOption.WrapAtWordBoundaryOrAnywhere)
        editor.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        editor.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        color = "#57606a" if role == "system" else "#1f2328"
        editor.setStyleSheet(f"QTextEdit {{background:transparent; color:{color}; border:none; padding:0;}}")
        editor.document().setDocumentMargin(0)

        bubble = None
        if role in ("user", "error"):
            bubble = QtWidgets.QFrame()
            bubble.setObjectName("REAgentMessageBubble")
            bg = "#e3edff" if role == "user" else "#fbe9e7"
            bubble.setStyleSheet(f"QFrame#REAgentMessageBubble {{background:{bg}; border:none; border-radius:8px;}}")
            box = QtWidgets.QVBoxLayout(bubble)
            box.setContentsMargins(9, 7, 9, 7)
            box.addWidget(editor)
            if role == "user":
                line.addStretch(1)
            line.addWidget(bubble)
        else:
            line.addWidget(editor)

        self._layout.insertWidget(self._layout.count() - 1, frame)
        row = _MessageRow(role, frame, editor, bubble)
        self._rows.append(row)
        if len(self._rows) > _MAX_ROWS:
            self._remove_oldest()
        return row

    def _set_row_text(self, row: _MessageRow, text: str) -> None:
        row.text = text
        row.editor.setPlainText(text)
        self._reflow_row(row)

    def _remove_row(self, row: _MessageRow) -> None:
        self._rows.remove(row)
        self._layout.removeWidget(row.frame)
        row.frame.hide()
        row.frame.deleteLater()
        if self._stream_row is row:
            self._stream_row = None

    def _remove_oldest(self) -> None:
        self._remove_row(self._rows[0])

    def _reflow_row(self, row: _MessageRow) -> None:
        width = self.viewport().width()
        for layout in (self._layout, row.frame.layout()):
            margins = layout.contentsMargins()
            width -= margins.left() + margins.right()
        if row.bubble is not None:
            margins = row.bubble.layout().contentsMargins()
            width -= margins.left() + margins.right()
        document = row.editor.document()
        content_width = width
        if row.role == "user":
            max_width = max(1, int(width * 0.82))
            document.setTextWidth(max_width)
            content_width = min(max_width, max(1, ceil(document.idealWidth())))
        if content_width > 0:
            row.editor.setFixedWidth(content_width)
            document.setTextWidth(content_width)
            row.editor.setFixedHeight(ceil(document.size().height()))
