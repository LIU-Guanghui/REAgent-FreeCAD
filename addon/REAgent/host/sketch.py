"""Atomic constrained Sketch builder for FreeCAD 1.1."""

from __future__ import annotations

import math
import re
from typing import Any

from REAgent.errors import CadError, ProtocolError
from REAgent.host.properties import apply_properties, resolve_link_sub

_POINT_POS = {"point": 1, "start": 1, "end": 2, "center": 3}
_ORIGIN_PLANES = {"XY_Plane", "XZ_Plane", "YZ_Plane"}
_POINT_DIMS = {"DistanceX", "DistanceY"}
_RADIAL_DIMS = {"Diameter", "Radius"}
_DIMENSIONS = _POINT_DIMS | _RADIAL_DIMS | {"Distance", "Angle"}
_SINGLE_GEOM = {"Horizontal", "Vertical"}
_PAIR_GEOM = {"Equal", "Parallel", "Perpendicular", "Tangent"}
_PAIR_POINT_ALLOWED = _SINGLE_GEOM | {"Perpendicular", "Tangent"}
_EXTERNAL_SUBELEMENT = re.compile(r"(?:Edge|Vertex)[0-9]+")


def _req_dict(raw: Any, label: str, *, code: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProtocolError(code, f"{label} must be a JSON object, got {type(raw).__name__}")
    return raw


def _req_str(item: dict[str, Any], key: str, label: str, *, code: str) -> str:
    val = item.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ProtocolError(code, f"{label} missing non-empty string '{key}'")
    return val


def _req_float(val: Any, label: str, *, code: str, positive: bool = False) -> float:
    if type(val) is bool or not isinstance(val, (int, float)):
        raise ProtocolError(code, f"{label} must be numeric, got {val!r}")
    out = float(val)
    if not math.isfinite(out):
        raise ProtocolError(code, f"{label} must be finite, got {val!r}")
    if positive and out <= 0.0:
        raise ProtocolError(code, f"{label} must be > 0, got {val!r}")
    return out


def _parse_xy(raw: Any, label: str) -> tuple[float, float]:
    if not isinstance(raw, list) or len(raw) != 2:
        raise ProtocolError("invalid_sketch_geometry", f"{label} must be an [x, y] coordinate pair")
    return (
        _req_float(raw[0], f"{label}[0]", code="invalid_sketch_geometry"),
        _req_float(raw[1], f"{label}[1]", code="invalid_sketch_geometry"),
    )


def _req_xy(item: dict[str, Any], key: str, label: str) -> tuple[float, float]:
    return _parse_xy(item.get(key), f"{label}.{key}")


def _req_xy_list(raw: Any, label: str, *, min_len: int = 0) -> list[tuple[float, float]]:
    if not isinstance(raw, list) or len(raw) < min_len:
        raise ProtocolError(
            "invalid_sketch_geometry",
            f"{label} must be a list of at least {min_len} [x, y] coordinate pairs",
        )
    return [_parse_xy(point, f"{label}[{index}]") for index, point in enumerate(raw)]


def _resolve_support(doc: Any, body: Any, support: Any) -> tuple[Any, list[str]]:
    if isinstance(support, str) and support in _ORIGIN_PLANES:
        origin = body.Origin
        if origin is None:
            raise CadError("missing_origin", f"Body '{body.Name}' has no Origin")
        for feature in origin.OriginFeatures:
            if feature.Role == support or feature.Name.startswith(support):
                return feature, [""]
        raise CadError("missing_origin_plane", f"Origin plane {support!r} is unavailable on '{body.Name}'")
    resolved = resolve_link_sub(doc, support)
    if resolved is None:
        raise ProtocolError("invalid_sketch_support", f"Unsupported sketch support {support!r}")
    return resolved


def _to_bspline(item: dict[str, Any], Part: Any, App: Any) -> Any:
    poles = _req_xy_list(item.get("poles"), "bspline.poles", min_len=2)
    count = len(poles)
    periodic = item.get("periodic", False)
    if not isinstance(periodic, bool):
        raise ProtocolError("invalid_sketch_geometry", "bspline.periodic must be bool")
    degree = item.get("degree", min(3, count - 1))
    if type(degree) is not int:
        raise ProtocolError("invalid_sketch_geometry", "bspline.degree must be int")
    max_degree = count if periodic else count - 1
    if not 1 <= degree <= max_degree:
        raise ProtocolError("invalid_sketch_geometry", f"bspline.degree must be between 1 and {max_degree}, got {degree}")
    if ("knots" in item) != ("multiplicities" in item):
        raise ProtocolError("invalid_sketch_geometry", "bspline requires both knots and multiplicities, or neither")
    if "knots" in item:
        raw_knots = item["knots"]
        raw_mults = item["multiplicities"]
        if not isinstance(raw_knots, list) or not raw_knots or not isinstance(raw_mults, list) or not raw_mults:
            raise ProtocolError("invalid_sketch_geometry", "bspline.knots and bspline.multiplicities must be non-empty lists")
        knots = [_req_float(value, f"bspline.knots[{index}]", code="invalid_sketch_geometry") for index, value in enumerate(raw_knots)]
        mults = []
        for index, value in enumerate(raw_mults):
            if type(value) is not int or value <= 0:
                raise ProtocolError("invalid_sketch_geometry", f"bspline.multiplicities[{index}] must be a positive integer")
            mults.append(value)
    elif periodic:
        knots = [float(i) for i in range(count + 1)]
        mults = [1] * (count + 1)
    else:
        num_internal = count - degree - 1
        knots = [i / (num_internal + 1) for i in range(num_internal + 2)]
        mults = [degree + 1] + [1] * num_internal + [degree + 1]
    weights = None
    if "weights" in item:
        raw_weights = item["weights"]
        if not isinstance(raw_weights, list) or len(raw_weights) != count:
            raise ProtocolError("invalid_sketch_geometry", f"bspline.weights must be a list of {count} positive numbers")
        weights = [
            _req_float(value, f"bspline.weights[{index}]", code="invalid_sketch_geometry", positive=True)
            for index, value in enumerate(raw_weights)
        ]
    curve = Part.BSplineCurve()
    vectors = [App.Vector(x, y, 0.0) for x, y in poles]
    if weights is None:
        curve.buildFromPolesMultsKnots(vectors, mults, knots, periodic, degree)
    else:
        curve.buildFromPolesMultsKnots(vectors, mults, knots, periodic, degree, weights)
    return curve


def _to_part_geom(item: dict[str, Any], Part: Any, App: Any) -> Any:
    kind = item.get("kind")
    if kind == "point":
        x, y = _req_xy(item, "point", "point")
        return Part.Point(App.Vector(x, y, 0.0))
    if kind == "bspline":
        return _to_bspline(item, Part, App)
    if kind == "line":
        sx, sy = _req_xy(item, "start", "line")
        ex, ey = _req_xy(item, "end", "line")
        return Part.LineSegment(App.Vector(sx, sy, 0.0), App.Vector(ex, ey, 0.0))
    if kind in ("circle", "arc"):
        cx, cy = _req_xy(item, "center", kind)
        radius = _req_float(item.get("radius"), f"{kind}.radius", positive=True, code="invalid_sketch_geometry")
        curve = Part.Circle(App.Vector(cx, cy, 0.0), App.Vector(0, 0, 1), radius)
        if kind == "circle":
            return curve
        arc_type = Part.ArcOfCircle
    elif kind in ("ellipse", "ellipse_arc"):
        cx, cy = _req_xy(item, "center", kind)
        center = App.Vector(cx, cy, 0.0)
        angle = math.radians(_req_float(item.get("direction_deg"), f"{kind}.direction_deg", code="invalid_sketch_geometry"))
        major = _req_float(item.get("major_radius"), f"{kind}.major_radius", positive=True, code="invalid_sketch_geometry")
        minor = _req_float(item.get("minor_radius"), f"{kind}.minor_radius", positive=True, code="invalid_sketch_geometry")
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        curve = Part.Ellipse(
            center + App.Vector(major * cos_a, major * sin_a, 0.0),
            center + App.Vector(-minor * sin_a, minor * cos_a, 0.0),
            center,
        )
        if kind == "ellipse":
            return curve
        arc_type = Part.ArcOfEllipse
    else:
        raise ProtocolError("invalid_sketch_geometry", f"Unsupported sketch geometry kind {kind!r}")

    start = math.radians(_req_float(item.get("start_deg"), f"{kind}.start_deg", code="invalid_sketch_geometry"))
    end = math.radians(_req_float(item.get("end_deg"), f"{kind}.end_deg", code="invalid_sketch_geometry"))
    return arc_type(curve, start, end)


def _geom_idx(idx: dict[str, int], gid: str) -> int:
    index = idx.get(gid)
    if index is None:
        raise ProtocolError("unknown_geometry_id", f"Unknown sketch geometry ID {gid!r}", details={"known": sorted(idx)})
    return index


def _point_ref(idx: dict[str, int], ref: Any, field: str) -> tuple[int, int]:
    ref_obj = _req_dict(ref, field, code="invalid_constraint")
    pos = ref_obj.get("position")
    if not isinstance(pos, str) or pos not in _POINT_POS:
        raise ProtocolError("invalid_point_position", f"Invalid point position {pos!r}; expected point/start/end/center")
    gid = _req_str(ref_obj, "geometry_id", field, code="invalid_constraint")
    return _geom_idx(idx, gid), _POINT_POS[pos]


def _point_pair(idx: dict[str, int], item: dict[str, Any], first: str, second: str) -> tuple[int, ...]:
    return (*_point_ref(idx, item.get(first), first), *_point_ref(idx, item.get(second), second))


def _to_constraint(item: Any, idx: dict[str, int], Sketcher: Any) -> Any:
    cobj = _req_dict(item, "constraint", code="invalid_constraint")
    kind = _req_str(cobj, "kind", "constraint", code="invalid_constraint")

    def geometry_ref(key: str) -> int:
        return _geom_idx(idx, _req_str(cobj, key, kind, code="invalid_constraint"))

    if kind == "Coincident" or (kind in _PAIR_POINT_ALLOWED and ("first_point" in cobj or "second_point" in cobj)):
        return Sketcher.Constraint(kind, *_point_pair(idx, cobj, "first_point", "second_point"))
    if kind in _SINGLE_GEOM:
        return Sketcher.Constraint(kind, geometry_ref("geometry_id"))
    if kind in _DIMENSIONS:
        value = _req_float(cobj.get("value"), f"{kind}.value", code="invalid_constraint")
        if kind == "Angle":
            value = math.radians(value)
        if kind in _RADIAL_DIMS:
            if cobj.keys() - {"kind", "geometry_id", "value"}:
                raise ProtocolError("invalid_constraint", f"{kind} requires a single geometry_id and value")
            args = (geometry_ref("geometry_id"),)
        elif kind == "Angle" and ("first_geometry" in cobj or "second_geometry" in cobj):
            args = (geometry_ref("first_geometry"), geometry_ref("second_geometry"))
        elif "point1" in cobj or "point2" in cobj:
            args = _point_pair(idx, cobj, "point1", "point2")
        elif kind in _POINT_DIMS:
            args = _point_ref(idx, cobj.get("point"), f"{kind}.point")
        else:
            args = (geometry_ref("geometry_id"),)
        return Sketcher.Constraint(kind, *args, value)
    if kind in _PAIR_GEOM:
        return Sketcher.Constraint(kind, geometry_ref("first_geometry"), geometry_ref("second_geometry"))
    if kind == "PointOnObject":
        return Sketcher.Constraint(kind, *_point_ref(idx, cobj.get("point"), "point"), geometry_ref("geometry_id"))
    if kind == "Symmetric":
        sym = (
            _point_ref(idx, cobj.get("symmetry_point"), "symmetry_point")
            if "symmetry_point" in cobj
            else (geometry_ref("symmetry_geometry"),)
        )
        return Sketcher.Constraint(kind, *_point_pair(idx, cobj, "first_point", "second_point"), *sym)
    raise ProtocolError("unsupported_constraint", f"Unsupported sketch constraint kind {kind!r}")


def sketch_diagnostics(sketch: Any) -> dict[str, Any]:
    """Read native solver diagnostics without triggering a solve."""
    return {
        "dof": int(sketch.DoF),
        "fully_constrained": sketch.FullyConstrained,
        "conflicting_constraints": [int(i) - 1 for i in sketch.ConflictingConstraints if int(i) >= 1],
        "redundant_constraints": [int(i) - 1 for i in sketch.RedundantConstraints if int(i) >= 1],
    }


def build_sketch(
    doc: Any,
    body: Any,
    name: str,
    *,
    support: Any = None,
    geometry: list[dict[str, Any]],
    constraints: list[dict[str, Any]],
    external_geometry: list[Any] | None,
    replace: bool = False,
    attachment_offset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create, or redefine in place, a constrained sketch attached to an Origin plane or face."""
    import FreeCAD as App
    import Part
    import Sketcher

    existing = doc.getObject(name)
    if existing is not None:
        if not replace:
            raise CadError("object_exists", f"Object {name!r} already exists; pass replace=True to redefine a sketch in place")
        if existing.TypeId != "Sketcher::SketchObject":
            raise CadError("invalid_sketch_target", f"Cannot replace {name!r}: expected Sketcher::SketchObject, got {existing.TypeId}")
        sketch = existing
        if body is None:
            body = next((obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body" and sketch in obj.Group), None)
        sketch.deleteAllConstraints()
        sketch.deleteAllGeometry()
        ext_count = sum(len(subs) for _, subs in sketch.ExternalGeometry)
        for index in range(ext_count - 1, -1, -1):
            sketch.delExternal(index)
        resolved = _resolve_support(doc, body, support) if support is not None else None
    else:
        if support is None:
            raise ProtocolError("invalid_tool_args", f"Missing required parameter 'support' when creating new sketch {name!r}")
        resolved = _resolve_support(doc, body, support)
        sketch = body.newObject("Sketcher::SketchObject", name)
    if resolved is not None:
        sketch.AttachmentSupport = [resolved]
        sketch.MapMode = "FlatFace"
    if attachment_offset is not None:
        apply_properties(doc, sketch, {"AttachmentOffset": attachment_offset})

    indices: dict[str, int] = {"X_Axis": -1, "Y_Axis": -2}
    for index, raw in enumerate(external_geometry or (), start=3):
        ext = _req_dict(raw, "external geometry item", code="invalid_external_geometry")
        eid = _req_str(ext, "id", "external geometry item", code="invalid_external_geometry")
        if eid in indices:
            raise ProtocolError("duplicate_geometry_id", f"Duplicate sketch geometry ID {eid!r}")
        target, subs = resolve_link_sub(doc, ext)
        if len(subs) != 1 or not _EXTERNAL_SUBELEMENT.fullmatch(subs[0]):
            raise ProtocolError("invalid_external_geometry", "External geometry must target one EdgeN or VertexN")
        sketch.addExternal(target.Name, subs[0])
        indices[eid] = -index

    for item in geometry:
        gobj = _req_dict(item, "geometry item", code="invalid_sketch_geometry")
        gid = _req_str(gobj, "id", "geometry item", code="invalid_sketch_geometry")
        if gid in indices:
            raise ProtocolError("duplicate_geometry_id", f"Duplicate sketch geometry ID {gid!r}")
        construction = gobj.get("construction", gobj.get("kind") == "point")
        if not isinstance(construction, bool):
            raise ProtocolError("invalid_sketch_geometry", f"Geometry '{gid}' field 'construction' must be bool")
        indices[gid] = sketch.addGeometry(_to_part_geom(gobj, Part, App), construction)

    for item in constraints:
        sketch.addConstraint(_to_constraint(item, indices, Sketcher))

    solve_status = sketch.solve()
    diagnostics = sketch_diagnostics(sketch)
    return {
        "name": sketch.Name,
        "body": body.Name if body is not None else None,
        "solve_status": solve_status,
        **diagnostics,
        "geometry_count": len(geometry),
        "constraint_count": len(constraints),
    }


def _constraint_meta(sketch: Any, index: int, con: Any, expr_keys: set[str]) -> dict[str, Any]:
    name = con.Name
    indexed_path = f"Constraints[{index}]"
    named_path = f"Constraints.{name}"
    is_dim = con.Type in _DIMENSIONS
    expr_driven = any(
        key == indexed_path or key.startswith(f"{indexed_path}.")
        or (name and (key == named_path or key.startswith(f"{named_path}.")))
        for key in expr_keys
    )
    return {
        "type": con.Type,
        "name": name,
        "is_dim": is_dim,
        "driving": sketch.getDriving(index) if is_dim else False,
        "active": sketch.getActive(index),
        "expr_driven": expr_driven,
    }


def inspect_sketch_constraints(sketch: Any) -> list[dict[str, Any]]:
    """Return the index-addressed constraint table for sketch inspection."""
    expr_keys = {path for path, _ in sketch.ExpressionEngine}
    rows: list[dict[str, Any]] = []
    for index, con in enumerate(sketch.Constraints):
        meta = _constraint_meta(sketch, index, con, expr_keys)
        row = {"index": index, "type": meta["type"], "active": meta["active"]}
        if meta["name"]:
            row["name"] = meta["name"]
        if meta["is_dim"]:
            row["driving"] = meta["driving"]
            row["value"] = round(math.degrees(con.Value) if meta["type"] == "Angle" else con.Value, 6)
        if meta["expr_driven"]:
            row["expression_driven"] = True
        rows.append(row)
    return rows


def update_sketch_constraints(sketch: Any, body: Any, updates: list[dict[str, Any]]) -> dict[str, Any]:
    """Update driving dimensions in place and return the native solve status."""
    constraints = sketch.Constraints
    expr_keys = {path for path, _ in sketch.ExpressionEngine}
    updated_indices: list[int] = []
    for item in updates:
        index = item["index"]
        if not 0 <= index < len(constraints):
            raise CadError("constraint_index_out_of_range", f"Constraint index {index} out of range (0..{len(constraints) - 1})")
        meta = _constraint_meta(sketch, index, constraints[index], expr_keys)
        if not meta["is_dim"]:
            raise CadError("non_dimensional_constraint", f"Constraint {index} ({meta['type']}) has no editable dimensional datum")
        if not meta["active"]:
            raise CadError("inactive_constraint", f"Constraint {index} ({meta['type']}) is deactivated")
        if not meta["driving"]:
            raise CadError("readonly_constraint", f"Constraint {index} ({meta['type']}) is non-driving reference")
        if meta["expr_driven"]:
            raise CadError("expression_driven_constraint", f"Constraint {index} is driven by an expression")
        value = _req_float(item.get("value"), f"update_constraints[{index}].value", code="invalid_tool_args")
        sketch.setDatum(index, math.radians(value) if meta["type"] == "Angle" else value)
        updated_indices.append(index)

    solve_status = sketch.solve()
    diagnostics = sketch_diagnostics(sketch)
    return {
        "name": sketch.Name,
        "body": body.Name if body is not None else None,
        "updated_indices": updated_indices,
        "solve_status": solve_status,
        **diagnostics,
        "constraint_count": len(constraints),
    }
