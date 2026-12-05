Read when: Creating reference planes, lines, points, or local coordinate systems.

## Supported Native Reference `TypeId`s (`cad_create`)

All four reference types provide non-solid geometric frames. Always pass `"parent": "Body"` (the owning `PartDesign::Body` name) in `cad_create`, otherwise `Part::*` objects are created at document root outside the Body.

| Native `TypeId` | Role | Typical Key Properties |
| --- | --- | --- |
| `Part::DatumPlane` | Stable custom plane for mapping sketches or mirroring | `AttachmentSupport`, `MapMode`, `AttachmentOffset`, `Placement` |
| `Part::DatumLine` | Reference axis for `Revolution`, `Groove`, `PolarPattern` | `AttachmentSupport`, `MapMode`, `AttachmentOffset`, `Placement` |
| `Part::DatumPoint` | Stable anchor point for references or loft sections | `AttachmentSupport`, `MapMode`, `AttachmentOffset`, `Placement` |
| `Part::LocalCoordinateSystem` | Oriented 3-axis local coordinate frame (`Origin`) | `AttachmentSupport`, `MapMode`, `AttachmentOffset`, `Placement` |

## Practical Usage Rules

- Keep intrinsic feature dimensions separate from Datum placement/offset.
- Typical `MapMode` on planar support is `"FlatFace"` (or `"ObjectXY"` on point/LCS; `"ObjectX"` when attaching a `DatumLine` to an Origin axis such as `X_Axis`/`Y_Axis`/`Z_Axis`). Check exact valid `MapMode` strings on a newly created Datum via `cad_inspect(object_name=...)`. When multiple Bodies exist in the document, verify the owning Body's actual Origin plane internal name (e.g. `XY_Plane001`) via `cad_inspect()` before setting `AttachmentSupport`.
- When attaching `DatumPlane` parallel to an Origin plane at distance `d` along local normal:
  ```json
  {
    "type_id": "Part::DatumPlane",
    "name": "TopOffsetPlane",
    "parent": "Body",
    "properties": {
      "AttachmentSupport": "XY_Plane",
      "MapMode": "FlatFace",
      "AttachmentOffset": {"position": [0.0, 0.0, 20.0], "axis": [0.0, 0.0, 1.0], "angle_deg": 0.0}
    }
  }
  ```
- Newly created datums are hidden by default and remain available as attachment references. Use `cad_inspect(object_name=...)` to check `AttachmentSupport`, `MapMode`, and `AttachmentOffset` after creation. Check the resulting `Placement` when it is returned.
