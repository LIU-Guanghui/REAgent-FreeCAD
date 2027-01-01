"""Native FreeCAD property reflection, symmetric JSON codecs, and geometry summaries."""

from __future__ import annotations

from collections import Counter
import math
from typing import Any

from REAgent.errors import CadError, ProtocolError
from REAgent.tools import normalize_str_list

_STATIC_READONLY_FLAGS = frozenset({"Immutable", "Output"})
_INTERNAL_PROPS = frozenset({"Shape", "Proxy", "ExpressionEngine", "Tip", "Origin", "Visibility", "Label2", "PlacementList"})
_INTS = frozenset({"App::PropertyInteger", "App::PropertyIntegerConstraint"})
_FLOATS = frozenset({
    "App::PropertyFloat",
    "App::PropertyFloatConstraint",
    "App::PropertyLength",
    "App::PropertyDistance",
    "App::PropertyAngle",
    "App::PropertyQuantity",
    "App::PropertyQuantityConstraint",
    "App::PropertyArea",
    "App::PropertyVolume",
})
_VECTORS = frozenset({"App::PropertyVector", "App::PropertyDirection"})
_SUPPORTED_TYPES = _INTS | _FLOATS | _VECTORS | {
    "App::PropertyBool",
    "App::PropertyString",
    "App::PropertyEnumeration",
    "App::PropertyPlacement",
    "App::PropertyLink",
    "App::PropertyLinkList",
    "App::PropertyLinkSub",
    "App::PropertyLinkSubList",
    "App::PropertyStringList",
}


def _vec_exact(vector: Any) -> list[float]:
    return [vector.x, vector.y, vector.z]


def _vec(vector: Any) -> list[float]:
    return [round(component, 6) for component in _vec_exact(vector)]


def _is_statically_writable(obj: Any, prop: str, ptype: str) -> bool:
    if ptype not in _SUPPORTED_TYPES or prop in _INTERNAL_PROPS:
        return False
    if prop == "Group" and obj.TypeId != "PartDesign::Boolean":
        return False
    if not _STATIC_READONLY_FLAGS.isdisjoint(obj.getPropertyStatus(prop)):
        return False
    return not any(path == prop or path.startswith(f"{prop}.") for path, _ in obj.ExpressionEngine)


def _is_dynamic_readonly(obj: Any, prop: str) -> bool:
    return "ReadOnly" in obj.getPropertyStatus(prop) or "ReadOnly" in obj.getEditorMode(prop)


def _is_writable(obj: Any, prop: str, ptype: str) -> bool:
    return _is_statically_writable(obj, prop, ptype) and not _is_dynamic_readonly(obj, prop)


def writable_properties(obj: Any) -> list[str]:
    """Return sorted properties supported for both reading and writing."""
    return sorted(prop for prop in obj.PropertiesList if _is_writable(obj, prop, obj.getTypeIdOfProperty(prop)))


def _link_sub_to_json(value: Any) -> dict[str, Any] | None:
    match value:
        case None:
            return None
        case obj, [*subs]:
            return {"object": obj.Name, "subelements": [sub for sub in subs if sub]}
    raise CadError("invalid_link_sub", "Expected a FreeCAD (object, subelements) pair")


def _property_to_json(ptype: str, val: Any) -> Any:
    if ptype == "App::PropertyLink":
        return val.Name if val is not None else None
    if ptype == "App::PropertyLinkList":
        return [item.Name for item in val if item is not None]
    if ptype == "App::PropertyLinkSub":
        return _link_sub_to_json(val)
    if ptype == "App::PropertyLinkSubList":
        return [_link_sub_to_json(pair) for pair in val if pair is not None]
    if ptype in _VECTORS:
        return _vec_exact(val)
    if ptype == "App::PropertyPlacement":
        rot = val.Rotation
        axis = _vec_exact(rot.Axis)
        if axis == [0.0, 0.0, 0.0]:
            axis = [0.0, 0.0, 1.0]
        return {"position": _vec_exact(val.Base), "axis": axis, "angle_deg": math.degrees(rot.Angle)}
    if ptype in _FLOATS and not isinstance(val, (int, float)):
        return val.Value
    return val


def inspect_properties(obj: Any) -> list[dict[str, Any]]:
    """Return metadata and symmetric JSON values for all writable properties."""
    rows: list[dict[str, Any]] = []
    for prop in sorted(obj.PropertiesList):
        ptype = obj.getTypeIdOfProperty(prop)
        if not _is_writable(obj, prop, ptype):
            continue
        row: dict[str, Any] = {
            "name": prop,
            "type": ptype,
            "value": _property_to_json(ptype, getattr(obj, prop)),
            "doc": obj.getDocumentationOfProperty(prop),
        }
        if ptype == "App::PropertyEnumeration":
            row["enum"] = obj.getEnumerationsOfProperty(prop)
        rows.append(row)
    return rows


def resolve_object(doc: Any, name: str) -> Any:
    """Look up a document object by its native name."""
    obj = doc.getObject(name)
    if obj is None:
        raise CadError("object_not_found", f"Object {name!r} not found", details={"available": sorted(o.Name for o in doc.Objects)})
    return obj


def resolve_link_sub(doc: Any, raw: Any) -> tuple[Any, list[str]] | None:
    """Resolve a null, whole-object name, or structured subelement reference."""
    if raw is None:
        return None
    if isinstance(raw, str):
        return resolve_object(doc, raw), [""]
    if not (isinstance(raw, dict) and isinstance(raw.get("object"), str)):
        raise ProtocolError("invalid_link_sub", f"LinkSub expects object name or {{'object', 'subelements'}}, got {raw!r}")
    target = resolve_object(doc, raw["object"])
    raw_subs = raw.get("subelements")
    subs = normalize_str_list(raw_subs) if raw_subs is not None else []
    return target, subs or [""]


def _finite_float(val: Any, context: str) -> float:
    if type(val) is bool or not isinstance(val, (int, float)):
        raise CadError("invalid_property_value", f"Expected numeric value for {context}, got {val!r}")
    out = float(val)
    if not math.isfinite(out):
        raise CadError("invalid_property_value", f"Non-finite numeric value for {context}: {val!r}")
    return out


def _vec3_floats(val: Any, context: str) -> tuple[float, float, float]:
    if not isinstance(val, list) or len(val) != 3:
        raise CadError("invalid_property_value", f"{context} must be a 3-element numeric list, got {val!r}")
    return (_finite_float(val[0], context), _finite_float(val[1], context), _finite_float(val[2], context))


def _convert_value(doc: Any, obj: Any, prop: str, ptype: str, val: Any) -> Any:
    if ptype == "App::PropertyBool" and isinstance(val, bool):
        return val
    if ptype == "App::PropertyString" and isinstance(val, str):
        return val
    if ptype in _INTS and type(val) is int:
        return val
    if ptype in _FLOATS:
        return val if isinstance(val, str) else _finite_float(val, prop)
    if ptype == "App::PropertyEnumeration":
        allowed = obj.getEnumerationsOfProperty(prop)
        if val not in allowed:
            raise CadError("invalid_enum", f"Invalid enum value {val!r} for '{prop}'", details={"allowed": allowed})
        return val
    if ptype in _VECTORS:
        import FreeCAD as App

        return App.Vector(*_vec3_floats(val, prop))
    if ptype == "App::PropertyPlacement" and isinstance(val, dict) and {"position", "axis", "angle_deg"} <= val.keys():
        import FreeCAD as App

        pos = _vec3_floats(val["position"], f"{prop}.position")
        axis = _vec3_floats(val["axis"], f"{prop}.axis")
        angle = _finite_float(val["angle_deg"], f"{prop}.angle_deg")
        if axis == (0.0, 0.0, 0.0) and angle != 0.0:
            raise CadError("invalid_property_value", f"{prop} rotation with a nonzero angle requires a nonzero axis")
        rotation = App.Rotation() if angle == 0.0 else App.Rotation(App.Vector(*axis), angle)
        return App.Placement(App.Vector(*pos), rotation)
    if ptype == "App::PropertyLink" and (val is None or isinstance(val, str)):
        return None if val is None else resolve_object(doc, val)
    if ptype == "App::PropertyLinkList":
        return [resolve_object(doc, name) for name in normalize_str_list(val)]
    if ptype == "App::PropertyStringList":
        return normalize_str_list(val)
    if ptype == "App::PropertyLinkSub":
        return resolve_link_sub(doc, val)
    if ptype == "App::PropertyLinkSubList":
        if isinstance(val, str):
            val = [val]
        if isinstance(val, list) and all(item is not None for item in val):
            return [resolve_link_sub(doc, item) for item in val]
    raise CadError("invalid_property_value", f"Invalid value {val!r} for {ptype} property '{prop}'")


def apply_properties(doc: Any, obj: Any, properties: dict[str, Any]) -> None:
    """Validate and write each property within the caller's native transaction."""
    for prop in sorted(properties):
        if prop not in obj.PropertiesList:
            raise CadError("unknown_property", f"Unknown property '{prop}' on {obj.TypeId}", details={"writable_properties": writable_properties(obj)})
    pending = sorted(properties, key=lambda key: (0 if key == "AttachmentSupport" else 1 if key == "MapMode" else 2, key))
    while pending:
        deferred: list[str] = []
        progressed = False
        for prop in pending:
            ptype = obj.getTypeIdOfProperty(prop)
            if not _is_statically_writable(obj, prop, ptype):
                raise CadError("readonly_property", f"Property '{prop}' on {obj.TypeId} is read-only", details={"writable_properties": writable_properties(obj)})
            if _is_dynamic_readonly(obj, prop):
                deferred.append(prop)
                continue
            setattr(obj, prop, _convert_value(doc, obj, prop, ptype, properties[prop]))
            progressed = True
        if not deferred:
            return
        if not progressed:
            prop = deferred[0]
            raise CadError("readonly_property", f"Property '{prop}' on {obj.TypeId} is read-only", details={"writable_properties": writable_properties(obj)})
        pending = deferred


def object_bbox(obj: Any) -> dict[str, Any] | None:
    """Return the millimeter bounding box for a Shape or Mesh object."""
    shape = getattr(obj, "Shape", None)
    if shape is not None and not shape.isNull():
        summary = shape_tight_bbox(shape)
    else:
        mesh = getattr(obj, "Mesh", None)
        if mesh is None or (facets := mesh.CountFacets) <= 0:
            return None
        summary = _bbox_summary(mesh.BoundBox)
        summary["facets"] = facets
    if any(not math.isfinite(v) or abs(v) >= 1e20 for key in ("min", "max") for v in summary[key]):
        return None
    return summary


def _finite_measure(value: float) -> float | None:
    val = float(value)
    return round(val, 4) or 0.0 if math.isfinite(val) and abs(val) < 1e20 else None


def _finite_bbox(bb: Any) -> bool:
    return all(math.isfinite(v) and abs(v) < 1e20 for v in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax))


def object_geometry_summary(obj: Any) -> dict[str, Any] | None:
    """Return compact topology and size statistics for a Shape or Mesh object."""
    shape = getattr(obj, "Shape", None)
    if shape is not None and not shape.isNull():
        faces = shape.Faces
        if not faces or not _finite_bbox(shape.BoundBox):
            return None
        if (area := _finite_measure(shape.Area)) is None:
            return None
        solids = shape.Solids
        volume = _finite_measure(shape.Volume) if solids else 0.0
        if volume is None:
            return None
        return {
            "solids": len(solids),
            "shells": len(shape.Shells),
            "faces": len(faces),
            "edges": len(shape.Edges),
            "volume_mm3": volume,
            "area_mm2": area,
            "face_types": dict(sorted(Counter(type(face.Surface).__name__ for face in faces).items())),
        }
    mesh = getattr(obj, "Mesh", None)
    if mesh is None or (facets := mesh.CountFacets) <= 0:
        return None
    if not _finite_bbox(mesh.BoundBox) or (area := _finite_measure(mesh.Area)) is None:
        return None
    watertight = bool(mesh.isSolid())
    summary: dict[str, Any] = {
        "facets": int(facets),
        "points": int(mesh.CountPoints),
        "area_mm2": area,
        "watertight": watertight,
    }
    if watertight:
        volume = _finite_measure(mesh.Volume)
        if volume is None:
            return None
        summary["volume_mm3"] = volume
    return summary


def _bbox_summary(bb: Any) -> dict[str, Any]:
    mins = [bb.XMin, bb.YMin, bb.ZMin]
    maxs = [bb.XMax, bb.YMax, bb.ZMax]
    return {
        "min": [round(value, 4) for value in mins],
        "max": [round(value, 4) for value in maxs],
        "size_mm": [round(hi - lo, 4) for lo, hi in zip(mins, maxs)],
        "unit": "mm",
    }


def shape_tight_bbox(shape: Any) -> dict[str, Any]:
    """Measure the shape without relying on cached triangulation."""
    return _bbox_summary(shape.optimalBoundingBox(False, False))


def _has_solid(obj: Any) -> bool:
    shape = getattr(obj, "Shape", None)
    return shape is not None and not shape.isNull() and len(shape.Solids) > 0 and shape.Volume > 0


def select_primary_shape(doc: Any) -> tuple[Any | None, dict[str, Any]]:
    """Collect final solids in document coordinates, excluding Body history."""
    objects = doc.Objects
    bodies = [obj for obj in objects if obj.TypeId == "PartDesign::Body"]
    body_member_names = set()
    for body in bodies:
        body_member_names.update(member.Name for member in body.Group)
        if (origin := body.Origin) is not None:
            body_member_names.add(origin.Name)
            body_member_names.update(feature.Name for feature in getattr(origin, "OriginFeatures", ()))

    nonempty_bodies = [body for body in bodies if _has_solid(body)]
    excluded_names = body_member_names | {body.Name for body in bodies}
    non_body_solids = [obj for obj in objects if obj.Name not in excluded_names and _has_solid(obj)]
    warnings = []
    if len(bodies) > 1:
        warnings.append("multiple_bodies")
    if non_body_solids:
        warnings.append("non_parametric_solid")
        if nonempty_bodies:
            warnings.append("mixed_body_and_non_body")
    info = {
        "bodies": bodies,
        "nonempty_bodies": nonempty_bodies,
        "non_body_solids": non_body_solids,
        "body_member_names": body_member_names,
        "warnings": warnings,
    }
    final_shapes = [body.Shape for body in nonempty_bodies] + [obj.Shape for obj in non_body_solids]
    if not final_shapes:
        return None, info
    if len(final_shapes) == 1:
        return final_shapes[0], info

    import Part

    return Part.makeCompound(final_shapes), info


def _compact_bbox(item: Any) -> dict[str, list[float]] | None:
    if (bb := getattr(item, "BoundBox", None)) is None:
        return None
    return {
        "min": [round(bb.XMin, 4), round(bb.YMin, 4), round(bb.ZMin, 4)],
        "max": [round(bb.XMax, 4), round(bb.YMax, 4), round(bb.ZMax, 4)],
    }


def _face_summary(index: int, face: Any) -> dict[str, Any]:
    surface = face.Surface
    surface_type = type(surface).__name__
    row: dict[str, Any] = {
        "ref": f"Face{index}",
        "type": surface_type,
        "center": _vec(face.CenterOfMass),
        "area": round(face.Area, 6),
    }
    if bbox := _compact_bbox(face):
        row["bbox"] = bbox
    if surface_type == "Plane":
        row["normal"] = _vec(face.normalAt(0, 0))
    if hasattr(surface, "MajorRadius") and hasattr(surface, "MinorRadius"):
        row["major_radius"] = round(surface.MajorRadius, 6)
        row["minor_radius"] = round(surface.MinorRadius, 6)
        if hasattr(surface, "Axis"):
            row["axis"] = _vec(surface.Axis)
        if hasattr(surface, "Center"):
            row["axis_point"] = _vec(surface.Center)
    elif hasattr(surface, "Axis") and hasattr(surface, "Radius"):
        row["axis"] = _vec(surface.Axis)
        row["radius"] = round(surface.Radius, 6)
        if hasattr(surface, "Center"):
            row["axis_point"] = _vec(surface.Center)
        if hasattr(surface, "SemiAngle"):
            row["semi_angle_deg"] = round(math.degrees(surface.SemiAngle), 6)
    elif hasattr(surface, "Radius") and hasattr(surface, "Center"):
        row["radius"] = round(surface.Radius, 6)
        row["surface_center"] = _vec(surface.Center)
    return row


def _edge_summary(index: int, edge: Any) -> dict[str, Any]:
    degenerated = bool(getattr(edge, "Degenerated", False))
    if not degenerated:
        try:
            curve = edge.Curve
        except Exception:
            degenerated = True
    if degenerated:
        return {"ref": f"Edge{index}", "type": "Degenerated", "length": round(getattr(edge, "Length", 0.0), 6)}
    vertices = edge.Vertexes
    curve_type = type(curve).__name__
    row: dict[str, Any] = {
        "ref": f"Edge{index}",
        "type": curve_type,
        "length": round(edge.Length, 6),
    }
    if len(vertices) >= 2:
        row["start"] = _vec(vertices[0].Point)
        row["end"] = _vec(vertices[-1].Point)
    if curve_type == "BSplineCurve":
        if hasattr(curve, "Degree"):
            row["degree"] = int(curve.Degree)
        if hasattr(curve, "getPoles"):
            poles = curve.getPoles()
            if len(poles) <= 16:
                row["poles"] = [_vec(pt) for pt in poles]
                row["knots"] = [round(float(k), 6) for k in curve.getKnots()]
                row["multiplicities"] = [int(m) for m in curve.getMultiplicities()]
                row["periodic"] = bool(curve.isPeriodic())
                if hasattr(curve, "isRational") and curve.isRational():
                    row["weights"] = [round(float(w), 6) for w in curve.getWeights()]
    if hasattr(curve, "Center") and hasattr(curve, "Radius"):
        row["center"] = _vec(curve.Center)
        row["radius"] = round(curve.Radius, 6)
    if hasattr(curve, "Axis"):
        row["axis"] = _vec(curve.Axis)
    if hasattr(curve, "MajorRadius") and hasattr(curve, "MinorRadius"):
        row["major_radius"] = round(curve.MajorRadius, 6)
        row["minor_radius"] = round(curve.MinorRadius, 6)
    edge_closed = False
    if curve_type == "Circle":
        is_closed = getattr(edge, "isClosed", None)
        if is_closed is None:
            edge_closed = len(vertices) < 2
        elif callable(is_closed):
            edge_closed = bool(is_closed())
        else:
            edge_closed = bool(is_closed)
    if (
        (curve_type not in ("Line", "Circle") or (curve_type == "Circle" and not edge_closed))
        and hasattr(edge, "valueAt")
        and hasattr(edge, "FirstParameter")
        and hasattr(edge, "LastParameter")
    ):
        p0, p1 = edge.FirstParameter, edge.LastParameter
        if curve_type in ("BSplineCurve", "BezierCurve"):
            row["samples"] = [_vec(edge.valueAt(p0 + fraction * (p1 - p0))) for fraction in (0.25, 0.5, 0.75)]
            if bbox := _compact_bbox(edge):
                row["bbox"] = bbox
        else:
            row["midpoint"] = _vec(edge.valueAt(0.5 * (p0 + p1)))
    return row


def _facet_page(
    obj: Any, *, offset: int, stop: int | None, region: tuple[tuple[float, ...], tuple[float, ...]] | None,
) -> tuple[int, list[dict[str, Any]]]:
    mesh = getattr(obj, "Mesh", None)
    if mesh is None:
        raise CadError("invalid_mesh_target", f"Object {obj.Name!r} has no mesh facets")
    points, facets = mesh.Topology
    if region is None:
        return len(facets), [
            {"index": i + 1, "points": [_vec(points[j]) for j in facets[i]]}
            for i in range(len(facets))[offset:stop]
        ]

    (lo0, lo1, lo2), (hi0, hi1, hi2) = region
    total, items = 0, []
    for index, (a, b, c) in enumerate(facets, 1):
        pa, pb, pc = points[a], points[b], points[c]
        va = pa.x, pa.y, pa.z
        vb = pb.x, pb.y, pb.z
        vc = pc.x, pc.y, pc.z
        if (
            max(va[0], vb[0], vc[0]) >= lo0 and min(va[0], vb[0], vc[0]) <= hi0
            and max(va[1], vb[1], vc[1]) >= lo1 and min(va[1], vb[1], vc[1]) <= hi1
            and max(va[2], vb[2], vc[2]) >= lo2 and min(va[2], vb[2], vc[2]) <= hi2
        ):
            if total >= offset and (stop is None or total < stop):
                items.append({"index": index, "points": [_vec(pa), _vec(pb), _vec(pc)]})
            total += 1
    return total, items


def list_geometry_page(
    obj: Any, kind: str, *, offset: int, limit: int | None,
    region: tuple[tuple[float, ...], tuple[float, ...]] | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Page geometry matches while preserving original 1-based numbering."""
    stop = None if limit is None else offset + max(0, limit)
    if kind == "facets":
        return _facet_page(obj, offset=offset, stop=stop, region=region)

    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        return 0, []
    seq, summarize = (shape.Faces, _face_summary) if kind == "faces" else (shape.Edges, _edge_summary)
    if region is None:
        return len(seq), [summarize(i, item) for i, item in enumerate(seq[offset:stop], offset + 1)]

    lo, hi = region
    total, items = 0, []
    for index, item in enumerate(seq, 1):
        bb = item.BoundBox
        if (
            bb.XMax >= lo[0] and bb.XMin <= hi[0]
            and bb.YMax >= lo[1] and bb.YMin <= hi[1]
            and bb.ZMax >= lo[2] and bb.ZMin <= hi[2]
        ):
            if total >= offset and (stop is None or total < stop):
                items.append(summarize(index, item))
            total += 1
    return total, items
