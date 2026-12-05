"""Host single-view and 4-view orthographic rendering with Coin camera restoration."""

from __future__ import annotations

import base64
import math
import os
import tempfile
from typing import Any

from REAgent.errors import CadError, ProtocolError
from REAgent.host.primitives import SessionState

_INV_SQRT3 = 1.0 / math.sqrt(3.0)
_INV_SQRT6 = 1.0 / math.sqrt(6.0)

VIEW_CAMERA_SPECS: dict[str, dict[str, tuple[float, float, float]]] = {
    "front": {"forward": (0.0, 1.0, 0.0), "up": (0.0, 0.0, 1.0)},
    "back": {"forward": (0.0, -1.0, 0.0), "up": (0.0, 0.0, 1.0)},
    "left": {"forward": (1.0, 0.0, 0.0), "up": (0.0, 0.0, 1.0)},
    "right": {"forward": (-1.0, 0.0, 0.0), "up": (0.0, 0.0, 1.0)},
    "top": {"forward": (0.0, 0.0, -1.0), "up": (0.0, 1.0, 0.0)},
    "bottom": {"forward": (0.0, 0.0, 1.0), "up": (0.0, -1.0, 0.0)},
}
for _sx in (1, -1):
    for _sy in (1, -1):
        for _sz in (1, -1):
            _corner = f"iso_x{'p' if _sx > 0 else 'm'}_y{'p' if _sy > 0 else 'm'}_z{'p' if _sz > 0 else 'm'}"
            VIEW_CAMERA_SPECS[_corner] = {
                "forward": (-_sx * _INV_SQRT3, -_sy * _INV_SQRT3, -_sz * _INV_SQRT3),
                "up": (-_sx * _sz * _INV_SQRT6, -_sy * _sz * _INV_SQRT6, 2.0 * _INV_SQRT6),
            }

# FreeCAD standard front-right-top isometric eye (+X, -Y, +Z).
VIEW_CAMERA_SPECS["isometric"] = VIEW_CAMERA_SPECS["iso_xp_ym_zp"]

_FOUR_VIEW_ORDER = ("front", "right", "top", "isometric")
_TILE_WIDTH = 640
_TILE_HEIGHT = 480


def _normalize(vec: tuple[float, float, float]) -> tuple[float, float, float]:
    norm = math.hypot(*vec)
    return (vec[0] / norm, vec[1] / norm, vec[2] / norm)


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _camera_quaternion(
    forward: tuple[float, float, float],
    up: tuple[float, float, float],
) -> tuple[float, float, float, float]:
    """Compute Coin orientation quaternion (qx, qy, qz, qw) from camera forward and up vectors."""
    fwd = _normalize(forward)
    right = _normalize(_cross(fwd, up))
    ortho_up = _normalize(_cross(right, fwd))
    back = (-fwd[0], -fwd[1], -fwd[2])
    m00, m01, m02 = right[0], ortho_up[0], back[0]
    m10, m11, m12 = right[1], ortho_up[1], back[1]
    m20, m21, m22 = right[2], ortho_up[2], back[2]
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        qw, qx, qy, qz = 0.25 * s, (m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        qw, qx, qy, qz = (m21 - m12) / s, 0.25 * s, (m01 + m10) / s, (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        qw, qx, qy, qz = (m02 - m20) / s, (m01 + m10) / s, 0.25 * s, (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        qw, qx, qy, qz = (m10 - m01) / s, (m02 + m20) / s, (m12 + m21) / s, 0.25 * s
    norm = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    return (qx / norm, qy / norm, qz / norm, qw / norm)


def _render_modules() -> tuple[Any, Any, Any, Any]:
    import FreeCADGui as Gui
    from pivy import coin
    from PySide import QtCore, QtGui

    return Gui, coin, QtCore, QtGui


def _drain_events(qt_core: Any) -> None:
    flags = qt_core.QEventLoop.ExcludeUserInputEvents | qt_core.QEventLoop.ExcludeSocketNotifiers
    qt_core.QCoreApplication.processEvents(flags)


def _save_qimage_png(image: Any, qt_core: Any) -> bytes:
    buffer = qt_core.QBuffer()
    buffer.open(qt_core.QIODevice.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise CadError("render_encode_failed", "Failed to encode rendered QImage to PNG")
    return bytes(buffer.data())


def _compose_four_view(tiles: dict[str, Any], qt_gui: Any) -> Any:
    width, height = _TILE_WIDTH, _TILE_HEIGHT
    canvas = qt_gui.QImage(width * 2, height * 2, qt_gui.QImage.Format_ARGB32)
    canvas.fill(qt_gui.QColor(255, 255, 255))
    painter = qt_gui.QPainter(canvas)
    try:
        painter.setPen(qt_gui.QColor(32, 32, 32))
        positions = ((0, 0), (width, 0), (0, height), (width, height))
        for direction, (x, y) in zip(_FOUR_VIEW_ORDER, positions):
            tile = tiles[direction]
            if (tile.width(), tile.height()) != (width, height):
                raise CadError("invalid_render_size", f"Rendered tile {direction!r} must be {width}x{height}")
            painter.drawImage(x, y, tile)
            painter.drawText(x + 10, y + 20, direction.upper())
    finally:
        painter.end()
    return canvas


def cad_render(
    session: SessionState,
    *,
    mode: str = "four_view",
    view: str = "isometric",
) -> dict[str, Any]:
    """Render a single view or four orthographic views and then restore the camera."""
    if mode == "paired":
        raise ProtocolError(
            "paired_requires_client",
            "Single host cannot stitch cross-process paired renders; client orchestrates separate Source/Target renders",
        )
    if mode == "single" and view == "four_view":
        raise ProtocolError("invalid_view", "'four_view' is not a single camera direction")

    gui, coin, qt_core, qt_gui = _render_modules()
    document_name = session.binding.document
    gui_doc = gui.getDocument(document_name)
    active_view = gui_doc.ActiveView if gui_doc is not None else None
    if active_view is None:
        raise CadError("no_active_view", f"Document {document_name!r} has no active FreeCAD GUI view")

    camera = active_view.getCamera()
    directions = (view,) if mode == "single" else _FOUR_VIEW_ORDER
    tiles: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="reagent_render_") as tmp_dir:
        try:
            active_view.stopAnimating()
            active_view.setCameraType("Orthographic")
            camera_node = active_view.getCameraNode()
            scene_graph = active_view.getSceneGraph()
            viewport = coin.SbViewportRegion(_TILE_WIDTH, _TILE_HEIGHT)
            for direction in directions:
                spec = VIEW_CAMERA_SPECS[direction]
                orientation = _camera_quaternion(spec["forward"], spec["up"])
                camera_node.orientation.setValue(coin.SbRotation(*orientation))
                camera_node.viewAll(scene_graph, viewport)
                active_view.stopAnimating()
                _drain_events(qt_core)
                tile_path = os.path.join(tmp_dir, f"{direction}.png")
                active_view.saveImage(tile_path, _TILE_WIDTH, _TILE_HEIGHT, "White")
                image = qt_gui.QImage(tile_path)
                if image.isNull():
                    raise CadError("render_read_failed", f"Failed to read rendered frame for view {direction!r}")
                tiles[direction] = image
        finally:
            active_view.setCamera(camera)
            _drain_events(qt_core)

    final = tiles[view] if mode == "single" else _compose_four_view(tiles, qt_gui)
    png_bytes = _save_qimage_png(final, qt_core)
    return {
        "mode": mode,
        "views": list(directions),
        "width": final.width(),
        "height": final.height(),
        "media_type": "image/png",
        "data_b64": base64.b64encode(png_bytes).decode("ascii"),
        "rev": session.current_rev(),
    }
