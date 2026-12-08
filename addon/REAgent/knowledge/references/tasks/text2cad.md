Read when: Modeling directly from natural-language specifications (`text2cad`).

## Task Strategy (`text2cad`)

1. Extract explicit constraints on geometry, dimensions, quantities, and relative positions from the original request and later revisions.
2. Confirm missing or conflicting requirements that affect form or function. Choose simple native parameters for minor choices the user delegates, record those assumptions, and keep the driving parameters editable.

## Self-check & Verification (`text2cad`)

- Run `cad_verify` before delivery to confirm overall model health and bounds, and choose `cad_inspect` measurements that could reveal a mismatch with each stated requirement.
- Use `cad_render(mode="four_view")` to check visible form. Use `cad_render(mode="hlr")` when hidden orthographic evidence could test a requirement, and choose `cad_render(mode="single", view=...)` when a directed view could expose a mismatch.
- Report the evidence and result for each requirement, including any approximations, delegated choices, and assumptions that remain unconfirmed.
