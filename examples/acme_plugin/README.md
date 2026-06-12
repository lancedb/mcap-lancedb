# acme-lance-plugin — example mcap-lancedb builder plug-in

Reference for **backlog 0009 Phase 2**: how a customer adds a typed column
for their own message type without forking `mcap-lancedb`. It lives under
the library it extends (`packages/mcap-lancedb/examples/`) so it travels with
mcap-lancedb when that's published standalone.

The plug-in contributes one new typed column, `acme_steering`, for a
proprietary `acme.SteeringSnapshot` message (fields: `frame_id`,
`steering_angle_rad`, `torque_nm`, `wheel_speed_mps`).

## How it works

`acme_lance_plugin.py` exposes a `builders()` function returning a
[`BuilderPlugin`](../../src/mcap_lancedb/plugins.py). The `pyproject.toml`
registers it under the `mcap_lancedb.builders` entry-point group:

```toml
[project.entry-points."mcap_lancedb.builders"]
acme = "acme_lance_plugin:builders"
```

`mcap_lancedb.ingest()` (and both CLIs) auto-discover installed plug-ins via
that group — the discovery lives in the **library**, not in any one CLI.

## Use it

```bash
pip install -e packages/mcap-lancedb/examples/acme_plugin

# library CLI:
mcap-lancedb ingest some_bag_with_acme_steering.mcap out.lance
# demo CLI (same discovery, via the library):
demo ingest some_bag_with_acme_steering.mcap
# -> "builder plug-ins: 1 discovered → columns: acme_steering"
# rows of acme.SteeringSnapshot land in the `acme_steering` column,
# not raw_payload.
```

Pass `--no-plugins` to ingest the base 34-column schema instead.

## Programmatic use

```python
# one-liner — auto-discovers installed plug-ins:
from mcap_lancedb import ingest
ingest("bag.mcap", "out.lance")

# explicit, deterministic streaming (no auto-discovery):
from mcap_lancedb import McapSource
from acme_lance_plugin import builders
src = McapSource("bag.mcap", plugins=builders())
for batch in src.scan_as_stream():
    ...  # batch has the `acme_steering` column
```

The plug-in also ships a structural matcher, so a bag that carries the same
field shape under a *different* schema_name still routes into
`acme_steering` (Phase-1 structural typing, applied to a plug-in column).
