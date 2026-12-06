Read when: Reconstructing from pinned reference image(s) (`image2cad`).

## Task Strategy (`image2cad`)

1. Examine all original reference images pinned to the initial user message and retained across compaction. Identify the overall silhouette, symmetry, local details, and relative proportions.
2. Transfer a supplied numeric dimension only within a plane with a known common scale. Account for perspective distortion and occlusion.
3. Ask the user to clarify an unknown absolute scale or a critical obscured dimension. If the user directs you to proceed, state the scale or dimension assumed for the model.

## Verification & Delivery Rules (`image2cad`)

- Verify each exact dimension given by the user with `cad_inspect`, including `bbox.size_mm` for overall size. Report the measured values against those requirements.
- Compare image-derived shapes and proportions to the reference images with `cad_render(mode="single", view=...)` using the closest orthogonal or `iso_x{p|m}_y{p|m}_z{p|m}` angle. Supplement that comparison with `cad_render(mode="four_view")` to check overall form. Report image-derived geometry and proportions as estimates.
- Cross-check assumptions about unseen back or internal geometry against any other supplied views or explicit requirements. List assumptions that remain unverified.
