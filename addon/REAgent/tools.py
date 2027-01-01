"""Seven unified CAD primitive schemas and LLM-boundary argument normalization."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any

from REAgent.errors import ProtocolError

_TOPO_SUB_RE = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*\.)*(?:Face|Edge|Vertex)[1-9][0-9]*")

CAD_RENDER_VIEWS: tuple[str, ...] = (
    "front",
    "back",
    "left",
    "right",
    "top",
    "bottom",
    "isometric",
    "iso_xp_yp_zp",
    "iso_xp_yp_zm",
    "iso_xp_ym_zp",
    "iso_xp_ym_zm",
    "iso_xm_yp_zp",
    "iso_xm_yp_zm",
    "iso_xm_ym_zp",
    "iso_xm_ym_zm",
)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Metadata and JSON schema for a single generic CAD primitive."""

    description: str
    input_schema: dict[str, Any]


_REV_PROP = {
    "type": "string",
    "description": "Required when referencing FaceN/EdgeN/VertexN subelements; must match latest cad_inspect rev.",
}

TOOLS_BY_NAME: dict[str, ToolSpec] = {
    "cad_inspect": ToolSpec(
        description=(
            "Inspect the document tree, writable properties, BoundBox, or paginated geometry; "
            "single-object queries also return a global geometry/mesh statistics summary."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "object_name": {"type": "string", "description": "Optional object name; omit to list document tree."},
                "geometry": {
                    "type": "string", "enum": ["faces", "edges", "facets"],
                    "description": (
                        "faces/edges query B-Rep solids with original 1-based FaceN/EdgeN handles; facets returns "
                        "read-only mesh triangle facets for mesh objects only (Mesh::Feature / STL) and must not be "
                        "used on B-Rep/STEP solids (object_name required, original index and points with three XYZ vertices in mm)."
                    ),
                },
                "region": {
                    "type": "object",
                    "properties": {
                        key: {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
                        for key in ("min", "max")
                    },
                    "required": ["min", "max"], "additionalProperties": False,
                    "description": (
                        "Requires object_name and geometry. Match bounds intersecting this closed XYZ box "
                        "in object geometry summary coordinates (mm), including slices and single points."
                    ),
                },
                "offset": {
                    "type": "integer", "minimum": 0,
                    "description": "0-based offset into matches.",
                },
                "limit": {
                    "type": "integer", "minimum": 1,
                    "description": "Page size. With region or facets, 1-64 (default 20).",
                },
                "workspace": {"type": "string", "enum": ["target", "source"], "default": "target", "description": "Workspace role to inspect."},
            },
            "additionalProperties": False,
        },
    ),
    "cad_render": ToolSpec(
        description=(
            "Render a single view, 4-view orthographic grid, paired Source/Target, or Target-only HLR three-view "
            "(solid visible, dashed hidden lines). Every view draws a lower-left RGB triad (Red=X, Green=Y, Blue=Z); "
            "screen axes: front: right +X/up +Z, right: right +Y/up +Z, top: right +X/up +Y."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["single", "four_view", "paired", "hlr"], "default": "four_view"},
                "view": {
                    "type": "string",
                    "enum": ["four_view", *CAD_RENDER_VIEWS],
                    "default": "isometric",
                    "description": "Camera direction for single/paired render ('four_view' is only valid with mode='paired'; iso_x{p|m}_y{p|m}_z{p|m} places eye in that +/- octant).",
                },
                "workspace": {"type": "string", "enum": ["target", "source"], "default": "target", "description": "Workspace role for single/four_view render."},
            },
            "additionalProperties": False,
        },
    ),
    "cad_create": ToolSpec(
        description="Create a native CAD object/feature and apply properties in one transaction.",
        input_schema={
            "type": "object",
            "properties": {
                "type_id": {"type": "string"},
                "name": {"type": "string"},
                "properties": {"type": "object"},
                "parent": {"type": "string"},
                "rev": _REV_PROP,
                "intent": {"type": "string"},
            },
            "required": ["type_id", "name"],
            "additionalProperties": False,
        },
    ),
    "cad_modify": ToolSpec(
        description="Modify writable properties on an existing object in place inside one transaction.",
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "properties": {"type": "object"},
                "rev": _REV_PROP,
                "intent": {"type": "string"},
            },
            "required": ["name", "properties"],
            "additionalProperties": False,
        },
    ),
    "cad_sketch": ToolSpec(
        description=(
            "Create, redefine in place (replace=true), or update driving constraints on a Sketch in one transaction; "
            "supports line, circle, arc, ellipse, ellipse_arc, point, and bspline, and returns solve_status, dof, "
            "and 0-based constraint diagnostics."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "support": {
                    "description": (
                        "Origin plane, object name, or {object, subelements}; required for a new sketch, "
                        "optional with replace=true on an existing sketch to keep current attachment."
                    ),
                },
                "geometry": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Items with unique 'id' and 'kind' (line, circle, arc, ellipse, ellipse_arc, point, bspline); "
                        "see sketch reference for fields."
                    ),
                },
                "constraints": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Constraint items referencing geometry IDs; required on create and replace.",
                },
                "external_geometry": {"type": "array"},
                "update_constraints": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "In-place update list of {index, value} for existing sketch driving constraints.",
                },
                "replace": {
                    "type": "boolean",
                    "description": (
                        "Redefine an existing same-name Sketcher::SketchObject in place while preserving downstream Profile links; "
                        "when the target does not exist, create it from support/parent; cannot combine with update_constraints."
                    ),
                },
                "parent": {"type": "string", "description": "PartDesign::Body for a new sketch; ignored when replacing an existing sketch."},
                "attachment_offset": {
                    "type": "object",
                    "description": (
                        "Optional Placement {position, axis, angle_deg} applied to AttachmentOffset in the sketch local frame; "
                        "omitted with replace=true keeps current offset."
                    ),
                },
                "rev": _REV_PROP,
                "intent": {"type": "string"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    ),
    "cad_delete": ToolSpec(
        description=(
            "Delete one object (name) or multiple objects (names) in one transaction; "
            "deleting a PartDesign::Body cascades to its members."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "Batch object names; mutually exclusive with name.",
                },
                "rev": _REV_PROP,
                "intent": {"type": "string"},
            },
            "additionalProperties": False,
        },
    ),
    "cad_history": ToolSpec(
        description="Undo or redo the latest session-owned transaction on the Target document.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["undo", "redo"]},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    ),
    "cad_verify": ToolSpec(
        description=(
            "Check Target model health, B-Rep validity, geometry, and STEP/STL agreement deterministically. "
            "Returns JSON without generating images or changing the document. Use at milestones and before delivery."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
}


def _parse_sequence_text(text: str) -> list[Any] | None:
    stripped = text.strip()
    if not stripped.startswith("["):
        return None

    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return None


def normalize_str_list(raw: Any) -> list[str]:
    """Normalize a string, JSON array text, or list of strings into a list of strings."""

    if isinstance(raw, str):
        items = _parse_sequence_text(raw)
        if items is None:
            return [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        raise ProtocolError("invalid_tool_args", f"Expected subelement name or list, got {raw!r}")

    if not all(isinstance(item, str) for item in items):
        raise ProtocolError("invalid_tool_args", f"Subelement list must contain strings, got {raw!r}")
    return list(items)


def has_topology_subelements(value: Any) -> bool:
    """Return True if a subelements field contains a FaceN, EdgeN, or VertexN reference."""

    if isinstance(value, dict):
        for field, item in value.items():
            if field == "subelements":
                if isinstance(item, str):
                    parsed = _parse_sequence_text(item)
                    item = [item] if parsed is None else parsed
                if isinstance(item, list) and any(
                    isinstance(sub, str) and _TOPO_SUB_RE.fullmatch(sub.strip()) for sub in item
                ):
                    return True
            elif has_topology_subelements(item):
                return True
    elif isinstance(value, list):
        return any(has_topology_subelements(item) for item in value)

    return False


def validate_box(
    raw: Any, *, field_name: str, error_code: str, require_positive_span: bool = False,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Validate closed bounds, optionally requiring extent along at least one axis."""
    if not isinstance(raw, dict) or raw.keys() != {"min", "max"}:
        raise ProtocolError(error_code, f"{field_name} must contain 'min' and 'max' coordinate lists")

    corners = []
    for key in ("min", "max"):
        point = raw[key]
        message = f"{field_name} '{key}' must be a list of three finite numbers"
        if not isinstance(point, list) or len(point) != 3 or any(type(n) not in (int, float) for n in point):
            raise ProtocolError(error_code, message)
        try:
            corner = tuple(float(n) for n in point)
        except OverflowError as exc:
            raise ProtocolError(error_code, message) from exc
        if not all(math.isfinite(n) for n in corner):
            raise ProtocolError(error_code, message)
        corners.append(corner)

    lo, hi = corners
    if any(upper < lower for lower, upper in zip(lo, hi)) or (require_positive_span and lo == hi):
        suffix = " with a positive span" if require_positive_span else ""
        raise ProtocolError(error_code, f"{field_name} 'max' must be at least 'min' on each axis{suffix}")
    return lo, hi


def normalize_tool_args(name: str, args: Any) -> dict[str, Any]:
    """Validate a tool's argument dictionary against its schema."""

    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        raise ProtocolError("unknown_tool", f"Unknown CAD tool '{name}'", details={"tools": sorted(TOOLS_BY_NAME)})

    if not isinstance(args, dict):
        raise ProtocolError("invalid_tool_args", f"Field 'args' must be dict, got {type(args).__name__}")

    out = dict(args)
    schema_props = spec.input_schema["properties"]
    extra = sorted(set(out) - set(schema_props))

    if extra:
        raise ProtocolError("invalid_tool_args", f"Unexpected parameter(s) for '{name}': {', '.join(extra)}")

    for req in spec.input_schema.get("required", ()):
        if req not in out or out[req] is None:
            raise ProtocolError("invalid_tool_args", f"Missing required parameter '{req}' for '{name}'")

    for field, fschema in schema_props.items():
        if field not in out:
            continue
        val = out[field]
        ftype = fschema.get("type")
        if ftype == "object" and not isinstance(val, dict):
            raise ProtocolError("invalid_tool_args", f"Field '{field}' must be dict, got {type(val).__name__}")
        elif ftype == "array" and not isinstance(val, list):
            raise ProtocolError("invalid_tool_args", f"Field '{field}' must be list, got {type(val).__name__}")
        elif ftype == "integer" and type(val) is not int:
            raise ProtocolError("invalid_tool_args", f"Field '{field}' must be int, got {type(val).__name__}")
        elif ftype == "boolean" and not isinstance(val, bool):
            raise ProtocolError("invalid_tool_args", f"Field '{field}' must be bool, got {type(val).__name__}")
        elif ftype == "string":
            if not isinstance(val, str):
                raise ProtocolError("invalid_tool_args", f"Field '{field}' must be str, got {type(val).__name__}")
            if "enum" in fschema and val not in fschema["enum"]:
                raise ProtocolError("invalid_tool_args", f"Field '{field}' must be one of {fschema['enum']}, got {val!r}")

    if name == "cad_delete":
        has_name, has_names = "name" in out, "names" in out
        if has_name == has_names:
            raise ProtocolError("invalid_tool_args", "cad_delete requires exactly one of 'name' or 'names'")
        if has_name:
            if not out["name"].strip():
                raise ProtocolError("invalid_tool_args", "cad_delete 'name' must be a non-empty string")
        else:
            names = out["names"]
            if not names or any(not isinstance(item, str) or not item.strip() for item in names):
                raise ProtocolError("invalid_tool_args", "cad_delete 'names' must be a non-empty list of non-empty strings")

    if name == "cad_inspect":
        has_region = "region" in out
        is_facets = out.get("geometry") == "facets"
        if has_region or is_facets:
            if not out.get("object_name", "").strip():
                raise ProtocolError("invalid_tool_args", "region or facets requires object_name")
            if has_region:
                if not out.get("geometry"):
                    raise ProtocolError("invalid_tool_args", "region requires geometry")
                validate_box(out["region"], field_name="region", error_code="invalid_tool_args", require_positive_span=False)
            if out.get("offset", 0) < 0:
                raise ProtocolError("invalid_tool_args", "offset must be non-negative")
            if "limit" in out and not 1 <= out["limit"] <= 64:
                raise ProtocolError("invalid_tool_args", "limit must be between 1 and 64")

    if name == "cad_render" and out.get("mode") == "hlr" and out.get("workspace") == "source":
        raise ProtocolError("invalid_tool_args", "HLR projection is only supported on the target workspace")

    if name == "cad_sketch":
        replace = out.get("replace") is True
        if "update_constraints" in out:
            if replace:
                raise ProtocolError("invalid_tool_args", "cad_sketch 'replace' cannot be combined with 'update_constraints'")
            forbidden = [k for k in ("support", "geometry", "constraints", "external_geometry", "parent", "attachment_offset") if k in out]
            if forbidden:
                raise ProtocolError("invalid_tool_args", f"cad_sketch 'update_constraints' cannot be combined with {', '.join(forbidden)}")
            updates = out["update_constraints"]
            if not updates:
                raise ProtocolError("invalid_tool_args", "cad_sketch 'update_constraints' must be a non-empty list")
            for item in updates:
                if not isinstance(item, dict) or type(item.get("index")) is not int:
                    raise ProtocolError("invalid_tool_args", "Each update_constraints entry requires integer 'index'")
        else:
            required = ("geometry", "constraints") if replace else ("support", "geometry", "constraints")
            for req in required:
                if req not in out:
                    raise ProtocolError("invalid_tool_args", f"Missing required parameter '{req}' for '{name}'")

    return out
