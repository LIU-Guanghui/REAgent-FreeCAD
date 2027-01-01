"""Read-only Target health checks and deterministic STEP/STL comparison."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate, product
from math import ceil, dist, floor, hypot, inf, prod, sqrt
import os
from typing import Any, Callable, Iterator, Sequence

from REAgent.errors import ProtocolError
from REAgent.host.primitives import SessionState, _has_error
from REAgent.host.properties import _bbox_summary, select_primary_shape, shape_tight_bbox
from REAgent.host.workspace import load_step_shape, load_stl_mesh

_Point = tuple[float, float, float]
_Triangle = tuple[_Point, _Point, _Point]
_Cell = tuple[int, int, int]
_Distances = list[tuple[_Point, float]]
_SAMPLE_COUNT = 700
_STATUSES = ("pass", "warn", "needs_review", "fail")
_STEP_CUT_MAX_FACES = 400
_STEP_SHAPE_CACHE: tuple[tuple[str, int, int], Any] | None = None


def _point(vector: Any) -> _Point:
    return vector.x, vector.y, vector.z


def _subtract(a: Sequence[float], b: Sequence[float]) -> _Point:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _dot(a: _Point, b: _Point) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: _Point, b: _Point) -> _Point:
    ax, ay, az = a
    bx, by, bz = b
    return ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx


def _weighted_center(parts: Sequence[tuple[float, _Point]]) -> list[float] | None:
    if not parts:
        return None
    if len(parts) == 1:
        return list(parts[0][1])
    volume = sum(weight for weight, _ in parts)
    return [sum(weight * point[axis] for weight, point in parts) / volume for axis in range(3)]


def _health(doc: Any, info: dict[str, Any]) -> dict[str, Any]:
    nonempty = {body.Name for body in info["nonempty_bodies"]}
    bodies = []
    for body in info["bodies"]:
        shape = body.Shape
        has_shape = not shape.isNull()
        bodies.append({
            "name": body.Name,
            "tip": body.Tip.Name if body.Tip is not None else None,
            "feature_count": sum(member.TypeId != "App::Origin" for member in body.Group),
            "solid_count": len(shape.Solids) if has_shape else 0,
            "volume_mm3": shape.Volume if has_shape else 0.0,
            "empty": body.Name not in nonempty,
        })
    non_body_solids = [
        {"name": obj.Name, "type": obj.TypeId, "solid_count": len(obj.Shape.Solids), "volume_mm3": obj.Shape.Volume}
        for obj in info["non_body_solids"]
    ]
    errors = [
        {"name": obj.Name, "type": obj.TypeId, "state": list(obj.State), "status_string": getattr(obj, "StatusString", "")}
        for obj in doc.Objects if _has_error(obj)
    ]
    error_names = {obj["name"] for obj in errors}
    sketches = [
        {
            "name": sketch.Name,
            "fully_constrained": bool(sketch.FullyConstrained),
            "constraint_count": len(sketch.Constraints),
            "geometry_count": len(sketch.Geometry),
            "has_error": sketch.Name in error_names,
            "dof": int(sketch.DoF),
        }
        for sketch in doc.Objects if sketch.TypeId == "Sketcher::SketchObject"
    ]
    return {
        "bodies": bodies,
        "non_body_solids": non_body_solids,
        "error_objects": errors,
        "sketches": sketches,
        "parametric_editable": not non_body_solids and any(not body["empty"] and body["feature_count"] for body in bodies),
    }


def _validity_error(shape: Any) -> str | None:
    try:
        diagnostic = shape.check(True)
    except Exception as exc:
        diagnostic = str(exc)
    return next((line.strip() for line in str(diagnostic or "").splitlines() if line.strip()), None)


def _target_geometry(shape: Any) -> dict[str, Any]:
    is_valid = bool(shape.isValid())
    solids, shells = shape.Solids, shape.Shells
    open_shell_count = sum(not shell.isClosed() for shell in shells)
    centers = []
    for solid in solids:
        volume = solid.Volume
        if volume > 0:
            centers.append((volume, _point(solid.CenterOfMass)))
    return {
        "is_valid": is_valid,
        "validity_error": None if is_valid else _validity_error(shape),
        "solid_count": len(solids),
        "shell_count": len(shells),
        "closed_shells": open_shell_count == 0,
        "open_shell_count": open_shell_count,
        "face_count": len(shape.Faces),
        "edge_count": len(shape.Edges),
        "vertex_count": len(shape.Vertexes),
        "bbox": shape_tight_bbox(shape),
        "volume_mm3": shape.Volume,
        "area_mm2": shape.Area,
        "center_of_mass": _weighted_center(centers),
    }


def _triangles(points: Sequence[Any], facets: Sequence[Sequence[int]]) -> list[_Triangle]:
    vertices = [_point(point) for point in points]
    return [(vertices[a], vertices[b], vertices[c]) for a, b, c in facets]


def _surface_samples(triangles: list[_Triangle]) -> list[_Point]:
    areas = list(accumulate(hypot(*_cross(_subtract(b, a), _subtract(c, a))) / 2 for a, b, c in triangles))
    if not areas or areas[-1] == 0:
        return []
    area_step = areas[-1] / _SAMPLE_COUNT
    step_u, step_v = sqrt(2), sqrt(3)
    samples = []
    for index in range(_SAMPLE_COUNT):
        position = index + 0.5
        a, b, c = triangles[bisect_right(areas, area_step * position)]
        # Independent rotations spread the area strata within each chosen triangle.
        u, v = sqrt((position * step_u) % 1.0), (position * step_v) % 1.0
        samples.append(tuple(ax * (1 - u) + bx * u * (1 - v) + cx * u * v for ax, bx, cx in zip(a, b, c)))
    return samples


def _brep_samples(shape: Any, tol_mm: float) -> list[_Point]:
    # Tessellation can cache triangles on the topology. Give it a private copy.
    samples = _surface_samples(_triangles(*shape.copy().tessellate(tol_mm / 4)))
    if not samples:
        raise ValueError("B-Rep tessellation contains no usable faces")
    return samples


def _boundary_distance(faces: Sequence[Any]) -> Callable[[_Point], float]:
    import FreeCAD as App
    import Part

    boundary = Part.makeCompound(faces)

    def distance(point: _Point) -> float:
        return boundary.distToShape(Part.Vertex(App.Vector(*point)))[0]

    return distance


def _segment_distance_sq(offset: _Point, edge: _Point) -> float:
    length_sq = _dot(edge, edge)
    if length_sq == 0:
        return _dot(offset, offset)
    fraction = min(1.0, max(0.0, _dot(offset, edge) / length_sq))
    delta = tuple(value - fraction * axis for value, axis in zip(offset, edge))
    return _dot(delta, delta)


def _triangle_distance_sq(point: _Point, triangle: _Triangle) -> float:
    a, b, c = triangle
    ab, ac, ap = _subtract(b, a), _subtract(c, a), _subtract(point, a)
    normal = _cross(ab, ac)
    normal_sq = _dot(normal, normal)
    if normal_sq:
        # These barycentric numerators test the orthogonal projection onto the face.
        u = _dot(_cross(ap, ac), normal)
        v = _dot(_cross(ab, ap), normal)
        if u >= 0 and v >= 0 and u + v <= normal_sq:
            return _dot(ap, normal) ** 2 / normal_sq
    return min(
        _segment_distance_sq(ap, ab),
        _segment_distance_sq(ap, ac),
        _segment_distance_sq(_subtract(point, b), _subtract(c, b)),
    )


class _TriangleGrid:
    """Index facet AABBs on a uniform grid and measure exact surface distances."""

    def __init__(self, triangles: list[_Triangle]) -> None:
        self._triangles = triangles
        vertices = [point for triangle in triangles for point in triangle]
        self._origin = tuple(min(point[axis] for point in vertices) for axis in range(3))
        span = tuple(max(point[axis] for point in vertices) - origin for axis, origin in enumerate(self._origin))
        self._step = (max(span) or 1.0) / ceil(len(triangles) ** (1 / 3))
        self._last = tuple(floor(axis / self._step) for axis in span)
        self._cells: dict[_Cell, list[int]] = {}
        self._overflow: list[int] = []
        for index, triangle in enumerate(triangles):
            ranges = [
                range(floor((min(axis) - origin) / self._step), floor((max(axis) - origin) / self._step) + 1)
                for axis, origin in zip(zip(*triangle), self._origin)
            ]
            if prod(map(len, ranges)) > 64:
                self._overflow.append(index)
            else:
                for cell in product(*ranges):
                    self._cells.setdefault(cell, []).append(index)

    def _ring(self, center: _Cell, radius: int) -> Iterator[_Cell]:
        if radius == 0:
            yield center
            return
        ranges = [range(max(0, c - radius), min(end, c + radius) + 1) for c, end in zip(center, self._last)]
        for axis, (c, end) in enumerate(zip(center, self._last)):
            for plane in (c - radius, c + radius):
                if plane in ranges[axis]:
                    slab = ranges.copy()
                    slab[axis] = range(plane, plane + 1)
                    yield from product(*slab)
            # Subsequent axes can exclude the two planes already visited on this axis.
            ranges[axis] = range(max(0, c - radius + 1), min(end, c + radius - 1) + 1)

    def _unvisited_bound_sq(self, local: _Point, center: _Cell, radius: int, outside_sq: _Point) -> float:
        # The unvisited cells lie in up to six slabs. Bound each by its nearest plane
        # and the grid's bounds in the other two dimensions.
        lower_bound = inf
        for axis, (coord, cell, last) in enumerate(zip(local, center, self._last)):
            left, right = cell - radius, cell + radius + 1
            gap = min(
                coord - left * self._step if left > 0 else inf,
                right * self._step - coord if right <= last else inf,
            )
            plane_bound = max(0.0, gap) ** 2 + outside_sq[(axis + 1) % 3] + outside_sq[(axis + 2) % 3]
            lower_bound = min(lower_bound, plane_bound)
        return lower_bound

    def distance(self, point: _Point) -> float:
        local = _subtract(point, self._origin)
        center = tuple(min(end, max(0, floor(axis / self._step))) for axis, end in zip(local, self._last))
        outside_sq = tuple(max(0.0, -axis, axis - (end + 1) * self._step) ** 2 for axis, end in zip(local, self._last))
        best = min((_triangle_distance_sq(point, self._triangles[index]) for index in self._overflow), default=inf)
        seen: set[int] = set()
        last_radius = max(max(c, end - c) for c, end in zip(center, self._last))
        for radius in range(last_radius + 1):
            for cell in self._ring(center, radius):
                for index in self._cells.get(cell, ()):
                    if index not in seen:
                        seen.add(index)
                        best = min(best, _triangle_distance_sq(point, self._triangles[index]))
            if self._unvisited_bound_sq(local, center, radius, outside_sq) > best:
                break
        return sqrt(best)


def _measure(points: list[_Point], distance: Callable[[_Point], float]) -> _Distances:
    return [(point, distance(point)) for point in points]


def _p95(sorted_distances: list[float]) -> float:
    return sorted_distances[ceil(0.95 * len(sorted_distances)) - 1]


def _direction_stats(readings: _Distances, tol_mm: float) -> dict[str, Any]:
    distances = sorted(distance for _, distance in readings)
    count = len(distances)
    return {
        "sample_count": count,
        "mean_mm": sum(distances) / count,
        "p95_mm": _p95(distances),
        "max_mm": distances[-1],
        "within_tol_ratio": bisect_right(distances, tol_mm) / count,
    }


def _set_distance_metrics(comparison: dict[str, Any], forward: _Distances, reverse: _Distances) -> None:
    source_to_target = _direction_stats(forward, comparison["tol_mm"])
    target_to_source = _direction_stats(reverse, comparison["tol_mm"])
    comparison.update(
        source_to_target=source_to_target,
        target_to_source=target_to_source,
        worst_p95_mm=max(source_to_target["p95_mm"], target_to_source["p95_mm"]),
        worst_within_tol_ratio=min(source_to_target["within_tol_ratio"], target_to_source["within_tol_ratio"]),
    )


def _hotspots(forward: _Distances, reverse: _Distances, separation: float) -> list[dict[str, Any]]:
    candidates = [
        (point, distance, direction)
        for direction, readings in (("source_to_target", forward), ("target_to_source", reverse))
        for point, distance in readings
    ]
    hotspots = []
    for point, distance, direction in sorted(candidates, key=lambda row: row[1], reverse=True):
        if all(dist(point, hotspot["point"]) > separation for hotspot in hotspots):
            hotspots.append({"point": list(point), "distance_mm": distance, "direction": direction})
            if len(hotspots) == 5:
                break
    return hotspots


def _comparison_bbox(source_bbox: dict[str, Any], target_bbox: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_bbox": source_bbox,
        "bbox_size_diff_mm": [abs(delta) for delta in _subtract(source_bbox["size_mm"], target_bbox["size_mm"])],
        "bbox_min_diff_mm": [round(t - s, 4) or 0.0 for s, t in zip(source_bbox["min"], target_bbox["min"])],
        "bbox_max_diff_mm": [round(t - s, 4) or 0.0 for s, t in zip(source_bbox["max"], target_bbox["max"])],
    }


def _volume_diff_pct(source: float, target: float) -> float | None:
    return 100.0 * abs(target - source) / source if source > 0 else None


@dataclass(slots=True)
class _StepCuts:
    iou: float
    missing: Any
    extra: Any
    missing_volume: float
    extra_volume: float


def _step_cuts(source: Any, target: Any, source_volume: float, target_volume: float) -> _StepCuts:
    missing, extra = source.cut(target), target.cut(source)
    missing_volume = 0.0 if missing.isNull() else missing.Volume
    extra_volume = 0.0 if extra.isNull() else extra.Volume
    volume_scale = max(source_volume, target_volume)
    tol_v = max(1e-6, 1e-4 * volume_scale)
    balance_tol = max(1e-4, 1e-3 * volume_scale)
    inter_source, inter_target = source_volume - missing_volume, target_volume - extra_volume
    if (
        min(missing_volume, extra_volume, inter_source, inter_target) < -tol_v
        or abs(inter_source - inter_target) > balance_tol
    ):
        raise ValueError("STEP boolean cut volumes are unbalanced")
    smaller_volume = min(source_volume, target_volume)
    intersection = (inter_source + inter_target) / 2
    if intersection <= tol_v:
        raise ValueError("STEP boolean cuts share no volume")
    if smaller_volume <= 0 or intersection > smaller_volume + tol_v:
        raise ValueError("STEP boolean intersection is outside the solid volume bounds")
    common_volume = min(max(intersection, 0.0), smaller_volume)
    iou = common_volume / (source_volume + target_volume - common_volume)
    return _StepCuts(iou, missing, extra, missing_volume, extra_volume)


def _residual_regions(shape: Any, threshold: float) -> list[dict[str, Any]]:
    if shape.isNull():
        return []
    volumes = [(solid.Volume, solid) for solid in shape.Solids]
    ranked = sorted((item for item in volumes if item[0] >= threshold), key=lambda item: item[0], reverse=True)
    return [
        {"volume_mm3": volume, "center": list(_point(solid.CenterOfMass)), "bbox": shape_tight_bbox(solid)}
        for volume, solid in ranked[:5]
    ]


def _cached_step_shape(source_path: str) -> Any:
    global _STEP_SHAPE_CACHE
    absolute = os.path.abspath(source_path)
    stat = os.stat(absolute)
    key = (absolute, stat.st_mtime_ns, stat.st_size)
    if _STEP_SHAPE_CACHE is None or _STEP_SHAPE_CACHE[0] != key:
        _STEP_SHAPE_CACHE = key, load_step_shape(source_path)
    return _STEP_SHAPE_CACHE[1]


def _compare_step_surface_sampling(
    source: Any,
    shape: Any,
    source_bbox: dict[str, Any],
    target: dict[str, Any],
    comparison: dict[str, Any],
    *,
    fallback_reason: str,
) -> str:
    diagonal = hypot(*source_bbox["size_mm"])
    tol_mm = max(0.1, 0.005 * diagonal)
    try:
        source_triangles = _triangles(*source.copy().tessellate(tol_mm / 4))
        target_triangles = _triangles(*shape.copy().tessellate(tol_mm / 4))
        source_samples = _surface_samples(source_triangles)
        target_samples = _surface_samples(target_triangles)
    except Exception:
        source_samples = target_samples = []
    if not source_samples or not target_samples:
        comparison.update(
            method="none", skipped_reason="surface_sampling_failed", fallback_reason=fallback_reason,
        )
        return "needs_review"

    source_grid = _TriangleGrid(source_triangles)
    target_grid = _TriangleGrid(target_triangles)
    forward = _measure(source_samples, target_grid.distance)
    reverse = _measure(target_samples, source_grid.distance)
    comparison.update(method="surface_sampling", tol_mm=tol_mm, fallback_reason=fallback_reason)
    _set_distance_metrics(comparison, forward, reverse)
    comparison["hotspots"] = _hotspots(forward, reverse, tol_mm)

    volume_diff = comparison.get("volume_diff_pct")
    if comparison["worst_p95_mm"] > 2.5 * tol_mm or (volume_diff is not None and volume_diff > 5.0):
        return "fail"
    if (
        comparison["worst_p95_mm"] <= tol_mm
        and comparison["worst_within_tol_ratio"] >= 0.95
        and (volume_diff is None or volume_diff <= 1.0)
        and max(comparison["bbox_size_diff_mm"]) <= max(0.2, 0.005 * diagonal)
    ):
        return "pass"
    return "warn"


def _compare_step(source_path: str, shape: Any, target: dict[str, Any], comparison: dict[str, Any]) -> str:
    source = _cached_step_shape(source_path)
    source_bbox = shape_tight_bbox(source)
    source_volume, target_volume = source.Volume, target["volume_mm3"]
    source_faces, target_faces = len(source.Faces), len(shape.Faces)
    comparison.update(
        _comparison_bbox(source_bbox, target["bbox"]),
        source_faces=source_faces, target_faces=target_faces,
        source_volume_mm3=source_volume, target_volume_mm3=target_volume,
    )
    if (volume_diff := _volume_diff_pct(source_volume, target_volume)) is not None:
        comparison["volume_diff_pct"] = volume_diff
    if source_faces + target_faces > _STEP_CUT_MAX_FACES:
        return _compare_step_surface_sampling(
            source, shape, source_bbox, target, comparison, fallback_reason="high_face_count",
        )
    try:
        cuts = _step_cuts(source, shape, source_volume, target_volume)
    except Exception as exc:
        reason = str(exc).strip()[:160] or type(exc).__name__
        return _compare_step_surface_sampling(
            source, shape, source_bbox, target, comparison, fallback_reason=f"boolean_cut_failed: {reason}",
        )

    threshold = max(1e-3, 1e-4 * source_volume)
    comparison.update(
        method="boolean_cut",
        iou=cuts.iou,
        missing_volume_mm3=cuts.missing_volume,
        extra_volume_mm3=cuts.extra_volume,
        missing_regions=_residual_regions(cuts.missing, threshold),
        extra_regions=_residual_regions(cuts.extra, threshold),
    )
    if cuts.iou < 0.95:
        return "fail"
    diagonal = hypot(*source_bbox["size_mm"])
    if cuts.iou >= 0.99 and max(comparison["bbox_size_diff_mm"]) <= max(0.2, 0.005 * diagonal):
        return "pass"
    return "warn"


def _brep_valid(target: dict[str, Any]) -> bool:
    return target["is_valid"] and target["closed_shells"]


def _compare_stl(source_path: str, shape: Any, target: dict[str, Any], comparison: dict[str, Any]) -> tuple[str, bool]:
    mesh = load_stl_mesh(source_path)
    watertight = bool(mesh.isSolid())
    bbox = mesh.BoundBox
    source_bbox = _bbox_summary(bbox)
    tol_mm = max(0.1, 0.005 * hypot(*source_bbox["size_mm"]))
    triangles = _triangles(*mesh.Topology)
    source_samples = _surface_samples(triangles)
    if not source_samples:
        comparison["skipped_reason"] = "invalid_source_geometry"
        return "fail", watertight

    faces = shape.Faces
    try:
        if not faces or (not _brep_valid(target) and not any(face.isValid() for face in faces)):
            raise ValueError("Target has no usable boundary faces")
        target_samples = _brep_samples(shape, tol_mm)
        forward = _measure(source_samples, _boundary_distance(faces))
    except Exception:
        comparison["skipped_reason"] = "invalid_target_brep"
        return "fail", watertight

    reverse = _measure(target_samples, _TriangleGrid(triangles).distance)
    comparison.update(
        _comparison_bbox(source_bbox, target["bbox"]),
        method="mesh_surface_sampling", tol_mm=tol_mm, mesh_facets=mesh.CountFacets,
        mesh_area_mm2=mesh.Area, mesh_watertight=watertight, hotspots=_hotspots(forward, reverse, tol_mm),
    )
    if watertight:
        volume = mesh.Volume
        comparison["mesh_volume_mm3"] = volume
        if (volume_diff := _volume_diff_pct(volume, target["volume_mm3"])) is not None:
            comparison["volume_diff_pct"] = volume_diff
    _set_distance_metrics(comparison, forward, reverse)
    if comparison["worst_p95_mm"] > 2.5 * tol_mm:
        return "fail", watertight
    if watertight and comparison["worst_p95_mm"] <= tol_mm and comparison["worst_within_tol_ratio"] >= 0.95:
        return "pass", watertight
    return "warn", watertight


def _check(check_id: str, status: str, summary: str, **details: Any) -> dict[str, Any]:
    return {"id": check_id, "status": status, "summary": summary, "details": details}


def _source_comparison(
    workflow: str | None,
    source_path: str | None,
    shape: Any,
    target: dict[str, Any] | None,
    checks: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if workflow not in ("stp2cad", "stl2cad"):
        return None
    comparison = {"workflow": workflow, "method": "none"}
    if not source_path or not os.path.isfile(source_path):
        reason = "source_file_missing" if source_path else "missing_source_path"
        checks.append(_check("source_reference", "needs_review", f"Source reference unavailable ({reason})", reason=reason))
        return {**comparison, "skipped_reason": reason}
    if target is None:
        return {**comparison, "skipped_reason": "no_target_solid"}

    if workflow == "stp2cad":
        status = "fail"
        if _brep_valid(target):
            status = _compare_step(source_path, shape, target, comparison)
        else:
            comparison["skipped_reason"] = "invalid_target_brep"
        checks.append(_check("geometry_match", status, f"STEP geometry match: {status}", method=comparison["method"],
                             iou=comparison.get("iou"), worst_p95_mm=comparison.get("worst_p95_mm"),
                             fallback_reason=comparison.get("fallback_reason"), reason=comparison.get("skipped_reason")))
    else:
        status, watertight = _compare_stl(source_path, shape, target, comparison)
        checks.append(_check("mesh_deviation", status, f"STL surface deviation: {status}", method=comparison["method"],
                             worst_p95_mm=comparison.get("worst_p95_mm"), reason=comparison.get("skipped_reason")))
        checks.append(_check("mesh_watertight", "pass" if watertight else "needs_review",
                             "Source mesh is watertight" if watertight else "Source mesh is not watertight"))
    return comparison


def cad_verify(
    session: SessionState, *, workflow: str | None = None, source_path: str | None = None,
) -> dict[str, Any]:
    """Report health and geometry from the bound Target document and Source file."""
    for key, value in (("workflow", workflow), ("source_path", source_path)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ProtocolError("invalid_request", f"{key} must be a non-empty string or null")

    shape, info = select_primary_shape(session.document)
    health = _health(session.document, info)
    target = _target_geometry(shape) if shape is not None else None
    errors = [obj["name"] for obj in health["error_objects"]]
    underconstrained = [sketch["name"] for sketch in health["sketches"] if not sketch["fully_constrained"]]
    feature_warnings = info["warnings"]
    tree_ok = health["parametric_editable"] and not feature_warnings
    brep_ok = target is not None and _brep_valid(target)
    checks = [
        _check("target_solid", "pass" if shape is not None else "fail",
               "Target has final solids" if shape is not None else "Target has no final solid"),
        _check("document_errors", "fail" if errors else "pass",
               "Document contains error objects" if errors else "No document objects report errors", objects=errors),
        _check("brep_validity", "pass" if brep_ok else "fail",
               "Target B-Rep is valid with closed shells" if brep_ok else "Target lacks a valid closed B-Rep",
               open_shell_count=target["open_shell_count"] if target is not None else None,
               validity_error=target["validity_error"] if target is not None else None),
        _check("feature_tree", "pass" if tree_ok else "warn",
               "Target has an editable feature tree" if tree_ok else "Review Target feature tree",
               parametric_editable=health["parametric_editable"], warnings=feature_warnings),
        _check("sketch_constraints", "warn" if underconstrained else "pass",
               "Some sketches are underconstrained" if underconstrained else "No underconstrained sketches",
               sketches=underconstrained,
               sketch_dofs={sketch["name"]: sketch["dof"] for sketch in health["sketches"] if not sketch["fully_constrained"]}),
    ]
    comparison = _source_comparison(workflow, source_path, shape, target, checks)
    return {
        "workflow": workflow,
        "cad_rev": session.current_rev(),
        "status": max((row["status"] for row in checks), key=_STATUSES.index),
        "checks": checks,
        "health": health,
        "target": target,
        "comparison": comparison,
        "warnings": [{"code": row["id"], "message": row["summary"]} for row in checks if row["status"] in ("warn", "needs_review")],
    }
