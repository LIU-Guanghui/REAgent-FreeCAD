Read when: Reconstructing from a triangle mesh STL Source (`stl2cad`).

## Task Strategy (`stl2cad`)

1. Inspect Source mesh extents with `cad_inspect(workspace="source")` and survey the shape with `cad_render(workspace="source", mode="four_view")`. STL carries no unit metadata; interpret coordinates in millimetres and confirm scale if other evidence conflicts. Use the global mesh statistics (facet/point counts, area, and watertightness) to gauge overall scale.
2. When coordinate evidence is needed, use `cad_inspect` to sample Source mesh triangles selectively within targeted local regions rather than scanning the whole mesh or inferring overall form from a single triangle. Treat triangle positions as discretized surface evidence affected by chordal approximation on curved geometry, infer editable features from consistent observations across regions, and keep occluded or unrepresented regions explicitly uncertain.

## Self-check & Verification (`stl2cad`)

- Use `cad_verify` to check Target model health and B-Rep validity, then assess bidirectional surface deviation and whether the Source mesh is watertight. Strong overall agreement can still hide localized errors: follow reported deviation locations back to targeted `cad_inspect` measurements on Source mesh and Target geometry. Use bounding-box `min`/`max` limits rather than centroids to calibrate global pose and orientation first, then investigate local deviations.
- Use `cad_render(mode="paired", view="four_view")` to compare Source and Target at a common scale when available. Smooth analytic geometry and a discrete triangle mesh inevitably retain chordal deviation; choose targeted `cad_inspect` measurements and `cad_render(mode="single", view=...)` angles that distinguish true reconstruction defects or intentional user revisions from mesh approximation, and rework only real discrepancies without degrading features to mimic facets.
- Report measured agreement, intentional deviations from Source, estimates limited by chordal approximation, and assumptions about occluded or unseen interior geometry that the mesh cannot confirm.
