Read when: Reconstructing from a 2D DXF engineering drawing (`drawing2cad`).

## Task Strategy (`drawing2cad`)

1. **Whole-sheet survey**: inspect Source (`cad_inspect(workspace="source")`) and render top orthographic view (`cad_render(workspace="source", mode="single", view="top")`) to understand part layout, units, projection views, section cuts, and detail callouts.
2. **DXF `DIMENSION` warning discipline**: if the task context reported `dxf_dimension_entities` warnings, note that FreeCAD's DXF importer discards overridden callout text and reconstructs annotations from geometry—`cad_render(workspace="source")` shows geometry-derived annotations rather than original overrides. Cross-check carefully and ask the user before assuming conflicting or ambiguous dimensions/tolerances.
3. **2D-to-3D reconstruction**: combine orthographic views cleanly into one editable 3D solid in Target, verifying wall thicknesses, hole depths, and coaxial alignment across views.

## Verification & Delivery Rules (`drawing2cad`)

- **View & dimension audit.** Cross-check key Target features and overall `bbox.size_mm` against the DXF drawing using `cad_inspect`. Compare the Source `top` view (`cad_render(workspace="source", mode="single", view="top")`) with Target `cad_render(mode="four_view")`. Add a targeted `single` view only if the drawing includes a back, bottom, or oblique projection outside the four views. Use `iso_x{p|m}_y{p|m}_z{p|m}` for a matching octant view.
- **Ambiguity & tolerances**: explicitly report any drawing discrepancy, missing depth/tolerance, or DXF `DIMENSION` override uncertainty rather than silently guessing unverified engineering callouts.
- **Final report**: summarize modeled 3D features mapped to drawing views, verified millimeter dimensions, and unresolved drawing items.
