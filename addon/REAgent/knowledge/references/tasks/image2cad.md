Read when: Reconstructing from pinned reference image(s) (`image2cad`).

## Task Strategy (`image2cad`)

1. **Analyze pinned images**: study all pinned reference images attached to the initial prompt (preserved across compaction) for overall silhouette, symmetry, feature proportions, through-holes, bosses, ribs, and blends.
2. **Respect scale & perspective**: no Source CAD file exists. Only transfer an explicit numeric dimension across geometry sharing a clear common scale/plane; account for camera perspective foreshortening and hidden back/bottom faces.
3. **Handle unknown scale conservatively**: if absolute physical scale or critical occluded dimensions are missing and unspecified by the user prompt, ask the user for clarification—or if instructed to proceed, state a clean baseline scale explicitly as an unconfirmed assumption.

## Verification & Delivery Rules (`image2cad`)

- **Visual viewpoint matching**: render Target with a matched `cad_render(mode="single", view=...)` (orthogonal view or octant corner `iso_x{p|m}_y{p|m}_z{p|m}`, e.g. `iso_xp_ym_zp`) closely approximating the reference photograph's angle, plus `cad_render(mode="four_view")` (and extra `single` views if needed) to verify silhouette, relative ratios, and overall 3D placement against the pinned image(s).
- **Explicit check**: verify any user-supplied dimensions cleanly via `cad_inspect(object_name=...)` and `bbox.size_mm`.
- **Final report**: state verified user-specified dimensions, estimated proportions, and concealed back/internal geometry assumptions explicitly.
