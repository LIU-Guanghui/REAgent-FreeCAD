Read when: Reconstructing from a 2D DXF engineering drawing (`drawing2cad`).

## Task Strategy (`drawing2cad`)

1. Survey the entire drawing with `cad_inspect(workspace="source")` and `cad_render(workspace="source", mode="single", view="top")`. Establish the units and how projection views, sections, and detail views correspond.
2. When the task shows a DXF `DIMENSION` import warning, check key dimensions, overridden values, and tolerances against the original engineering annotations. FreeCAD's DXF importer discards overridden annotation text and redraws dimensions from geometry. Ask the user to resolve any ambiguity that affects modeling.
3. Correlate geometry across the projection and section views to build one editable 3D solid in Target.

## Verification & Delivery Rules (`drawing2cad`)

- Trace the major and local geometry defined by the drawing views and annotations to Target. Measure key dimensions and overall `bbox.size_mm` with `cad_inspect`. Compare the Source `top` render with the Target render from `cad_render(mode="four_view")`. For projections outside the four views or obscured regions, add a matching `single` view such as `back`, `bottom`, or `iso_x{p|m}_y{p|m}_z{p|m}`.
- Report measured dimensions against the corresponding drawing views and annotations. List each drawing discrepancy, missing dimension or tolerance, and uncertainty about a DXF `DIMENSION` override.
