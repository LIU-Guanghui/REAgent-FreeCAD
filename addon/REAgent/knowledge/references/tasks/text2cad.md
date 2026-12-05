Read when: Modeling directly from natural-language specifications (`text2cad`).

## Task Strategy (`text2cad`)

1. **Decompose requirements**: extract every stated shape, exact dimension, quantity, hole/pattern count, relative position, and constraint from the user request before creating objects.
2. **Clean parametric defaults**: for minor geometric details explicitly delegated by the user, choose simple, well-proportioned native parameters; for ambiguities that materially alter form or function (e.g. conflicting dimensions or unspecified critical wall/bore sizes), ask the user concisely.
3. **Structured single-Body construction**: name and organize the feature tree cleanly so later parameter edits in FreeCAD GUI propagate predictably.

## Verification & Delivery Rules (`text2cad`)

- **Requirement-by-requirement check**: call `cad_inspect()` and `cad_inspect(object_name=...)` to verify final `Body` `bbox.size_mm`, feature counts (e.g. pattern `Occurrences`, hole `Diameter`/`Depth`), and `State` validity (zero `Invalid`/`Error` objects).
- **Visual sanity check.** Use `cad_render(mode="four_view")` to verify the intended geometry and check for floating solids or inverted pockets. Add a targeted `single` view only for an obscured region, using `back`, `bottom`, or an octant view `iso_x{p|m}_y{p|m}_z{p|m}` that shows the region.
- **Final report**: map each stated requirement to actual measured Target features/`bbox.size_mm`, and list any delegated defaults or items pending user confirmation.
