Read when: Reconstructing from a B-Rep STEP Source (`stp2cad`).

## Task Strategy (`stp2cad`)

1. Before modeling, inspect the Source tree with `cad_inspect(workspace="source")` and survey the overall shape with `cad_render(workspace="source", mode="four_view")`. Add a directed Source `single` view as needed for back, bottom, or oblique regions obscured in the four views.
2. Take dimensions directly from the exact B-Rep face and edge geometry with `cad_inspect(object_name="Source", geometry="faces"|"edges", workspace="source")`. Page through long results with `offset` and `limit`.
3. Distinguish underlying surfaces from semantic features. A feature can span multiple faces or edges, and independent features can share a plane, axis, or radius. Use boundary extents, adjacency, geometric continuity, and visible shape together to determine which geometry belongs to each feature and how far it extends. Local geometry at transitions or trimmed boundaries can underestimate the parent profile.
4. Infer a minimal, editable parametric feature tree from the Source geometry.

## Verification & Delivery Rules (`stp2cad`)

- For every major and local feature, choose the `cad_inspect` measurements and `cad_render` views most likely to expose a discrepancy in presence, size, orientation, or boundary relationships. Compare the overall `bbox.size_mm` and key oriented spans. Use `cad_render(mode="paired", view="four_view")` to compare shapes and add directed `back`, `bottom`, or `iso_x{p|m}_y{p|m}_z{p|m}` views as needed for obscured regions.
- Equivalent shapes can differ in face or edge counts or in how they are split into analytic and B-Spline surfaces. A trimmed face's `BoundBox` can extend beyond its geometry, so measure key spans along the relevant directions.
- Report verified geometry and dimensions, any remaining geometric or parametric differences or approximations, and unresolved questions.
