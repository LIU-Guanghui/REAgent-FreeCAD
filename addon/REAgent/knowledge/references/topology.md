Read when: Reasoning about B-Rep boundaries, `Tip` vs history, TNP avoidance, or `rev` isolation.

## General B-Rep Topology Principles

- **Trimmed face vs carrier surface**: a `Face` is bounded by oriented wire loops; surface equations (`Plane`, `Cylinder`) extend infinitely, so infer actual bounds from edges/wires and adjacent faces rather than surface parameters alone.
- **Material normal & orientation**: determine outward material direction from topological orientation and material side, not surface normal direction alone.
- **Valid geometry boundaries**: a closed wire need not be planar or non-self-intersecting; a closed shell need not form a manifold solid; coincident vertex coordinates do not guarantee shared topology.
- **Seams and continuity**: inspect seam edges on cylindrical/toroidal/periodic faces before filleting or attaching sketches across boundaries.

## Body History & `Tip` Ownership

- A `PartDesign::Body` maintains a linear ordered feature history with one active `Tip`. Earlier feature shapes reflect intermediate states and may differ from `Body`'s visible final `Shape`.
- Writable predecessor references for new features belong to the Target `Body`'s current `Tip` or explicit Origin/Datum references—never pass Source object names into Target links.

## Avoiding the Topological Naming Problem (TNP) & `rev` Guards

- **Handles are transient**: `FaceN`, `EdgeN`, and `VertexN` index current tessellation/B-Rep order after the latest recompute, not permanent semantic IDs.
- **Datum-first modeling**: prefer mounting sketches to Origin planes (`"XY_Plane"`, `"XZ_Plane"`, `"YZ_Plane"`) or `Part::DatumPlane` offsets instead of generated solid faces when modeling deep multi-step trees; put `Fillet` / `Chamfer` / `Draft` near the end of the Body.
- **Refresh `rev` & reject drift**: pass latest `cad_inspect` `rev` whenever referencing `FaceN`/`EdgeN`/`VertexN`; never guess an adjacent handle if one fails.
  Identify or verify edges and faces by geometric features (axis, radius, position), and recheck affected downstream topology and feature states after in-place parameter edits.
- **Explicit edge sets**: specify only intended edges when creating dress-ups; tangent propagation or matching face areas do not imply all edges share the same parameter.
- **Undo isolation**: `cad_history` (`undo`/`redo`) only acts when the document's top stack entry carries the current REAgent session prefix, keeping manual GUI edits safe.
