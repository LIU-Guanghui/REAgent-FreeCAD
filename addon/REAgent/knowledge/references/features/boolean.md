Read when: Creating secondary tool Bodies or combining Bodies with `PartDesign::Boolean`.

## Supported Container & Boolean `TypeId`s (`2` Types via `cad_create`)

| Role | Native `TypeId` | Key Writable Properties |
| --- | --- | --- |
| Parametric solid container | `PartDesign::Body` | `Placement`, `AllowCompound` (`Tip` is read-only, maintained by PartDesign) |
| Multi-Body CSG combine | `PartDesign::Boolean` | `Type` (`"Fuse"`, `"Cut"`, `"Common"`), `Group` (ordered list of tool `PartDesign::Body` names) |

## Practical Usage Notes

- **Preserve editable tool histories**: when two sub-components are best modeled independently before uniting or cutting, build each sub-component cleanly inside its own `PartDesign::Body`, then apply `PartDesign::Boolean` inside the receiving Body (`parent="Body"`).
- **Specify tool Bodies explicitly**: `Group` lists tool `PartDesign::Body` names (never the receiving Body itself).
- **Diagnosing boolean failures**: if recompute fails, inspect both operand Bodies via `cad_inspect` for coplanar grazing faces, missing material contact, or invalid shapes before altering parameters.
