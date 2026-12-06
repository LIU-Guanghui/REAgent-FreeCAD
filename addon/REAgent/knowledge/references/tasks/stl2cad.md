Read when: Reconstructing from a triangle mesh STL Source (`stl2cad`).

## Task Strategy (`stl2cad`)

1. Interpret STL coordinates in millimetres. Start with `cad_inspect(workspace="source")` and read the `Mesh.BoundBox` extents and `facets` count from the Source object's `bbox`.
2. Use the mesh bounds and `cad_render(workspace="source", mode="four_view")` to identify the overall structure, symmetries, and local geometry. Add directed Source `single` views as needed for obscured regions.
3. Infer clean, editable native analytic features from the mesh. Use the triangles solely as discretized evidence of the underlying shape.

## Verification & Delivery Rules (`stl2cad`)

- Anchor absolute scale to the Source `Mesh.BoundBox` and measurable feature spans on the mesh. Compare these with the Target `bbox.size_mm` and corresponding spans measured by `cad_inspect`.
- Compare silhouettes and relative proportions with `cad_render(mode="paired", view="four_view")`. For obscured regions, add a directed `back`, `bottom`, or `iso_x{p|m}_y{p|m}_z{p|m}` view as needed.
- Matching bounding boxes establish overall extents only. Check internal and local details with evidence specific to those regions. Report the dimensional and visual comparisons, the limits of approximation from the discretized mesh, and any assumptions about internal geometry that could not be observed directly.
