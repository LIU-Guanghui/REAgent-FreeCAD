Read when: Authoring `cad_sketch` geometry items, constraints, axes, or external references.

## Atomic `cad_sketch` Contract (`Sketcher::SketchObject`)

Pass `name`, `geometry`, `constraints`, `support` (required when creating; omit with `replace: true` on an existing sketch to keep its attachment), and optional `attachment_offset`. FreeCAD builds and solves the sketch in one transaction, returning `solve_status`, `dof`, `fully_constrained`, `conflicting_constraints`, `redundant_constraints`, `geometry_count`, and `constraint_count`.

- **`replace: true`**: When a same-name `Sketcher::SketchObject` exists, redefine it in place while preserving downstream `Profile` links; otherwise create it from `support`/`parent`. Without `replace: true`, reusing an existing name fails.
- **`attachment_offset`** (optional): Placement `{position, axis, angle_deg}` in the sketch local frame (`position[2]` along the sketch normal); omitting it with `replace: true` keeps the current offset.
- **`support`**:
  - Origin plane: `"XY_Plane"` (normal `+Z`, x→`+X`, y→`+Y`), `"XZ_Plane"` (normal `-Y`, x→`+X`, y→`+Z`), or `"YZ_Plane"` (normal `+X`, x→`+Y`, y→`+Z`).
  - Face or Datum plane: `{"object": "BaseBox", "subelements": ["Face6"]}` or `"DatumPlane"` (requires current `rev` when using `FaceN`).

## Exact Supported Geometry Kinds (`7` Kinds)

Every item in `geometry` requires a unique string `"id"`, `"kind"`, and optional `"construction"` (`"point"` defaults to `true`; other kinds default to `false`):

| `kind` | Required Fields | Optional |
| --- | --- | --- |
| `"line"` | `start: [x, y]`, `end: [x, y]` | `construction` |
| `"circle"` | `center: [x, y]`, `radius: r` | `construction` |
| `"arc"` | `center: [x, y]`, `radius: r`, `start_deg`, `end_deg` | `construction` |
| `"ellipse"` | `center: [x, y]`, `major_radius`, `minor_radius`, `direction_deg` | `construction` |
| `"ellipse_arc"` | Same as `"ellipse"` + `start_deg`, `end_deg` | `construction` |
| `"point"` | `point: [x, y]` | `construction` (default `true`) |
| `"bspline"` | `poles: [[x, y], ...]` | `construction`, `degree`, `knots`, `multiplicities`, `periodic`, `weights` |

- `start_deg` / `end_deg`: parameter angles in degrees; keep `end_deg - start_deg` within `(0, 360)`.
- Constraint positions: `"point"` accepts `"point"` or `"start"`; `"bspline"` exposes native `"start"` and `"end"` endpoints.

## Built-in Axes & Named External Geometry

- Built-in pre-registered IDs inside every sketch: `"X_Axis"` and `"Y_Axis"`. There is NO `"origin"` ID.
- External geometry items require an explicit `"id"` (non-empty, unique within the sketch) targeting one `EdgeN` or `VertexN` (`[{"id": "ext1", "object": "BaseBox", "subelements": ["Edge1"]}]`, with current `rev`), then reference `"ext1"` directly in constraints.

## Exact Supported Constraints (`15` Kinds)

Every item in `constraints` requires a non-empty string `"kind"` matching one of the names below. Point references format: `{"geometry_id": "<id>", "position": "start" | "end" | "center" | "point"}`.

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

- **Constraint intent**: close loops with `Coincident` rather than leaving profiles unconstrained (`constraints: []`). For analytic profiles, add minimal non-redundant relations and key driving dimensions for `update_constraints`; for multi-segment or spline contours, anchor only key datums or endpoints against solver drift without piling absolute-coordinate dimensions onto every vertex just to reach `dof == 0`.
- **Diagnostics**: if `solve_status != 0` or the profile looks wrong, inspect contour closure, `construction` flags, over-/under-constraint, and the support plane. `conflicting_constraints` and `redundant_constraints` are 0-based; only indices quoted in raw FreeCAD solver error text are 1-based (`1` -> `constraints[0]`).
- **In-place edits**: read 0-based indices via `cad_inspect(object_name=...)` and pass `update_constraints=[{"index": i, "value": v}]` only for `active`, `driving` dimensional constraints without `expression_driven` (omit `support`, `geometry`, `constraints`, `external_geometry`, `parent`, `attachment_offset`).
