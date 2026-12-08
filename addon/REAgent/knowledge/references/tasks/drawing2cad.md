Read when: Reconstructing from a 2D DXF engineering drawing (`drawing2cad`).

## Task Strategy (`drawing2cad`)

1. Survey the full drawing with `cad_inspect(workspace="source")` and `cad_render(workspace="source", mode="single", view="top")`. Establish units and correlate dimensions, tolerances, projections, sections, and detail views.
2. When import warns about DXF dimension annotations, compare the reconstructed annotations with the original drawing. Imported values can differ from the original annotation text. Ask the user to resolve discrepancies that affect the model.

## Self-check & Verification (`drawing2cad`)

- Run `cad_verify` before delivery to confirm overall model health and bounds, and choose `cad_inspect` measurements that could expose a mismatch with explicit drawing dimensions (using nominal values for toleranced callouts).
- Compare the DXF `top` view with the corresponding projections and hidden geometry from Target `cad_render(mode="hlr")`. Check orientation and overall form with `cad_render(mode="four_view")`. Choose `cad_render(mode="single", view=...)` when another angle could test an unresolved interpretation.
- Report confirmed measurements against their original annotations, any dimensions inferred from the views, and unresolved conflicts or assumptions.
