Read when: Inspecting writable property types, `Placement`/`LinkSub` JSON codecs, or property ordering.

## Live Property Reflection (`cad_inspect`)

Never guess property spellings or enumeration strings. Read them live:

- **Document tree**: `cad_inspect()` returns current `rev` and `objects` (including each `Body`'s current `tip`); inspect a `Body` by name to see its ordered `group`.
- **Bounded geometry queries**: `cad_inspect(object_name=..., geometry="faces"|"edges", region=..., offset=0, limit=...)` supports local `region` filtering and pagination (`total`, `offset`, `items`) on large B-Rep solids.
- **Writable metadata**: `cad_inspect(object_name="BaseBox")` returns every writable property with its FreeCAD `type`, current JSON `value`, `doc` hint, and `enum` list when `App::PropertyEnumeration`.
- **Self-correction**: passing an unknown property or illegal enum string to `cad_create` / `cad_modify` cleanly rolls back and returns `writable_properties` or `allowed` enum options.

## Symmetric JSON Property Codecs

Values read via `cad_inspect` can be written back identically into `cad_create` or `cad_modify`:

- `App::PropertyLength` / `Distance` / `Angle` / `Quantity`: numeric millimeter or degree float (e.g. `15.0`).
- `App::PropertyVector`: `[x, y, z]` numeric list.
- `App::PropertyLink`: `"Sketch"` (or `null` when clearing).
- `App::PropertyLinkList`: `["BodyTool1", "BodyTool2"]`.
- `App::PropertyStringList`: `["XZ_Plane"]`.
- `App::PropertyLinkSub`: `{"object": "TopPad", "subelements": ["Face6"]}` (pass `subelements: []` or omit for whole object).
- `App::PropertyLinkSubList`: `[{"object": "TopPad", "subelements": ["Edge19", "Edge20"]}]`.
- `App::PropertyPlacement`: `{"position": [x, y, z], "axis": [ax, ay, az], "angle_deg": deg}`.

## Property Ordering

Within a single `cad_create` or `cad_modify` transaction, the host applies `AttachmentSupport` before `MapMode` and replays properties that are temporarily read-only until a controlling mode property in the same call unlocks them, so dependent properties can be passed together.
