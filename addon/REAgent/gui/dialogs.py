"""Task launcher, image viewer, journal timeline, and status dialogs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from REAgent.client.journal import format_journal_summary, read_journal
from REAgent.client.session import CadSession
from REAgent.gui import QtCore, QtGui, QtWidgets

_PAIRED_CAPTURE_RE = re.compile(r"^(\d+)_paired_(source|target)_(.+)\.png$")

_WORKFLOW_META: dict[str, tuple[str, str, str]] = {
    "stp2cad": ("STP to CAD", "STEP file", "STEP files (*.stp *.step)"),
    "stl2cad": ("STL to CAD", "STL file", "STL files (*.stl)"),
    "drawing2cad": ("Drawing to CAD", "DXF file", "DXF files (*.dxf)"),
    "image2cad": ("Image to CAD", "Reference images", "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All files (*)"),
    "text2cad": ("Text to CAD", "", ""),
}


class TaskDialog(QtWidgets.QDialog):
    """Collect required workflow inputs and a parent folder for the new task."""

    def __init__(self, parent: Any, workflow: str, *, initial_prompt: str = "") -> None:
        super().__init__(parent)
        self._workflow = workflow
        title, input_label, self._file_filter = _WORKFLOW_META[workflow]
        self.setWindowTitle(title)
        self.setMinimumWidth(500)

        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        layout.addLayout(form)

        self._paths_input: QtWidgets.QLineEdit | QtWidgets.QPlainTextEdit | None = None
        if input_label:
            if workflow == "image2cad":
                self._paths_input = QtWidgets.QPlainTextEdit()
                self._paths_input.setMaximumHeight(80)
                self._paths_input.setPlaceholderText("One image path per line")
            else:
                self._paths_input = QtWidgets.QLineEdit()
            self._paths_input.textChanged.connect(self._update_valid)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(self._paths_input, 1)
            browse = QtWidgets.QPushButton("Browse…")
            browse.clicked.connect(self._browse_inputs)
            row.addWidget(browse)
            form.addRow(input_label, row)

        self._output_dir = QtWidgets.QLineEdit(str(CadSession.default_task_dir(workflow).parent))
        out_row = QtWidgets.QHBoxLayout()
        out_row.addWidget(self._output_dir, 1)
        out_btn = QtWidgets.QPushButton("Browse…")
        out_btn.clicked.connect(self._browse_output)
        out_row.addWidget(out_btn)
        form.addRow("Parent folder", out_row)

        self._prompt = QtWidgets.QPlainTextEdit()
        self._prompt.setMaximumHeight(110)
        self._prompt.setPlainText(initial_prompt)
        form.addRow("Instructions" if input_label else "Part description", self._prompt)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self._ok_btn = buttons.button(QtWidgets.QDialogButtonBox.Ok)
        self._ok_btn.setText("Start")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._output_dir.textChanged.connect(self._update_valid)
        if self._paths_input is None:
            self._prompt.textChanged.connect(self._update_valid)
        self._update_valid()

    def _selected_paths(self) -> list[str]:
        if self._paths_input is None:
            return []
        if self._workflow == "image2cad":
            return [path for line in self._paths_input.toPlainText().splitlines() if (path := line.strip())]
        path = self._paths_input.text().strip()
        return [path] if path else []

    def _browse_inputs(self) -> None:
        if self._workflow == "image2cad":
            paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "Select Reference Images", "", self._file_filter)
            if not paths:
                return
            self._paths_input.setPlainText("\n".join(paths))
            path = paths[0]
        else:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Select Source File", "", self._file_filter)
            if not path:
                return
            self._paths_input.setText(path)
        self._output_dir.setText(str(Path(path).resolve().parent))

    def _browse_output(self) -> None:
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Select Parent Folder", self._output_dir.text().strip())
        if chosen:
            self._output_dir.setText(chosen)

    def _update_valid(self) -> None:
        required = self._selected_paths() if self._paths_input is not None else self._prompt.toPlainText().strip()
        self._ok_btn.setEnabled(bool(required and self._output_dir.text().strip()))

    def result_data(self) -> dict[str, Any]:
        """Return the confirmed inputs for CadSession.start_task()."""
        paths = [str(Path(path).resolve()) for path in self._selected_paths()]
        return {
            "session_dir": CadSession.default_task_dir(self._workflow, self._output_dir.text().strip()),
            "source_path": paths[0] if self._paths_input is not None and self._workflow != "image2cad" else None,
            "reference_images": paths if self._workflow == "image2cad" else [],
            "user_prompt": self._prompt.toPlainText().strip(),
        }


class _ZoomGraphicsView(QtWidgets.QGraphicsView):
    """Pan and zoom an image while tracking manual zoom or fit-to-window mode."""

    zoom_changed = QtCore.Signal(float)
    MIN_ZOOM = 0.1
    MAX_ZOOM = 16.0

    def __init__(self) -> None:
        super().__init__()
        self._fit = False
        scene = QtWidgets.QGraphicsScene(self)
        self.setScene(scene)
        self._item = scene.addPixmap(QtGui.QPixmap())
        self.setDragMode(QtWidgets.QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)

    def set_image(self, pixmap: QtGui.QPixmap) -> bool:
        self._fit = False
        self._item.setPixmap(pixmap)
        self.scene().setSceneRect(QtCore.QRectF(pixmap.rect()))
        loaded = not pixmap.isNull()
        self.setEnabled(loaded)
        if loaded:
            self.fit_image()
        return loaded

    def fit_image(self) -> None:
        self._fit = True
        self.resetTransform()
        self.fitInView(self._item, QtCore.Qt.KeepAspectRatio)
        self.zoom_changed.emit(self.transform().m11())

    def set_zoom(self, value: float) -> None:
        self._fit = False
        bounded = max(self.MIN_ZOOM, min(self.MAX_ZOOM, value))
        scale = bounded / self.transform().m11()
        self.scale(scale, scale)
        self.zoom_changed.emit(bounded)

    def zoom_by(self, factor: float) -> None:
        self.set_zoom(self.transform().m11() * factor)

    def wheelEvent(self, event: Any) -> None:
        delta = event.angleDelta().y()
        if delta:
            self.zoom_by(1.25 if delta > 0 else 0.8)
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._fit:
            self.fit_image()


@dataclass(frozen=True)
class _ViewerItem:
    label: str
    right: dict[str, str]
    left: dict[str, str] | None = None
    left_title: str | None = None
    right_title: str | None = None
    artifact_version: str | None = None

    @property
    def key(self) -> str:
        right_path = self.right["path"]
        return f"{self.left['path']}|{right_path}" if self.left is not None else right_path


def _group_viewer_items(entries: list[dict[str, str]]) -> list[_ViewerItem]:
    groups: dict[str | tuple[str, str], dict[str, dict[str, str]]] = {}
    verification = []
    for entry in entries:
        kind = entry["kind"]
        if kind == "verify_pair":
            left_title, right_title = entry["left_title"], entry["right_title"]
            verification.append(_ViewerItem(
                entry["label"],
                right={"label": right_title, "path": entry["right_path"], "kind": "verify"},
                left={"label": left_title, "path": entry["left_path"], "kind": "verify"},
                left_title=left_title,
                right_title=right_title,
                artifact_version=entry.get("artifact_version"),
            ))
        elif kind == "verify":
            verification.append(_ViewerItem(entry["label"], entry, artifact_version=entry.get("artifact_version")))
        else:
            path = entry["path"]
            if kind == "render" and (match := _PAIRED_CAPTURE_RE.match(Path(path).name)):
                sequence, role, view = match.groups()
                groups.setdefault((sequence, view), {})[role] = entry
            else:
                groups[path] = {"single": entry}

    items = []
    for key, group in groups.items():
        if len(group) == 2:
            sequence, view = key
            items.append(_ViewerItem(f"paired:{view} (#{int(sequence)})", group["target"], group["source"]))
        else:
            entry = next(iter(group.values()))
            items.append(_ViewerItem(entry["label"], entry))
    return [*items, *verification]


class ImageViewerDialog(QtWidgets.QDialog):
    """Browse reference images and renders, with matching Source and Target captures side by side."""

    def __init__(self, parent: Any) -> None:
        super().__init__(parent)
        self.setWindowTitle("Images")
        self.resize(980, 640)
        self._items: list[_ViewerItem] = []

        layout = QtWidgets.QVBoxLayout(self)
        self._select = QtWidgets.QComboBox()
        layout.addWidget(self._select)

        self._info = QtWidgets.QLabel()
        self._info.setWordWrap(True)
        layout.addWidget(self._info)

        controls = QtWidgets.QHBoxLayout()
        self._prev_btn = QtWidgets.QPushButton("Previous")
        self._next_btn = QtWidgets.QPushButton("Next")
        self._prev_btn.clicked.connect(lambda: self._select.setCurrentIndex(self._select.currentIndex() - 1))
        self._next_btn.clicked.connect(lambda: self._select.setCurrentIndex(self._select.currentIndex() + 1))
        controls.addWidget(self._prev_btn)
        controls.addWidget(self._next_btn)

        self._left_view = _ZoomGraphicsView()
        self._view = _ZoomGraphicsView()
        for label, cb in (
            ("−", lambda: self._zoom_active(0.8)),
            ("+", lambda: self._zoom_active(1.25)),
            ("100%", lambda: self._set_zoom_active(1.0)),
            ("Fit", self._fit_active),
        ):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(cb)
            controls.addWidget(button)
        self._zoom = QtWidgets.QLabel("—")
        self._view.zoom_changed.connect(lambda value: self._zoom.setText(f"{round(value * 100)}%"))
        controls.addWidget(self._zoom)
        controls.addStretch(1)
        layout.addLayout(controls)

        canvases = QtWidgets.QHBoxLayout()
        self._left_pane = QtWidgets.QWidget()
        left_box = QtWidgets.QVBoxLayout(self._left_pane)
        left_box.setContentsMargins(0, 0, 0, 0)
        self._left_title = QtWidgets.QLabel("SOURCE")
        self._left_title.setAlignment(QtCore.Qt.AlignCenter)
        left_box.addWidget(self._left_title)
        left_box.addWidget(self._left_view, 1)
        canvases.addWidget(self._left_pane, 1)

        right_box = QtWidgets.QVBoxLayout()
        right_box.setContentsMargins(0, 0, 0, 0)
        self._right_title = QtWidgets.QLabel("TARGET")
        self._right_title.setAlignment(QtCore.Qt.AlignCenter)
        right_box.addWidget(self._right_title)
        right_box.addWidget(self._view, 1)
        canvases.addLayout(right_box, 1)
        layout.addLayout(canvases, 1)

        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.close)
        layout.addWidget(close_btn)
        self._select.currentIndexChanged.connect(self._display)
        self._display(-1)

    def _active_views(self) -> tuple[_ZoomGraphicsView, ...]:
        views = (self._view,) if self._left_pane.isHidden() else (self._left_view, self._view)
        return tuple(view for view in views if view.isEnabled())

    def _zoom_active(self, factor: float) -> None:
        for view in self._active_views():
            view.zoom_by(factor)

    def _set_zoom_active(self, value: float) -> None:
        for view in self._active_views():
            view.set_zoom(value)

    def _fit_active(self) -> None:
        for view in self._active_views():
            view.fit_image()

    def update_entries(self, entries: list[dict[str, str]]) -> None:
        """Refresh changed images, keeping the current selection when possible."""
        items = _group_viewer_items(entries)
        if items == self._items:
            return
        previous = self._select.currentData()
        self._items = items
        with QtCore.QSignalBlocker(self._select):
            self._select.clear()
            for number, item in enumerate(items, 1):
                self._select.addItem(f"{number} · {item.label}", item.key)
            index = self._select.findData(previous)
            self._select.setCurrentIndex(index if index >= 0 else len(items) - 1)
        self._display(self._select.currentIndex())

    def _display(self, index: int) -> None:
        self._prev_btn.setEnabled(index > 0)
        self._next_btn.setEnabled(0 <= index < len(self._items) - 1)
        item = self._items[index] if index >= 0 else None
        paired = item is not None and item.left is not None
        self._left_pane.setVisible(paired)
        self._right_title.setVisible(paired)
        if item is None:
            self._info.setText("No images in this session.")
            self._zoom.setText("—")
            self._view.set_image(QtGui.QPixmap())
            return

        right = item.right
        images = [(self._view, right)]
        if item.left is not None:
            left = item.left
            self._left_title.setText(item.left_title or f"SOURCE · {left['label']}")
            self._right_title.setText(item.right_title or f"TARGET · {right['label']}")
            images.insert(0, (self._left_view, left))
        paths = " | ".join(entry["path"] for _, entry in images)
        # Decode directly because the file-name pixmap cache can survive a same-path overwrite.
        failed = [
            entry["path"] for view, entry in images
            if not view.set_image(QtGui.QPixmap.fromImageReader(QtGui.QImageReader(entry["path"])))
        ]
        if failed:
            self._zoom.setText("—")
            self._info.setText("Unable to load image: " + " | ".join(failed))
        else:
            kind = "Paired" if paired else right["kind"].title()
            self._info.setText(f"{kind} · {item.label} ({paths})")


class JournalDialog(QtWidgets.QDialog):
    """Show the active task's journal timeline."""

    def __init__(self, parent: Any, log_path: Path) -> None:
        super().__init__(parent)
        self._log_path = log_path
        self.setWindowTitle("Journal")
        self.resize(700, 500)
        layout = QtWidgets.QVBoxLayout(self)

        self._summary = QtWidgets.QPlainTextEdit()
        self._summary.setReadOnly(True)
        layout.addWidget(self._summary, 1)

        bar = QtWidgets.QHBoxLayout()
        bar.addStretch(1)
        refresh = QtWidgets.QPushButton("Refresh")
        refresh.clicked.connect(self.reload)
        bar.addWidget(refresh)
        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.close)
        bar.addWidget(close_btn)
        layout.addLayout(bar)
        self.reload()

    def reload(self) -> None:
        data, error = read_journal(self._log_path)
        summary = "(No journal recorded yet)"
        if data is not None:
            try:
                summary = format_journal_summary(data)
            except (TypeError, ValueError) as exc:
                error = str(exc)
        if error is not None:
            summary = f"Failed to load journal ({self._log_path}):\n{error}"
        self._summary.setPlainText(summary)


class StatusDialog(QtWidgets.QDialog):
    """Show the current session status."""

    def __init__(self, parent: Any, summary: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("Status")
        self.resize(560, 360)
        layout = QtWidgets.QVBoxLayout(self)
        box = QtWidgets.QPlainTextEdit()
        box.setReadOnly(True)
        box.setPlainText(summary)
        layout.addWidget(box, 1)
        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.close)
        layout.addWidget(close_btn)
