Read when: Reconstructing from a B-Rep STEP Source (`stp2cad`).

## Task Strategy (`stp2cad`)

1. Survey the Source tree with `cad_inspect(workspace="source")` and the overall shape with `cad_render(workspace="source", mode="four_view")`. Take dimensions from targeted B-Rep `cad_inspect` queries rather than guessing from renders, narrowing to local `region` queries on dense models instead of paginating the whole solid into context. Use the global geometry summary from `cad_inspect` (solid/shell/face counts, volume, and surface type distribution) to identify multiple solids, complex curved surfaces, or occluded internal structure early.
2. Reported bounds can extend beyond a trimmed face, local geometry at transitions or trimmed boundaries can underestimate the parent profile, and a local query returns only candidates in that object's coordinate frame. Use continuity, adjacency, and measured spans to infer editable design intent, widening the region or taking independent evidence if measurements are inconclusive.

## Self-check & Verification (`stp2cad`)

- Use `cad_verify` to check Target model health, overall B-Rep agreement with Source, and where residual differences remain. Strong overall agreement can still mask localized errors: judge equivalence by 3D geometry rather than face/edge counts or surface splits, follow reported discrepancy locations back to local `cad_inspect` queries on both Source and Target, and distinguish unintended defects from intentional user-requested revisions. Prefer world-coordinate bounding-box `min`/`max` limits rather than centroids to check and correct global pose, orientation, or mirror errors before tuning local differences.
- Use `cad_render(mode="paired", view="four_view")` to compare Source and Target at a common scale when available. Choose a `cad_render(mode="single", view=...)` angle when it could expose a mismatch obscured in the overview.
- Report measured agreement, any intentional deviations from Source, remaining geometric or parametric approximations, and assumptions about design intent that the available evidence could not confirm.
