Read when: Modeling directly from natural-language specifications (`text2cad`).

## Task Strategy (`text2cad`)

1. Before modeling, extract every explicit constraint on geometry, dimensions, quantities, and relative positions from the user's request.
2. Choose simple native parameters for minor choices the user explicitly delegates. Ask the user to resolve missing or conflicting requirements that affect form or function before modeling.
3. Use one `Body` with clearly named and organized features so edits to driving parameters propagate predictably.

## Verification & Delivery Rules (`text2cad`)

- Verify each requirement against the finished `Body`. Measure its resulting geometry and overall `bbox.size_mm` with `cad_inspect`. Inspect the full feature tree to confirm zero `Invalid` or `Error` entries in its `State` values.
- Use `cad_render(mode="four_view")` to check actual visible geometry. Add directed `single` views using `back`, `bottom`, or `iso_x{p|m}_y{p|m}_z{p|m}` to reveal obscured regions. Look for unintended solids, incorrect orientations, or features whose intended effects are absent.
- Report measured results requirement by requirement, with any defaults chosen for delegated details and items awaiting confirmation.
