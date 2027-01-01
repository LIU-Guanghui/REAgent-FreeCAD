"""CAD primitives, native transactions, and geometry revision guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

from REAgent.errors import CadError
from REAgent.host.properties import (
    apply_properties,
    inspect_properties,
    list_geometry_page,
    object_bbox,
    object_geometry_summary,
    resolve_object,
    select_primary_shape,
    shape_tight_bbox,
)
from REAgent.host.sketch import (
    build_sketch,
    inspect_sketch_constraints,
    sketch_diagnostics,
    update_sketch_constraints,
)
from REAgent.protocol import SessionBinding
from REAgent.tools import has_topology_subelements

_DEFAULT_HIDDEN_DATUM_TYPES = frozenset({
    "Part::DatumPlane",
    "Part::DatumLine",
    "Part::DatumPoint",
    "Part::LocalCoordinateSystem",
    "PartDesign::Plane",
    "PartDesign::Line",
    "PartDesign::Point",
    "PartDesign::CoordinateSystem",
})

_TRANSFORM_FEATURE_TYPES = frozenset({
    "PartDesign::Mirrored",
    "PartDesign::LinearPattern",
    "PartDesign::PolarPattern",
    "PartDesign::Scaled",
    "PartDesign::MultiTransform",
})

_CONSUMED_SKETCH_PROPS = ("Profile", "Sections", "Spine", "AuxillerySpine")


@dataclass(slots=True)
class SessionState:
    """Host-held document, binding, and revision state."""

    binding: SessionBinding
    document: Any
    rev_count: int = 0
    saved_path: str | None = None

    def tx_prefix(self) -> str:
        """Return the native transaction prefix identifying this session."""
        return f"[REAgent:{self.binding.session_id[:8]}] "

    def current_rev(self) -> str:
        """Combine the write counter with the Undo and Redo stack heads."""
        undo, redo = self.document.UndoNames, self.document.RedoNames
        top_undo = undo[0] if undo else ""
        top_redo = redo[0] if redo else ""
        return f"{self.rev_count}:{len(undo)}:{top_undo}:{len(redo)}:{top_redo}"


def _has_error(obj: Any) -> bool:
    return any(state in ("Invalid", "Error") for state in obj.State)


def _body_for(doc: Any, parent: str | None) -> Any:
    if parent:
        body = resolve_object(doc, parent)
        if body.TypeId != "PartDesign::Body":
            raise CadError("invalid_parent", f"Parent {parent!r} is {body.TypeId}, expected PartDesign::Body")
        return body
    bodies = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) == 1:
        return bodies[0]
    if bodies:
        raise CadError(
            "ambiguous_parent",
            "Multiple PartDesign::Body objects exist; specify 'parent'",
            details={"bodies": [body.Name for body in bodies]},
        )
    raise CadError(
        "missing_body",
        "No PartDesign::Body exists; create one with cad_create(type_id='PartDesign::Body', ...) first",
    )


def check_doc_writable(session: SessionState, *, app: Any, gui: Any) -> None:
    """Check Target write conditions before entering the native operation."""
    doc = session.document
    if doc.RecomputesFrozen:
        raise CadError("recomputes_frozen", "Document recomputes are frozen")
    if doc.UndoMode == 0:
        raise CadError("undo_disabled", "Native undo is disabled on Target document")
    pending = [d.Name for d in app.listDocuments().values() if d.HasPendingTransaction]
    if pending:
        raise CadError("pending_transaction", "A native transaction is already open", details={"documents": pending})
    gui_doc = gui.getDocument(session.binding.document)
    if gui_doc is None:
        raise CadError("no_gui_document", f"Document {session.binding.document!r} has no FreeCAD GUI document")
    if gui_doc.getInEdit() is not None:
        raise CadError("gui_edit_in_progress", "Finish or cancel the active native GUI edit before writing")


def _require_valid_rev(session: SessionState, payload: Any, rev: str | None) -> None:
    if rev is None and not has_topology_subelements(payload):
        return
    expected = session.current_rev()
    if rev is None:
        raise CadError(
            "rev_required",
            "Geometry references (FaceN/EdgeN/VertexN) require 'rev' from latest cad_inspect",
            details={"current_rev": expected},
        )
    if rev != expected:
        raise CadError(
            "stale_rev",
            f"Stale geometry rev {rev!r}; re-run cad_inspect before referencing FaceN/EdgeN",
            details={"expected_rev": expected, "got_rev": rev},
        )


def _hide_consumed_sketches(obj: Any, prop_names: Iterable[str]) -> None:
    if not obj.TypeId.startswith("PartDesign::"):
        return
    for prop in prop_names:
        if prop not in _CONSUMED_SKETCH_PROPS:
            continue
        value = getattr(obj, prop, None)
        if value is None:
            continue
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], (list, tuple)):
            targets = [value[0]]
        elif isinstance(value, (list, tuple)):
            targets = [item[0] if isinstance(item, tuple) else item for item in value]
        else:
            targets = [value]
        for target in targets:
            if (
                getattr(target, "TypeId", None) == "Sketcher::SketchObject"
                and (view_obj := getattr(target, "ViewObject", None)) is not None
            ):
                view_obj.Visibility = False


def _run_transaction(
    session: SessionState,
    label: str,
    fn: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    doc = session.document
    pre_bad = {obj.Name for obj in doc.Objects if _has_error(obj)}
    doc.openTransaction(f"{session.tx_prefix()}{label}")
    try:
        result = fn()
        doc.recompute()
        target = result.get("name")
        for obj in doc.Objects:
            if (obj.Name not in pre_bad or obj.Name == target) and _has_error(obj):
                details: dict[str, Any] = {"object": obj.Name}
                if obj.TypeId == "Sketcher::SketchObject":
                    details.update(sketch_diagnostics(obj))
                raise CadError(
                    "recompute_failed",
                    f"{obj.Name} recompute failed: {obj.getStatusString()}",
                    details=details,
                )
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        doc.recompute()
        raise
    session.rev_count += 1
    result["rev"] = session.current_rev()
    if (name := result.get("name")) is not None and (obj := doc.getObject(name)) is not None and (bbox := object_bbox(obj)) is not None:
        result["bbox"] = bbox
    return result


def _body_tip_name(obj: Any) -> str | None:
    tip = getattr(obj, "Tip", None)
    return tip.Name if tip is not None else None


def _body_inspection_fields(obj: Any) -> dict[str, Any]:
    return {
        "tip": _body_tip_name(obj),
        "group": [member.Name for member in obj.Group if member.TypeId != "App::Origin"],
    }


def cad_inspect(
    session: SessionState,
    *,
    object_name: str | None = None,
    geometry: str | None = None,
    offset: int = 0,
    limit: int | None = None,
    region: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect the document tree, writable properties, or geometry handles."""
    doc = session.document
    rev = session.current_rev()
    if object_name is None:
        objects = []
        for obj in doc.Objects:
            row = {"name": obj.Name, "type": obj.TypeId, "state": obj.State}
            bbox = object_bbox(obj)
            if bbox is not None:
                row["bbox"] = bbox
            if obj.TypeId == "PartDesign::Body":
                row["tip"] = _body_tip_name(obj)
            objects.append(row)
        primary_shape, _ = select_primary_shape(doc)
        return {
            "document": doc.Name,
            "rev": rev,
            "objects": objects,
            "primary_bbox": shape_tight_bbox(primary_shape) if primary_shape is not None else None,
        }

    obj = resolve_object(doc, object_name)
    if geometry is not None:
        start = max(0, offset)
        region_bounds = None
        if region is not None:
            region_bounds = (tuple(float(v) for v in region["min"]), tuple(float(v) for v in region["max"]))
        if (region is not None or geometry == "facets") and limit is None:
            limit = 20
        total, items = list_geometry_page(obj, geometry, offset=start, limit=limit, region=region_bounds)
        return {"name": obj.Name, "rev": rev, "geometry": geometry, "total": total, "offset": start, "items": items}
    out: dict[str, Any] = {
        "name": obj.Name,
        "type": obj.TypeId,
        "rev": rev,
        "state": obj.State,
        "properties": inspect_properties(obj),
    }
    if obj.TypeId == "Sketcher::SketchObject":
        out["constraints"] = inspect_sketch_constraints(obj)
        out.update(sketch_diagnostics(obj))
    bbox = object_bbox(obj)
    if bbox is not None:
        out["bbox"] = bbox
    if (geometry_summary := object_geometry_summary(obj)) is not None:
        out["geometry_summary"] = geometry_summary
    if obj.TypeId == "PartDesign::Body":
        out.update(_body_inspection_fields(obj))
    return out


def cad_create(
    session: SessionState,
    *,
    type_id: str,
    name: str,
    properties: dict[str, Any] | None = None,
    parent: str | None = None,
    rev: str | None = None,
    intent: str = "",
) -> dict[str, Any]:
    """Create a native object or feature and set its properties in one transaction."""
    props = properties or {}
    _require_valid_rev(session, props, rev)
    doc = session.document

    def run() -> dict[str, Any]:
        if type_id == "PartDesign::Body":
            obj = body = doc.addObject(type_id, name)
        elif parent is not None or type_id.startswith("PartDesign::") or type_id == "Sketcher::SketchObject":
            body = _body_for(doc, parent)
            obj = body.newObject(type_id, name)
        else:
            body = None
            obj = doc.addObject(type_id, name)
        apply_properties(doc, obj, props)
        if (
            body is not None
            and obj.TypeId in _TRANSFORM_FEATURE_TYPES
            and (obj.TypeId == "PartDesign::MultiTransform" or bool(props.get("Originals")))
        ):
            body.Tip = obj
        if obj.TypeId in _DEFAULT_HIDDEN_DATUM_TYPES and (view_obj := getattr(obj, "ViewObject", None)) is not None:
            view_obj.Visibility = False
        result = {"name": obj.Name, "type": obj.TypeId}
        if body is not None:
            result["body"] = body.Name
        return result

    result = _run_transaction(session, intent or f"Create {name}", run)
    created_obj = resolve_object(doc, result["name"])
    _hide_consumed_sketches(created_obj, props)
    return result


def cad_modify(
    session: SessionState,
    *,
    name: str,
    properties: dict[str, Any],
    rev: str | None = None,
    intent: str = "",
) -> dict[str, Any]:
    """Modify writable properties inside one native transaction."""
    _require_valid_rev(session, properties, rev)
    doc = session.document
    obj = resolve_object(doc, name)

    def run() -> dict[str, Any]:
        apply_properties(doc, obj, properties)
        return {"name": obj.Name, "type": obj.TypeId, "updated": sorted(properties)}

    return _run_transaction(session, intent or f"Modify {name}", run)


def cad_sketch(
    session: SessionState,
    *,
    name: str,
    support: Any = None,
    geometry: list[dict[str, Any]] | None = None,
    constraints: list[dict[str, Any]] | None = None,
    external_geometry: list[Any] | None = None,
    update_constraints: list[dict[str, Any]] | None = None,
    parent: str | None = None,
    replace: bool = False,
    attachment_offset: dict[str, Any] | None = None,
    rev: str | None = None,
    intent: str = "",
) -> dict[str, Any]:
    """Create, redefine in place, or update dimensions of a constrained sketch in one transaction."""
    doc = session.document
    if update_constraints is not None:
        _require_valid_rev(session, None, rev)
        sketch = resolve_object(doc, name)
        if sketch.TypeId != "Sketcher::SketchObject":
            raise CadError("invalid_sketch_target", f"Object {name!r} is {sketch.TypeId}, expected Sketcher::SketchObject")
        body = next((obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body" and sketch in obj.Group), None)
        return _run_transaction(
            session, intent or f"Update sketch {name}",
            lambda: update_sketch_constraints(sketch, body, update_constraints),
        )

    _require_valid_rev(session, {"support": support, "external_geometry": external_geometry}, rev)

    def run() -> dict[str, Any]:
        existing = doc.getObject(name)
        return build_sketch(
            doc,
            None if replace and existing is not None else _body_for(doc, parent),
            name,
            support=support,
            geometry=geometry,
            constraints=constraints,
            external_geometry=external_geometry,
            attachment_offset=attachment_offset,
            replace=replace,
        )

    label = f"Replace sketch {name}" if replace else f"Sketch {name}"
    return _run_transaction(session, intent or label, run)


def cad_delete(
    session: SessionState,
    *,
    name: str | None = None,
    names: list[str] | None = None,
    rev: str | None = None,
    intent: str = "",
) -> dict[str, Any]:
    """Delete one object or a batch of objects inside one native transaction."""
    _require_valid_rev(session, None, rev)
    doc = session.document
    targets = [name] if name is not None else list(dict.fromkeys(names or []))
    resolved = [resolve_object(doc, target) for target in targets]
    obj_type = resolved[0].TypeId if name is not None else ""

    def run() -> dict[str, Any]:
        for target in targets:
            obj = doc.getObject(target)
            if obj is None:
                continue
            if obj.TypeId == "PartDesign::Body":
                obj.removeObjectsFromDocument()
            doc.removeObject(obj.Name)
        if name is not None:
            return {"deleted": name, "type": obj_type}
        return {"deleted": targets, "count": len(targets)}

    label = f"Delete {name}" if name is not None else f"Delete {len(targets)} objects"
    return _run_transaction(session, intent or label, run)


def cad_history(session: SessionState, *, action: str) -> dict[str, Any]:
    """Undo or redo the latest session-owned transaction."""
    doc = session.document
    stack, apply = (doc.UndoNames, doc.undo) if action == "undo" else (doc.RedoNames, doc.redo)
    if not stack:
        raise CadError("empty_history", f"Nothing to {action}", details={"rev": session.current_rev()})
    top = stack[0]
    if not top.startswith(session.tx_prefix()):
        raise CadError(
            "transaction_not_owned",
            f"Top {action} transaction {top!r} was not created by this session; manual edits preserved",
            details={"top": top, "rev": session.current_rev()},
        )
    apply()
    session.rev_count += 1
    return {"action": action, "transaction": top, "rev": session.current_rev(), "objects": [obj.Name for obj in doc.Objects]}
