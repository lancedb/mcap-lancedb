"""Example mcap-lancedb builder plug-in (backlog 0009, Phase 2).

A customer with a proprietary `acme.SteeringSnapshot` message ships this
package alongside the demo. Installing it (``pip install -e
examples/acme_plugin``) registers an entry point under the
``mcap_lancedb.builders`` group; ``demo ingest`` then discovers it and grows
the wide table with an ``acme_steering`` typed column — no edit to the
demo repo. Rows of `acme.SteeringSnapshot` land in that column instead of
`raw_payload`.

This file is intentionally small and self-contained: it's the reference a
customer copies. The only mcap-lancedb import is the public ``BuilderPlugin``
dataclass.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pyarrow as pa

from mcap_lancedb import BuilderPlugin

#: The customer's proprietary schema_name as it appears in their MCAPs.
SCHEMA_NAME = "acme.SteeringSnapshot"

#: New typed column the plug-in contributes to the wide table.
COLUMN = "acme_steering"


def _acme_steering_struct() -> pa.DataType:
    """Arrow struct for an `acme.SteeringSnapshot` row."""
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("steering_angle_rad", pa.float64()),
            pa.field("torque_nm", pa.float64()),
            pa.field("wheel_speed_mps", pa.float64()),
        ]
    )


def _build(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """Turn decoded `acme.SteeringSnapshot` messages into a StructArray.

    Mirrors the built-in builders' contract: a sequence of decoded
    messages (or ``None`` for rows that aren't this type) plus the target
    struct DataType, returning a length-N StructArray with the ``None``
    rows masked null. No payload bytes, so the blob slot is ``None``.
    """
    fields = list(struct_type)
    frame_ids: list[str | None] = []
    angle: list[float | None] = []
    torque: list[float | None] = []
    wheel_speed: list[float | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            angle.append(None)
            torque.append(None)
            wheel_speed.append(None)
            mask.append(True)
            continue
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        angle.append(float(getattr(m, "steering_angle_rad", 0.0) or 0.0))
        torque.append(float(getattr(m, "torque_nm", 0.0) or 0.0))
        wheel_speed.append(float(getattr(m, "wheel_speed_mps", 0.0) or 0.0))
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(angle, type=pa.float64()),
        pa.array(torque, type=pa.float64()),
        pa.array(wheel_speed, type=pa.float64()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def _looks_like_steering(m: Any) -> bool:
    """Structural fallback: route unknown-named steering messages too."""
    fields = set(m.keys()) if isinstance(m, dict) else set(dir(m))
    return {"steering_angle_rad", "torque_nm"}.issubset(fields)


def builders() -> list[BuilderPlugin]:
    """Entry point: return the plug-in's builders.

    Referenced by ``pyproject.toml``::

        [project.entry-points."mcap_lancedb.builders"]
        acme = "acme_lance_plugin:builders"
    """
    return [
        BuilderPlugin(
            column=COLUMN,
            arrow_type=_acme_steering_struct(),
            builder=_build,
            schema_names=(SCHEMA_NAME,),
            matcher=_looks_like_steering,
        )
    ]
