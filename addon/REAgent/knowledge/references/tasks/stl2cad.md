Read when: Reconstructing from a triangle mesh STL Source (`stl2cad`).

## Task Strategy (`stl2cad`)

1. **Units & mesh bounds**: interpret STL coordinates strictly as **millimetres**. Read `cad_inspect(workspace="source")` first to obtain exact `Mesh.BoundBox` (`min`, `max`, `size_mm`) and `facets` count.
2. **Visual & silhouette analysis.** Use the mesh bounds and silhouettes from `cad_render(workspace="source", mode="four_view")` to identify primary solids, symmetry axes, pockets, through-holes, and chamfers or fillets. Add a targeted Source `single` view only for an obscured back or bottom feature or a hidden cavity opening.
3. **Analytic feature inference**: recover clean, editable analytic native features aligned cleanly to mesh extrema—avoid reproducing triangle facets.

## Verification & Delivery Rules (`stl2cad`)

- **Bounds & paired render check.** Compare Target `bbox.size_mm` from `cad_inspect` with Source `Mesh.BoundBox`. Use `cad_render(mode="paired", view="four_view")` to compare silhouettes and key hole and wall proportions. Add a targeted `single` or `paired` view only for an obscured back or bottom feature or a hidden cavity opening. Choose the `back`, `bottom`, or octant view `iso_x{p|m}_y{p|m}_z{p|m}` that shows the feature.
- **Mesh uncertainty**: flat bounding-box equality alone does not prove internal cutouts or fillets match; note explicitly any dimensions inferred from polygon tessellation (e.g. chordal approximation on circular holes or subtle radii) and any unverified internal assumptions.
- **Final report**: cite Target `bbox.size_mm` vs STL `BoundBox`, paired visual checks, parametric construction summary, and mesh approximation limits.
