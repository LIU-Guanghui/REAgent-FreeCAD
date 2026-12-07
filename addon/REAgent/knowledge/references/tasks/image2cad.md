Read when: Reconstructing from pinned reference images (`image2cad`).

## Task Strategy (`image2cad`)

1. Examine every pinned reference image. Compare the shared silhouette, proportions, and evidence of symmetry across the available viewpoints.
2. Account for perspective and occlusion. Transfer an exact dimension only within a plane with a known common scale. Ask the user to resolve uncertain scale or obscured geometry that materially affects the model.

## Self-check & Verification (`image2cad`)

- Run `cad_verify` before delivery to confirm overall model health and bounds, and use `cad_inspect` to check dimensions supplied by the user or supported by a known scale.
- Choose the closest `cad_render(mode="single", view=...)` angle to each reference and use `cad_render(mode="four_view")` for overall form. Look for mismatches in silhouette, proportions, or symmetry across the references.
- Report dimensions verified by measurement, proportions estimated from the images, and assumptions about occluded or unseen regions.
