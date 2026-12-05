# REAgent CAD Reconstruction Guide

Build editable, parametric FreeCAD 1.1 PartDesign feature trees cleanly in the active Target document.

## Core Modeling Loop

1. **Observe before writing**: gather the initial evidence required by your active task (Source data, reference images, or user specifications) and inspect Target with `cad_inspect`; whenever geometric or visual details remain unclear, request targeted `cad_inspect` or `cad_render` observations before deciding.
2. **Decide from evidence**: create a `PartDesign::Body` if none exists, then choose the editable native FreeCAD construction, feature types, and sequence from observed geometry and the feature references (`references/features/*.md`), executing one step per transaction via `cad_create`, `cad_modify`, or `cad_sketch`. Avoid fixed modeling sequences; tools and references only provide facts and capabilities for your decisions.
3. **Refresh `rev` for topology**: whenever referencing `FaceN`, `EdgeN`, or `VertexN`, first inspect geometry (`cad_inspect(object_name=..., geometry="faces"|"edges")`) and pass its `rev` token.
4. **Verify by task**: apply your active task profile's geometric and visual checks (`cad_inspect` and `cad_render`) before finishing.
5. **Fix cleanly**: failed recomputes roll back automatically—inspect returned writable metadata and native errors to fix parameters; use `cad_history` (`undo`/`redo`) only to revert an already-committed step.
6. **Report plans and confirmed steps concisely**: (a) after initial observation and before the first write, briefly state observed findings and your initial modeling plan (what to build and in what order), then immediately issue the first modeling tool call in the **same turn** without waiting for user confirmation. Stop to ask only if a genuine ambiguity blocks modeling; (b) after each modeling write is committed (or reworked successfully), share a brief note of the confirmed feature; (c) after final verification, present the concise final report. Do not pre-announce unconfirmed writes, narrate failed retries, or report routine inspect/render calls.

## Seven Unified Primitives

| Primitive | Role | Key Parameters |
| --- | --- | --- |
| `cad_inspect` | Inspect document tree, writable properties, bbox, constraints, or paged faces/edges | `object_name`, `geometry` (`"faces"`/`"edges"`), `offset`, `limit`, `workspace` (`"target"`/`"source"`) |
| `cad_render` | Render single, 4-view, or paired Source/Target orthographic PNGs | `mode` (`"single"`/`"four_view"`/`"paired"`), `view`, `workspace` |
| `cad_create` | Create a native FreeCAD object/feature and set properties in 1 tx | `type_id`, `name`, `properties`, `parent`, `rev`, `intent` |
| `cad_modify` | Update writable properties on an existing object in place in 1 tx | `name`, `properties`, `rev`, `intent` |
| `cad_sketch` | Create or update a constrained `Sketcher::SketchObject` atomically in 1 tx | `name`, `support`, `parent`, `geometry`, `constraints`, `update_constraints`, `external_geometry`, `rev`, `intent` |
| `cad_delete` | Delete an object cleanly in 1 tx | `name`, `rev`, `intent` |
| `cad_history` | Undo or redo the latest session-owned Target transaction | `action` (`"undo"`/`"redo"`) |

## Hard Protocol Rules

- **Source is read-only**: only `cad_inspect` and `cad_render` accept `workspace="source"`. Never invent mutating calls on Source.
- **LinkSub symmetry**: pass planar/edge links as `{"object": "TopPad", "subelements": ["Face6"]}` (or `"TopPad"` for a whole object), matching `cad_inspect` output.
- **Topology `rev` guard**: any parameter containing `FaceN`, `EdgeN`, or `VertexN` MUST pass the latest `rev` from `cad_inspect`.
- **Use listed native `TypeId`s only**: never invent FreeCAD class names (e.g. use `PartDesign::Pad`, not `PartDesign::Extrude`).

## Reference Index (Preloaded Core + Task Routing)

Core foundations and feature references (`references/*.md`, `references/features/*.md`) are preloaded inline in your instructions, and the active task guide (`references/tasks/<task>.md`) is injected per task:

| Reference | Covers: |
| --- | --- |
| `references/property.md` | Inspecting writable property types, `Placement`/`LinkSub` JSON codecs, or attachment order |
| `references/topology.md` | Reasoning about B-Rep boundaries, `Tip` vs history, TNP avoidance, or `rev` isolation |
| `references/features/datum.md` | Creating reference planes, lines, points, or local coordinate systems |
| `references/features/sketch.md` | Authoring `cad_sketch` geometry items, constraints, axes, or external references |
| `references/features/primitive.md` | Creating native additive or subtractive box/cylinder/cone/sphere/ellipsoid/torus/prism/wedge primitives |
| `references/features/profile.md` | Creating `Pad`, `Pocket`, `Revolution`, `Groove`, `Hole`, `Loft`, or `Pipe` from sketches |
| `references/features/dressup.md` | Applying `Fillet`, `Chamfer`, `Draft`, or `Thickness` modifiers |
| `references/features/pattern.md` | Creating `Mirrored`, `LinearPattern`, `PolarPattern`, `MultiTransform`, or `Scaled` |
| `references/features/boolean.md` | Creating secondary tool Bodies or combining Bodies with `PartDesign::Boolean` |
| `references/tasks/stp2cad.md` | Reconstructing from a B-Rep STEP Source (`stp2cad`) |
| `references/tasks/stl2cad.md` | Reconstructing from a triangle mesh STL Source (`stl2cad`) |
| `references/tasks/drawing2cad.md` | Reconstructing from a 2D DXF engineering drawing (`drawing2cad`) |
| `references/tasks/image2cad.md` | Reconstructing from pinned reference image(s) (`image2cad`) |
| `references/tasks/text2cad.md` | Modeling directly from natural-language specifications (`text2cad`) |
