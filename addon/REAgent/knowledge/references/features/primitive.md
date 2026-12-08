Read when: Creating native additive or subtractive primitive solids (`Box`, `Cylinder`, `Cone`, `Sphere`, `Ellipsoid`, `Torus`, `Prism`, `Wedge`).

## Supported Native Primitive `TypeId`s (`16` Types via `cad_create`)

Choose additive primitives (`PartDesign::Additive*`) to add stock, or subtractive primitives (`PartDesign::Subtractive*`) to remove stock inside the active `PartDesign::Body`:

| Family | Additive `TypeId` | Subtractive `TypeId` | Key Writable Dimension Properties |
| --- | --- | --- | --- |
| Box | `PartDesign::AdditiveBox` | `PartDesign::SubtractiveBox` | `Length`, `Width`, `Height` |
| Cylinder | `PartDesign::AdditiveCylinder` | `PartDesign::SubtractiveCylinder` | `Radius`, `Height`, `Angle` (`360`) |
| Cone | `PartDesign::AdditiveCone` | `PartDesign::SubtractiveCone` | `Radius1`, `Radius2`, `Height`, `Angle` (`360`) |
| Sphere | `PartDesign::AdditiveSphere` | `PartDesign::SubtractiveSphere` | `Radius`, `Angle1` (`-90`), `Angle2` (`90`), `Angle3` (`360`) |
| Ellipsoid | `PartDesign::AdditiveEllipsoid` | `PartDesign::SubtractiveEllipsoid` | `Radius1` (local Z), `Radius2` (local X), `Radius3` (local Y), `Angle1..3` |
| Torus | `PartDesign::AdditiveTorus` | `PartDesign::SubtractiveTorus` | `Radius1`, `Radius2`, `Angle1` (`-180`), `Angle2` (`180`), `Angle3` (`360`) |
| Prism | `PartDesign::AdditivePrism` | `PartDesign::SubtractivePrism` | `Polygon` (>=3 sides), `Circumradius`, `Height` |
| Wedge | `PartDesign::AdditiveWedge` | `PartDesign::SubtractiveWedge` | `Xmin`, `Xmax`, `Ymin`, `Ymax`, `Zmin`, `Zmax`, `X2min`, `X2max`, `Z2min`, `Z2max` |

## Practical Usage Notes

- **Position & orientation**: all primitives accept Body-local `Placement` (`{"position": [x, y, z], "axis": [ax, ay, az], "angle_deg": deg}`) and `AttachmentSupport` / `MapMode`.
- **Single-solid rule**: every subtractive primitive or subsequent additive primitive in a `Body` must leave one valid connected solid matching `Body.AllowCompound`/Tip rules.
- **Capability scope**: primitive dimension properties are driving parameters editable in place with `cad_modify`; use primitives when they directly express the geometry, and use `cad_sketch` with profile features for arbitrary 2D contours or complex profile constraints.
