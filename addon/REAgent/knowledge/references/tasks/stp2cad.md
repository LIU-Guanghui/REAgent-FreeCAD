Read when: Reconstructing from a B-Rep STEP Source (`stp2cad`).

## Task Strategy (`stp2cad`)

1. Survey the Source tree with `cad_inspect(workspace="source")` and the overall shape with `cad_render(workspace="source", mode="four_view")`. Take dimensions from targeted B-Rep `cad_inspect` queries rather than guessing them from renders.
2. Reported bounds can extend beyond a trimmed face, and local geometry at transitions or trimmed boundaries can underestimate the parent profile. Use continuity, adjacency, and measured spans to infer design intent and build an editable feature tree.

## Self-check & Verification (`stp2cad`)

- Use `cad_verify` to check Target model health, overall B-Rep agreement with Source, and where residual differences remain. Judge equivalence by 3D geometry rather than face/edge counts or surface splits, and choose `cad_inspect` measurements that could confirm or explain residual differences.
- Use `cad_render(mode="paired", view="four_view")` to compare Source and Target at a common scale when available. Choose a `cad_render(mode="single", view=...)` angle when it could expose a mismatch obscured in the overview.
- Report measured agreement, remaining geometric or parametric approximations, and assumptions about design intent that the available evidence could not confirm.
