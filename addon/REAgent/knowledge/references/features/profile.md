Read when: Creating `Pad`, `Pocket`, `Revolution`, `Groove`, `Hole`, `Loft`, or `Pipe` from sketches.

## Supported Profile-Driven Solid `TypeId`s (`9` Types via `cad_create`)

| Operation | Native `TypeId` | Key Writable Properties |
| --- | --- | --- |
| Linear extrusion add | `PartDesign::Pad` | `Profile`, `SideType` (`"One side"`, `"Two sides"`, `"Symmetric"`), `Type` (`"Length"`, `"UpToLast"`, `"UpToFirst"`, `"UpToFace"`), `Type2`, `Length`, `Length2`, `Reversed`, `UpToFace` |
| Linear extrusion cut | `PartDesign::Pocket` | `Profile`, `SideType` (`"One side"`, `"Two sides"`, `"Symmetric"`), `Type` (`"Length"`, `"ThroughAll"`, `"UpToFirst"`, `"UpToFace"`), `Type2`, `Length`, `Length2`, `Reversed`, `UpToFace` |
| Rotational add | `PartDesign::Revolution` | `Profile`, `ReferenceAxis`, `Angle`, `Angle2`, `Midplane`, `Reversed` |
| Rotational cut | `PartDesign::Groove` | `Profile`, `ReferenceAxis`, `Angle`, `Angle2`, `Midplane`, `Reversed` |
| Standard coaxial hole | `PartDesign::Hole` | `Profile`, `DepthType` (`"Dimension"`, `"ThroughAll"`), `Depth`, `Diameter`, `HoleCutType`, `HoleCutDiameter`, `HoleCutDepth`, `Threaded`, `ThreadType`, `Reversed` |
| Multi-section add | `PartDesign::AdditiveLoft` | `Profile` (start sketch), `Sections` (ordered `LinkSubList`/link list), `Ruled`, `Closed` |
| Multi-section cut | `PartDesign::SubtractiveLoft` | `Profile`, `Sections`, `Ruled`, `Closed` |
| Path sweep add | `PartDesign::AdditivePipe` | `Profile`, `Spine` (`{"object": ..., "subelements": [...]}` or sketch name), `Mode`, `Transition` |
| Path sweep cut | `PartDesign::SubtractivePipe` | `Profile`, `Spine`, `Mode`, `Transition` |

## Practical Usage Notes

- **Profile links**: pass `{"object": "MySketch", "subelements": []}` (or `"MySketch"`). Keep sketch contours closed without self-intersections; for `PartDesign::Hole`, sketch non-construction circle(s) centered at each hole axis and verify writable properties with `cad_inspect(object_name=...)`.
- **Axis links**: for `Revolution`/`Groove`, `ReferenceAxis` accepts `{"object": "MySketch", "subelements": ["V_Axis"]}`, `{"object": "MySketch", "subelements": ["H_Axis"]}`, or `{"object": "DatumLine", "subelements": []}`.
- **Checking enum options**: when unsure of exact `Type`, `ProfileBased` / `ThreadType` / `Transition`, or `Mode` enum spellings on `Pad`, `Hole`, or `Pipe`, create the object or inspect an existing feature via `cad_inspect(object_name=...)` to read its live `enum` lists.
- **Extrusion direction**: `Pad` extrudes along the sketch's `+normal` and `Pocket` cuts along `-normal` by default; set `Reversed: true` to flip.
- **Troubleshooting**: if a profile feature fails or a cut looks wrong, check contour closure, support plane, `Reversed` direction, depth mode, single-solid connectivity, and expected opening topology. If new features fail repeatedly for reasons unrelated to their own parameters, run `cad_verify` (`brep_validity`, `document_errors`) to check upstream features before retrying.
