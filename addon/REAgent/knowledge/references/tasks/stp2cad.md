Read when: Reconstructing from a B-Rep STEP Source (`stp2cad`).

## Task Strategy (`stp2cad`)

1. Survey the Source tree with `cad_inspect(workspace="source")` and the overall shape with `cad_render(workspace="source", mode="four_view")`. Use targeted `cad_inspect` queries to measure the relevant B-Rep boundaries.
2. Equivalent geometry can have different face and edge partitions, and reported bounds can extend beyond a trimmed face. Use continuity, adjacency, and measured spans to infer design intent and build an editable feature tree.

## Self-check & Verification (`stp2cad`)

- Use `cad_verify` to check Target model health, overall B-Rep agreement with Source, and where residual differences remain. Choose `cad_inspect` measurements that could confirm or explain those differences.
- Use `cad_render(mode="paired", view="four_view")` to compare Source and Target at a common scale when available. Choose a `cad_render(mode="single", view=...)` angle when it could expose a mismatch obscured in the overview.
- Report measured agreement, remaining geometric or parametric approximations, and assumptions about design intent that the available evidence could not confirm.
