# Plugins

Plugins let users add typed coverage for proprietary message types without
forking `mcap-lancedb`.

## When to Write a Plugin

Write a plugin when:

- your schema decodes but lands in `custom`,
- you need a first-class typed column for filtering or training,
- your payload has a parallel byte column,
- a built-in structural matcher routes your schema in a way you want to
  override.

Do not write a plugin when raw preservation is enough. `raw_payload` already
keeps bytes for unknown messages.

## Entry Point

Register builders under the `mcap_lancedb.builders` entry-point group:

```toml
[project.entry-points."mcap_lancedb.builders"]
acme = "acme_lance_plugin:builders"
```

The entry point may return:

- a `BuilderPlugin`,
- an iterable of `BuilderPlugin` objects,
- a zero-argument callable returning either.

## BuilderPlugin Fields

| Field | Meaning |
|---|---|
| `column` | Typed column name to add or route into. |
| `arrow_type` | PyArrow type for the struct column. |
| `builder` | Function that turns decoded messages into a `StructArray`. |
| `schema_names` | Exact MCAP schema names routed to this builder. |
| `blob_column` | Optional parallel payload column. |
| `matcher` | Optional structural predicate for fallback matching. |
| `nullable` | Whether the new column is nullable. |

## Minimal Example

```python
import pyarrow as pa

from mcap_lancedb import BuilderPlugin


def build_steering(messages):
    return pa.StructArray.from_arrays(
        [
            pa.array([m.get("angle_rad") for m in messages], type=pa.float32()),
            pa.array([m.get("torque_nm") for m in messages], type=pa.float32()),
        ],
        names=["angle_rad", "torque_nm"],
    )


builders = [
    BuilderPlugin(
        column="steering",
        arrow_type=pa.struct(
            [
                pa.field("angle_rad", pa.float32()),
                pa.field("torque_nm", pa.float32()),
            ]
        ),
        builder=build_steering,
        schema_names=("acme.SteeringSnapshot",),
    )
]
```

See `examples/acme_plugin/` for a complete installable plugin package.

## Discovery

The CLI discovers plugins by default. Disable discovery with:

```bash
mcap-lancedb ingest drive.mcap ./drives.lance --no-plugins
```

Python callers can choose deterministic behavior:

```python
from mcap_lancedb import ingest

ingest("drive.mcap", "./drives.lance", plugins=[])       # no plugins
ingest("drive.mcap", "./drives.lance", plugins=my_list)  # explicit plugins
ingest("drive.mcap", "./drives.lance")                   # auto-discover
```

## Agent Notes

Agents modifying plugin behavior should update:

- `src/mcap_lancedb/plugins.py`,
- `examples/acme_plugin/`,
- this page,
- smoke or unit tests for schema growth and routing.
