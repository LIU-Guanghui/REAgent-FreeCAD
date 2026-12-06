Read when: Applying `Fillet`, `Chamfer`, `Draft`, or `Thickness` edge/face modifiers.

## Supported Dress-Up `TypeId`s (`4` Types via `cad_create`)

Dress-up features modify edges or faces of the Body's current `Tip` via `Base` (`{"object": "Predecessor", "subelements": ["Edge1", ...]}` or `["Face1", ...]`). Because `FaceN`/`EdgeN` are used, **always pass current `rev`**.

| Modifier | Native `TypeId` | Key Writable Properties |
| --- | --- | --- |
| Constant-radius edge round | `PartDesign::Fillet` | `Base` (`EdgeN` subelements), `Radius` (>0, strictly bounded by neighboring geometry), `UseAllEdges` (`false` preferred) |
| Edge bevel | `PartDesign::Chamfer` | `Base` (`EdgeN` subelements), `ChamferType` (`"Equal distance"`, `"Two distances"`, `"Distance and Angle"`), `Size`, `Size2`, `Angle`, `FlipDirection` |
| Face release taper | `PartDesign::Draft` | `Base` (`FaceN` subelements), `NeutralPlane`, `PullDirection`, `Angle` (deg), `Reversed` |
| Shell / hollow wall | `PartDesign::Thickness` | `Base` (opening `FaceN` subelements), `Value` (wall thickness mm), `Mode` (`"Skin"`, `"Pipe"`, `"RectoVerso"`), `Join` (`"Arc"`, `"Intersection"`), `Reversed`, `MakeThicknessInwards` |

## Practical Usage Notes

- **Order last**: apply `Fillet`, `Chamfer`, and `Draft` after primary additive/subtractive solids to minimize edge-renumbering fragility and blend failures.
- **Explicit subelements**: never pass invalid or missing edge/face indices; verify exact `EdgeN`/`FaceN` via `cad_inspect(object_name="Predecessor", geometry="edges"|"faces")`.
- **Distinct `Fillet` vs `Chamfer` fields**: `Fillet` uses `Radius`; `Chamfer` uses `Size` (not `Radius`).
- If a dress-up fails, verify the selected `EdgeN`/`FaceN`, avoiding seam or unrelated edges. Check size limits imposed by adjacent geometry, the usable fillet radius, and the opening faces and inward/outward direction for `Thickness`.
