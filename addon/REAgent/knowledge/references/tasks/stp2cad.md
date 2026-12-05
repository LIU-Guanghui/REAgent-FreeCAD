Read when: Reconstructing from a B-Rep STEP Source (`stp2cad`).

## Task Strategy (`stp2cad`)

1. **Global inspection first.** Before modeling, inspect the Source tree with `cad_inspect(workspace="source")` and capture `cad_render(workspace="source", mode="four_view")`. The four views cover `front`, `right`, `top`, and `isometric` (`+X, -Y, +Z`). Add a targeted Source `single` view only for an obscured back, bottom, or oblique feature that still needs evidence after B-Rep inspection.
2. **Measure exact B-Rep primitives**: call `cad_inspect(object_name="Source", geometry="faces"|"edges", workspace="source")` to read plane normals/centers, cylinder axes/radii, and edge lengths/arcs directly from exact topology—if output is large or clipped, paginate with `offset` and `limit` (`total` shows full count) rather than repeating the same unpaged call, and never guess dimensions from renders.
3. **Infer parametric history**: reconstruct a clean, minimal, editable feature tree in Target rather than decomposing into excessive tiny steps; note fillets/cuts may hide earlier construction boundaries.

## Verification & Delivery Rules (`stp2cad`)

- **Geometric & visual check.** Compare Target `bbox.size_mm` and key feature dimensions (hole diameters, heights, radii, coaxial offsets) against Source via `cad_inspect` and compare their appearance with `cad_render(mode="paired", view="four_view")`. Skip extra single views when the four views and B-Rep inspection confirm every feature. Use a targeted paired view only for an obscured back, bottom, or oblique feature, choosing an octant view `iso_x{p|m}_y{p|m}_z{p|m}` when it reveals the feature.
- **Equivalence criteria**: differing face/edge counts or analytic vs B-Spline internal splits do NOT invalidate a match; trimmed `BoundBox` limits can be loose, so check key oriented feature spans directly.
- **Final report**: list verified key dimensions, any remaining geometric or parametric differences/approximations, and unresolved questions.
