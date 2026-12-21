Read when: Authoring `cad_sketch` geometry items, constraints, axes, or external references.

## Atomic `cad_sketch` Contract (`Sketcher::SketchObject`)

Supply `name`, `support`, `geometry`, and `constraints` together; FreeCAD builds and solves the sketch in one transaction and returns `solve_status`, `fully_constrained`, `geometry_count`, and `constraint_count`.

- **`support`**:
  - Origin plane name: `"XY_Plane"`, `"XZ_Plane"`, or `"YZ_Plane"`.
  - Face or Datum plane: `{"object": "BaseBox", "subelements": ["Face6"]}` or `"DatumPlane"` (requires current `rev` when using `FaceN`).

## Exact Supported Geometry Kinds (`5` Kinds)

Every item in `geometry` requires a unique string `"id"`, `"kind"`, and optional `"construction": true`:

| `kind` | Required Fields | Optional |
| --- | --- | --- |
| `"line"` | `start: [x, y]`, `end: [x, y]` | `construction` |
| `"circle"` | `center: [x, y]`, `radius: r` | `construction` |
| `"arc"` | `center: [x, y]`, `radius: r`, `start_deg`, `end_deg` | `construction` |
| `"ellipse"` | `center: [x, y]`, `major_radius`, `minor_radius`, `direction_deg` | `construction` |
| `"ellipse_arc"` | Same as `"ellipse"` + `start_deg`, `end_deg` | `construction` |

- `start_deg` / `end_deg`: parameter angles in degrees; keep `end_deg - start_deg` within `(0, 360)`.

## Built-in Axes & Named External Geometry

- Built-in pre-registered IDs inside every sketch: `"X_Axis"` and `"Y_Axis"`. There is NO `"origin"` ID.
- External geometry items require an explicit `"id"` (non-empty, unique within the sketch) targeting one `EdgeN` or `VertexN` (`[{"id": "ext1", "object": "BaseBox", "subelements": ["Edge1"]}]`, with current `rev`), then reference `"ext1"` directly in constraints.

## Exact Supported Constraints (`15` Kinds)

Every item in `constraints` requires a non-empty string `"kind"` matching one of the names below. Point references format: `{"geometry_id": "<id>", "position": "start" | "end" | "center"}`.

- `Coincident`: `first_point`, `second_point`
- `Horizontal` / `Vertical`: `geometry_id` OR (`first_point`, `second_point`)
- `DistanceX` / `DistanceY`: (`point`, `value`) OR (`point1`, `point2`, `value`)
- `Distance`: (`geometry_id` OR `point1`+`point2`), `value`
- `Diameter` / `Radius`: `geometry_id`, `value`
- `Angle`: (`geometry_id` OR `first_geometry`+`second_geometry` OR `point1`+`point2`), `value` (degrees)
- `Parallel` / `Equal`: `first_geometry`, `second_geometry`
- `Perpendicular` / `Tangent`: (`first_geometry`, `second_geometry`) OR (`first_point`, `second_point`)
- `PointOnObject`: `point`, `geometry_id`
- `Symmetric`: `first_point`, `second_point`, and (`symmetry_point` OR `symmetry_geometry`)

Aim for `fully_constrained: true` before extruding/revolving profiles.

- If `solve_status != 0` or the profile looks wrong, check contour closure, `construction` flags, over- or underconstraint, and the support plane. FreeCAD solver error numbers are 1-based (`1` maps to `constraints[0]`); convert to 0-based indices when removing redundant or conflicting constraints.
- For in-place edits, read 0-based indices with `cad_inspect(object_name=...)` and call `cad_sketch(name=..., update_constraints=[{"index": i, "value": v}])` only on `active`, `driving` dimensional constraints without `expression_driven`, omitting `support`, `geometry`, `constraints`, `external_geometry`, and `parent`.
