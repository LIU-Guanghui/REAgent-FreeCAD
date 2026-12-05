Read when: Creating `Mirrored`, `LinearPattern`, `PolarPattern`, `MultiTransform`, or `Scaled` features.

## Supported Transformation `TypeId`s (`5` Types via `cad_create`)

All five transformation features repeat or transform explicit `Originals` (one or more predecessor features in the same `PartDesign::Body`).

| Transformation | Native `TypeId` | Key Writable Properties |
| --- | --- | --- |
| Planar mirror | `PartDesign::Mirrored` | `Originals` (feature list), `MirrorPlane` (`"XY_Plane"`, `"XZ_Plane"`, `"YZ_Plane"`, or `{"object": "DatumPlane", "subelements": []}`) |
| Linear array | `PartDesign::LinearPattern` | `Originals`, `Direction`, `Length`, `Occurrences`, `Reversed` |
| Circular array | `PartDesign::PolarPattern` | `Originals`, `Axis` (`"X_Axis"`, `"Y_Axis"`, `"Z_Axis"`, `DatumLine`, or sketch edge), `Angle` (total deg), `Occurrences`, `Reversed` |
| Chained transform | `PartDesign::MultiTransform` | `Originals`, `Transformations` (`PropertyLinkList` of component `Mirrored`/`LinearPattern`/`PolarPattern`/`Scaled` objects) |
| Feature scaling | `PartDesign::Scaled` | `Originals`, `Factor` (>0) |

## Practical Usage Notes

- **Direction / Axis references**: check exact accepted direction or plane `LinkSub` syntax by inspecting the created transformation with `cad_inspect(object_name=...)`.
- **Single-solid overlap**: patterned instances should fuse cleanly onto or cut cleanly within the Body base stock without leaving disconnected floating solids.
- **Dress-up separation**: pattern primary features before applying cosmetic edge fillets, unless the blend itself must repeat with the feature.
