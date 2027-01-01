"""Host orthographic screenshots and hidden-line engineering views."""

from __future__ import annotations

import base64
import math
import os
import tempfile
from typing import Any

from REAgent.errors import CadError, ProtocolError
from REAgent.host.primitives import SessionState
from REAgent.host.properties import select_primary_shape, shape_tight_bbox
from REAgent.tools import validate_box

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
_HLR_VIEWS = ("front", "right", "top")
# TechDraw returns projector-plane XY. Convert its axes to the screenshot axes.
_HLR_TO_VIEW = {
    "front": lambda x, y: (y, -x),  # -Z, +X to +X, +Z
    "right": lambda x, y: (-y, x),  # +Z, -Y to +Y, +Z
    "top": lambda x, y: (x, y),     # +X, +Y
}
_TILE_WIDTH = 640
_TILE_HEIGHT = 480
_AXIS_TRIAD = (("X", (210, 40, 40)), ("Y", (30, 150, 50)), ("Z", (35, 95, 220)))

_Vec3 = tuple[float, float, float]


def _normalize(vec: _Vec3) -> _Vec3:
    norm = math.hypot(*vec)
    return (vec[0] / norm, vec[1] / norm, vec[2] / norm)


def _cross(a: _Vec3, b: _Vec3) -> _Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _camera_basis(forward: _Vec3, up: _Vec3) -> tuple[_Vec3, _Vec3, _Vec3]:
    fwd = _normalize(forward)
    right = _normalize(_cross(fwd, up))
    ortho_up = _normalize(_cross(right, fwd))
    return right, ortho_up, fwd


def _draw_axis_triad(
    painter: Any, qt_core: Any, qt_gui: Any, direction: str, origin_x: float, origin_y: float,
) -> None:
    spec = VIEW_CAMERA_SPECS[direction]
    right, ortho_up, fwd = _camera_basis(spec["forward"], spec["up"])
    painter.save()
    try:
        painter.setRenderHint(qt_gui.QPainter.Antialiasing, True)
        for _depth, label, color, dx, dy in sorted(
            ((fwd[i], label, color, right[i], -ortho_up[i]) for i, (label, color) in enumerate(_AXIS_TRIAD)),
            reverse=True,
        ):
            length = math.hypot(dx, dy)
            qcolor = qt_gui.QColor(*color)
            painter.setPen(qt_gui.QPen(qcolor, 2.0))
            painter.setBrush(qt_gui.Qt.NoBrush)
            if length <= 0.15:
                painter.setBrush(qcolor)
                painter.drawEllipse(qt_core.QPointF(origin_x, origin_y), 2.5, 2.5)
                continue
            ux, uy = dx / length, dy / length
            tip_x, tip_y = origin_x + ux * 24.0, origin_y + uy * 24.0
            painter.drawLine(qt_core.QPointF(origin_x, origin_y), qt_core.QPointF(tip_x, tip_y))
            for side in (-1.0, 1.0):
                wing_x = tip_x - ux * 7.0 - uy * side * 3.5
                wing_y = tip_y - uy * 7.0 + ux * side * 3.5
                painter.drawLine(qt_core.QPointF(tip_x, tip_y), qt_core.QPointF(wing_x, wing_y))
            label_x, label_y = origin_x + ux * 34.0, origin_y + uy * 34.0
            painter.drawText(
                qt_core.QRectF(label_x - 7.0, label_y - 8.0, 14.0, 16.0),
                qt_core.Qt.AlignCenter,
                label,
            )
    finally:
        painter.restore()


def _camera_quaternion(forward: _Vec3, up: _Vec3) -> tuple[float, float, float, float]:
    """Compute Coin orientation quaternion (qx, qy, qz, qw) from camera forward and up vectors."""
    right, ortho_up, fwd = _camera_basis(forward, up)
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


def _frame_camera(camera_node: Any, coin: Any, frame: tuple[_Vec3, _Vec3], forward: _Vec3, up: _Vec3) -> None:
    lo, hi = frame
    center = tuple((lower + upper) / 2.0 for lower, upper in zip(lo, hi))
    half_lengths = tuple((upper - lower) / 2.0 for lower, upper in zip(lo, hi))
    right, ortho_up, fwd = _camera_basis(forward, up)
    proj_r, proj_u, proj_f = (sum(half * abs(axis) for half, axis in zip(half_lengths, basis)) for basis in (right, ortho_up, fwd))
    aspect = _TILE_WIDTH / _TILE_HEIGHT
    # An end-on line has zero width and height. Use its depth to keep a finite view.
    ortho_height = 2.0 * 1.15 * (max(proj_u, proj_r / aspect) or proj_f)
    dist = proj_f + ortho_height
    clipping_margin = ortho_height / 2.0
    camera_node.position.setValue(coin.SbVec3f(*(c - dist * axis for c, axis in zip(center, fwd))))
    camera_node.height.setValue(ortho_height)
    camera_node.focalDistance.setValue(dist)
    camera_node.nearDistance.setValue(ortho_height - clipping_margin)
    camera_node.farDistance.setValue(dist + proj_f + clipping_margin)


def _qt_modules() -> tuple[Any, Any]:
    from PySide import QtCore, QtGui

    return QtCore, QtGui


def _render_modules() -> tuple[Any, Any, Any, Any]:
    import FreeCADGui as Gui
    from pivy import coin

    return Gui, coin, *_qt_modules()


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


def render_hlr_three_view(shape: Any, *, qt_core: Any = None, qt_gui: Any = None) -> Any:
    """Draw the TechDraw projections with one scale for all three views."""
    if qt_core is None or qt_gui is None:
        core, gui = _qt_modules()
        qt_core = qt_core if qt_core is not None else core
        qt_gui = qt_gui if qt_gui is not None else gui

    projections = []
    try:
        import FreeCAD as App
        import TechDraw

        sizes = shape_tight_bbox(shape)["size_mm"]
        deflection = max(max(sizes), 0.0001) / (4 * _TILE_WIDTH)
        for view in _HLR_VIEWS:
            direction = App.Vector(*(-axis for axis in VIEW_CAMERA_SPECS[view]["forward"]))
            groups = TechDraw.projectEx(shape, direction)
            to_view = _HLR_TO_VIEW[view]
            # Paint hidden edges first so an overlapping visible edge stays solid.
            hidden, visible = (
                [
                    [to_view(point.x, point.y) for point in edge.discretize(QuasiDeflection=deflection)]
                    for i in indices if not groups[i].isNull()
                    for edge in groups[i].Edges
                ]
                for indices in ((5, 6, 8), (0, 1, 3))
            )
            us, vs = zip(*(xy for layer in (hidden, visible) for line in layer for xy in line))
            projections.append((hidden, visible, (min(us), min(vs), max(us), max(vs))))
    except Exception as exc:
        raise CadError("hlr_unavailable", f"Unable to project hidden-line views: {exc}") from exc

    margin, header = 32, 24
    plot_width = _TILE_WIDTH - 2 * margin
    plot_height = _TILE_HEIGHT - 2 * margin - header
    mm_per_px = max(max((u1 - u0) / plot_width, (v1 - v0) / plot_height) for _, _, (u0, v0, u1, v1) in projections)
    if mm_per_px == 0:
        raise CadError("hlr_unavailable", "Hidden-line projections have no measurable extent")
    px_per_mm = 1.0 / mm_per_px

    canvas = qt_gui.QImage(_TILE_WIDTH * 2, _TILE_HEIGHT * 2, qt_gui.QImage.Format_ARGB32)
    canvas.fill(qt_gui.QColor(255, 255, 255))
    visible_pen = qt_gui.QPen(qt_gui.QColor(32, 32, 32))
    visible_pen.setWidthF(2.0)
    hidden_pen = qt_gui.QPen(qt_gui.QColor(128, 128, 128))
    hidden_pen.setWidthF(1.5)
    hidden_pen.setStyle(qt_core.Qt.DashLine)
    painter = qt_gui.QPainter(canvas)
    try:
        painter.setRenderHint(qt_gui.QPainter.Antialiasing)
        positions = ((0, 0), (_TILE_WIDTH, 0), (0, _TILE_HEIGHT))
        for view, (x, y), (hidden, visible, (u0, v0, u1, v1)) in zip(_HLR_VIEWS, positions, projections):
            painter.setPen(visible_pen)
            painter.drawText(x + 10, y + 20, view.upper())
            u_center, v_center = (u0 + u1) / 2.0, (v0 + v1) / 2.0
            x_center, y_center = x + _TILE_WIDTH / 2.0, y + (_TILE_HEIGHT + header) / 2.0
            for lines, pen in ((hidden, hidden_pen), (visible, visible_pen)):
                painter.setPen(pen)
                for line in lines:
                    painter.drawPolyline(qt_gui.QPolygonF([
                        qt_core.QPointF(x_center + (u - u_center) * px_per_mm, y_center - (v - v_center) * px_per_mm)
                        for u, v in line
                    ]))
            _draw_axis_triad(painter, qt_core, qt_gui, view, x + 42.0, y + _TILE_HEIGHT - 42.0)

        x, y = _TILE_WIDTH + margin, _TILE_HEIGHT + margin
        for i, (pen, label) in enumerate(((visible_pen, "Visible"), (hidden_pen, "Hidden"))):
            line_y = y + i * 24
            painter.setPen(pen)
            painter.drawLine(x, line_y, x + 42, line_y)
            painter.setPen(visible_pen)
            painter.drawText(x + 54, line_y + 4, label)
        dimensions = " × ".join(f"{size:g}" for size in sizes)
        painter.drawText(x, y + 64, f"{dimensions} mm (X × Y × Z)")
    finally:
        painter.end()
    return canvas


def _capture_tiles(
    active_view: Any, coin: Any, qt_core: Any, qt_gui: Any,
    directions: tuple[str, ...], frame: tuple[_Vec3, _Vec3] | None,
) -> dict[str, Any]:
    camera = active_view.getCamera()
    tiles: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="reagent_render_") as tmp_dir:
        try:
            active_view.stopAnimating()
            active_view.setCameraType("Orthographic")
            camera_node = active_view.getCameraNode()
            if frame is None:
                scene_graph = active_view.getSceneGraph()
                viewport = coin.SbViewportRegion(_TILE_WIDTH, _TILE_HEIGHT)
            for direction in directions:
                spec = VIEW_CAMERA_SPECS[direction]
                orientation = _camera_quaternion(spec["forward"], spec["up"])
                camera_node.orientation.setValue(coin.SbRotation(*orientation))
                if frame is None:
                    camera_node.viewAll(scene_graph, viewport)
                else:
                    _frame_camera(camera_node, coin, frame, spec["forward"], spec["up"])
                active_view.stopAnimating()
                _drain_events(qt_core)
                tile_path = os.path.join(tmp_dir, f"{direction}.png")
                active_view.saveImage(tile_path, _TILE_WIDTH, _TILE_HEIGHT, "White")
                image = qt_gui.QImage(tile_path)
                if image.isNull():
                    raise CadError("render_read_failed", f"Failed to read rendered frame for view {direction!r}")
                if image.format() != qt_gui.QImage.Format_ARGB32:
                    image = image.convertToFormat(qt_gui.QImage.Format_ARGB32)
                painter = qt_gui.QPainter(image)
                try:
                    _draw_axis_triad(painter, qt_core, qt_gui, direction, 42.0, _TILE_HEIGHT - 42.0)
                finally:
                    painter.end()
                tiles[direction] = image
        finally:
            active_view.setCamera(camera)
            _drain_events(qt_core)
    return tiles


def cad_render(
    session: SessionState,
    *,
    mode: str = "four_view",
    view: str = "isometric",
    frame_box: Any = None,
) -> dict[str, Any]:
    """Render orthographic screenshots or Target hidden-line views."""
    if mode == "paired":
        raise ProtocolError(
            "paired_requires_client",
            "Single host cannot stitch cross-process paired renders; client orchestrates separate Source/Target renders",
        )
    if mode == "single" and view == "four_view":
        raise ProtocolError("invalid_view", "'four_view' is not a single camera direction")

    if mode == "hlr":
        if session.binding.role != "target":
            raise ProtocolError("role_forbidden", "HLR projection is only supported on the target workspace")
        if frame_box is not None:
            raise ProtocolError("invalid_request", "frame_box is only supported for single or four_view rendering")
        shape, _ = select_primary_shape(session.document)
        if shape is None:
            raise CadError("no_target_solid", "Document has no valid solid for HLR projection")
        qt_core, qt_gui = _qt_modules()
        final = render_hlr_three_view(shape, qt_core=qt_core, qt_gui=qt_gui)
        directions = _HLR_VIEWS
    else:
        frame = validate_box(
            frame_box, field_name="frame_box", error_code="invalid_request", require_positive_span=True,
        ) if frame_box is not None else None
        gui, coin, qt_core, qt_gui = _render_modules()
        document_name = session.binding.document
        gui_doc = gui.getDocument(document_name)
        active_view = gui_doc.ActiveView if gui_doc is not None else None
        if active_view is None:
            raise CadError("no_active_view", f"Document {document_name!r} has no active FreeCAD GUI view")

        directions = (view,) if mode == "single" else _FOUR_VIEW_ORDER
        tiles = _capture_tiles(active_view, coin, qt_core, qt_gui, directions, frame)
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
