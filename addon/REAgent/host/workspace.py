"""Host workspace lifecycle: Source STP/STL/DXF import, Target reference images, and FCStd save."""

from __future__ import annotations

import os
from typing import Any

from REAgent.errors import CadError, ProtocolError
from REAgent.host.primitives import SessionState
from REAgent.host.properties import object_bbox
from REAgent.protocol import DEFAULT_MODEL_EXT, SessionBinding

_SOURCE_EXTS = frozenset({".stp", ".step", ".stl", ".dxf"})


def _qt_gui() -> Any:
    from PySide import QtGui
    return QtGui


def _mark_source_readonly(doc: Any) -> None:
    for obj in doc.Objects:
        for container in (obj, obj.ViewObject):
            if container is None:
                continue
            for prop in container.PropertiesList:
                if "ReadOnly" not in container.getEditorMode(prop):
                    container.setEditorMode(prop, 1)


def load_step_shape(path: str) -> Any:
    """Read STEP geometry into memory."""
    import Part

    shape = Part.Shape()
    shape.read(path)
    return shape


def load_stl_mesh(path: str) -> Any:
    """Read STL mesh facets into memory."""
    import Mesh

    return Mesh.Mesh(path)


def _import_source_document(doc: Any, ext: str, source_path: str, app: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if ext in (".stp", ".step"):
        shape = load_step_shape(source_path)
        if shape.isNull() or not shape.isValid() or not (solid_count := len(shape.Solids)):
            raise CadError("invalid_source_geometry", "STEP source must contain at least one valid solid")
        obj = doc.addObject("Part::Feature", "Source")
        obj.Shape = shape
        doc.recompute()
        return {
            "kind": "stp",
            "source_path": source_path,
            "solid_count": solid_count,
            "bbox": object_bbox(obj),
        }, []

    if ext == ".stl":
        mesh = load_stl_mesh(source_path)
        facets = mesh.CountFacets
        if facets <= 0:
            raise CadError("invalid_source_geometry", "STL source contains no mesh facets")
        obj = doc.addObject("Mesh::Feature", "Source")
        obj.Mesh = mesh
        doc.recompute()
        return {
            "kind": "stl",
            "source_path": source_path,
            "facets": facets,
            "bbox": object_bbox(obj),
        }, []

    import ImportGui
    from importDXF import DxfDraftPostProcessor

    option_path = "User parameter:BaseApp/Preferences/Mod/REAgent/DxfImport"
    options = app.ParamGet(option_path)
    individual_shapes = 2
    options.SetInt("DxfImportMode", individual_shapes)
    options.SetBool("dxftext", True)
    options.SetBool("dxflayout", True)
    stats = ImportGui.readDXF(source_path, doc.Name, False, option_path)
    if not isinstance(stats, dict):
        raise CadError("invalid_dxf_stats", "DXF importer must return a statistics object")
    total = stats.get("totalEntitiesCreated")
    counts = stats.get("entityCounts")
    if type(total) is not int or not isinstance(counts, dict) or any(type(count) is not int for count in counts.values()):
        raise CadError("invalid_dxf_stats", "DXF importer statistics must contain integer entity counts")
    if total <= 0:
        raise CadError("empty_dxf", "DXF must contain visible engineering drawing geometry")

    imported = set(doc.Objects)
    source = doc.addObject("App::DocumentObjectGroup", "Source")
    DxfDraftPostProcessor(doc, imported, individual_shapes).run()
    source.Group = [obj for obj in doc.Objects if obj is not source and not obj.InList]
    doc.recompute()

    dim_count = counts.get("DIMENSION", 0)
    warnings: list[dict[str, Any]] = []
    if dim_count > 0:
        warnings.append({
            "code": "dxf_dimension_entities",
            "dimension_count": dim_count,
            "message": (
                f"DXF contains {dim_count} DIMENSION entity/entities; FreeCAD's DXF importer discards overridden "
                "callout text and reconstructs values from geometry, so source renders reflect geometry rather than "
                "original overrides. Verify dimensions carefully and ask the user if anything is ambiguous."
            ),
        })
    return {
        "kind": "dxf",
        "source_path": source_path,
        "total_entities": total,
        "entity_counts": counts,
    }, warnings


def _normalize_reference_image(src_path: str, out_dir: str, index: int) -> dict[str, Any]:
    reader = _qt_gui().QImageReader(src_path)
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise CadError("invalid_reference_image", f"Failed to read reference image {src_path!r}: {reader.errorString()}")
    out_path = os.path.join(out_dir, f"ref_{index:02d}.png")
    if not image.save(out_path, "PNG"):
        raise CadError("reference_save_failed", f"Failed to write normalized reference PNG to {out_path!r}")
    return {
        "path": out_path,
        "label": f"reference:{os.path.basename(src_path)}",
        "source_path": src_path,
        "width": image.width(),
        "height": image.height(),
        "size_bytes": os.path.getsize(out_path),
        "media_type": "image/png",
    }


def _validate_reference_paths(raw_refs: Any) -> list[str]:
    if raw_refs is None:
        return []
    if not isinstance(raw_refs, list) or not all(isinstance(path, str) and path.strip() for path in raw_refs):
        raise ProtocolError("invalid_reference_images", "reference_images must be a list of file path strings")
    return [os.path.abspath(path) for path in raw_refs]


def _reference_output_dir(session_dir: str | None) -> str:
    if not session_dir:
        raise ProtocolError("invalid_session_dir", "Reference images require a session_dir")
    return os.path.join(os.path.abspath(session_dir), "references")


def _normalize_reference_paths(ref_paths: list[str], out_dir: str) -> list[dict[str, Any]]:
    os.makedirs(out_dir, exist_ok=True)
    existing_max = max(
        (int(name[4:-4]) for name in os.listdir(out_dir)
         if name.startswith("ref_") and name.endswith(".png") and name[4:-4].isdecimal()),
        default=0,
    )
    return [_normalize_reference_image(src, out_dir, index) for index, src in enumerate(ref_paths, existing_max + 1)]


def _source_path_and_extension(raw_path: Any) -> tuple[str, str]:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ProtocolError("invalid_source_path", "Source session_open requires a non-empty 'source_path'")
    source_path = os.path.abspath(raw_path)
    ext = os.path.splitext(source_path)[1].lower()
    if ext not in _SOURCE_EXTS:
        raise ProtocolError("invalid_source_path", f"Unsupported Source file extension {ext!r}; expected STP, STL, or DXF")
    if not os.path.isfile(source_path):
        raise CadError("source_not_found", f"Source file does not exist: {source_path}")
    return source_path, ext


def attach_reference_images(session: SessionState, params: dict[str, Any]) -> dict[str, Any]:
    """Normalize and stage reference images into an already-open Target session."""
    ref_paths = _validate_reference_paths(params.get("reference_images"))
    if not ref_paths:
        raise ProtocolError("invalid_reference_images", "session_attach_images requires at least one reference image")
    session_dir = params.get("session_dir")
    if session_dir is None:
        session_dir = session.binding.session_dir
    elif not isinstance(session_dir, str):
        raise ProtocolError("invalid_session_dir", "session_dir must be a string or null")
    return {"reference_images": _normalize_reference_paths(ref_paths, _reference_output_dir(session_dir))}


def open_session(
    role: str,
    instance_id: str,
    app: Any,
    params: dict[str, Any],
    *,
    active_session: SessionState | None = None,
    gui: Any = None,
) -> tuple[SessionState, dict[str, Any]]:
    """Open and bind a Source or Target CAD workspace."""
    if active_session is not None:
        binding = active_session.binding
        if app.listDocuments().get(binding.document) is active_session.document:
            raise CadError(
                "session_already_active",
                f"Host already holds active session {binding.session_id!r} on {binding.document!r}",
                details={"bound": binding.to_dict()},
            )

    session_id = params.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ProtocolError("invalid_session_id", "session_id must be a non-empty string")
    session_dir = params.get("session_dir")
    if session_dir is not None and not isinstance(session_dir, str):
        raise ProtocolError("invalid_session_dir", "session_dir must be a string or null")
    base_name = params.get("document_name")
    if base_name is None:
        base_name = f"REAgent_{role.title()}"
    elif not isinstance(base_name, str) or not base_name.strip():
        raise ProtocolError("invalid_document_name", "document_name must be a non-empty string")

    if role == "source":
        source_path, ext = _source_path_and_extension(params.get("source_path"))
    else:
        ref_paths = _validate_reference_paths(params.get("reference_images"))
        out_dir = _reference_output_dir(session_dir) if ref_paths else None

    doc = app.newDocument(base_name)
    source_info: dict[str, Any] | None = None
    warnings: list[dict[str, Any]] = []
    norm_refs: list[dict[str, Any]] = []
    try:
        app.setActiveDocument(doc.Name)
        if role == "source":
            doc.UndoMode = 0
            source_info, warnings = _import_source_document(doc, ext, source_path, app)
            _mark_source_readonly(doc)
            if gui is not None and (gui_doc := gui.getDocument(doc.Name)) is not None and gui_doc.ActiveView is not None:
                gui_doc.ActiveView.fitAll()
        else:
            doc.UndoMode = 1
            if out_dir is not None:
                norm_refs = _normalize_reference_paths(ref_paths, out_dir)
    except Exception:
        app.closeDocument(doc.Name)
        raise

    binding = SessionBinding(instance_id, session_id, role, doc.Name, session_dir)
    state = SessionState(binding=binding, document=doc)
    return state, {
        "binding": binding.to_dict(),
        "rev": state.current_rev(),
        "source_info": source_info,
        "warnings": warnings,
        "reference_images": norm_refs,
    }


def save_session(session: SessionState, params: dict[str, Any], *, gui: Any) -> dict[str, Any]:
    """Save the bound Target document to an .FCStd file without clobbering unrelated models."""
    raw_path = params.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ProtocolError("invalid_save_path", "session_save requires a non-empty 'path'")
    abs_path = os.path.abspath(raw_path)
    if os.path.splitext(abs_path)[1].lower() != DEFAULT_MODEL_EXT.lower():
        raise ProtocolError("invalid_save_path", f"Model save path must end with {DEFAULT_MODEL_EXT}, got {abs_path!r}")
    parent = os.path.dirname(abs_path)
    if not os.path.isdir(parent):
        raise CadError("invalid_save_path", f"Output directory does not exist: {parent}")

    doc = session.document
    if doc.HasPendingTransaction:
        raise CadError("pending_transaction", "Finish the active transaction before saving")
    if os.path.lexists(abs_path):
        output = os.path.normcase(abs_path)
        doc_file = doc.FileName
        if (
            not session.saved_path
            or not doc_file
            or os.path.normcase(session.saved_path) != output
            or os.path.normcase(os.path.abspath(doc_file)) != output
        ):
            raise CadError("file_exists", f"Refusing to overwrite existing model file: {abs_path}")

    doc.saveAs(abs_path)
    session.saved_path = abs_path
    gui_doc = gui.getDocument(session.binding.document)
    if gui_doc is None or (gui_doc.Modified and not gui_doc.save()):
        raise CadError("save_failed", "FreeCAD GUI document save sync did not complete")

    return {
        "saved": True,
        "path": abs_path,
        "size_bytes": os.path.getsize(abs_path),
        "rev": session.current_rev(),
    }
