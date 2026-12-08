Read when: Reconstructing from a triangle mesh STL Source (`stl2cad`).

## Task Strategy (`stl2cad`)

1. Inspect Source mesh extents and facets with `cad_inspect(workspace="source")` and survey them with `cad_render(workspace="source", mode="four_view")`. STL carries no unit metadata. Interpret coordinates in millimetres and confirm scale if other evidence conflicts.
2. Treat triangle positions as discretized surface evidence. Chordal approximation can shift apparent dimensions on curved geometry, and occluded or unrepresented regions may be indeterminate. Infer editable geometry from consistent observations across the mesh.

## Self-check & Verification (`stl2cad`)

- Use `cad_verify` to check Target model health and B-Rep validity, then assess bidirectional surface deviation and whether the Source mesh is watertight.
- Use `cad_render(mode="paired", view="four_view")` to compare Source and Target at a common scale when available. Smooth analytic geometry and a discrete triangle mesh inevitably retain chordal deviation; choose `cad_inspect` measurements and `cad_render(mode="single", view=...)` angles that distinguish true reconstruction errors from mesh approximation, and rework only real geometric or feature discrepancies without degrading features to mimic facets.
- Report measured agreement, estimates limited by chordal approximation, and assumptions about occluded or unseen interior geometry that the mesh cannot confirm.
