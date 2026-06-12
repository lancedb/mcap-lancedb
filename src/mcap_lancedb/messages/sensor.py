"""Per-sensor `pa.StructArray` builders for known ROS2 message types.

Each builder takes a sequence of decoded messages (or `None` for rows
that aren't this sensor type) plus the target struct DataType from
`build_schema()`, and returns a `pa.StructArray` of length
`len(messages)` with the `None` rows masked null.

Builders for sensors with payload bytes (image / compressed_image /
pointcloud) ALSO return a per-row `bytes | None` list. The bytes are
written to a parallel top-level large_binary column named per
`schema.PAYLOAD_BLOB_COLUMNS` — keeping the heavy bytes out of the
metadata struct (which would silently drop them on read in pylance
4.0.1) and on Lance's blob sidecar storage path. Sensors without
payload bytes (IMU, NavSatFix) return `None` for the blob list.

The `SENSOR_BUILDERS` registry maps a ROS2 schema name (both the older
`sensor_msgs/Imu` and the newer `sensor_msgs/msg/Imu` form) to a
`(typed_column_name, builder_fn)` pair. Schemas without an entry fall
through to the universal `raw_payload` column upstream.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pyarrow as pa

# Builder signature: takes a sequence of `decoded_msg | None` (length N)
# and the target struct DataType. Returns
# `(StructArray of length N, optional list[bytes|None] of length N)`.
# The blob list is None for sensors with no payload bytes.
StructBuilder = Callable[
    [Sequence[Any], pa.StructType],
    tuple[pa.StructArray, list[bytes | None] | None],
]


def _frame_id(msg: Any) -> str | None:
    header = getattr(msg, "header", None)
    if header is None:
        return None
    fid = getattr(header, "frame_id", None)
    return str(fid) if fid is not None else None


def _tensor(field: pa.Field, rows: list[list[float] | None]) -> pa.ExtensionArray:
    storage = pa.array(rows, type=field.type.storage_type)
    return pa.ExtensionArray.from_storage(field.type, storage)


def imu_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    fields = list(struct_type)
    frame_ids: list[str | None] = []
    orient: list[list[float] | None] = []
    angular: list[list[float] | None] = []
    linear: list[list[float] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            orient.append(None)
            angular.append(None)
            linear.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        q = m.orientation
        orient.append([float(q.x), float(q.y), float(q.z), float(q.w)])
        av = m.angular_velocity
        angular.append([float(av.x), float(av.y), float(av.z)])
        la = m.linear_acceleration
        linear.append([float(la.x), float(la.y), float(la.z)])
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        _tensor(fields[1], orient),
        _tensor(fields[2], angular),
        _tensor(fields[3], linear),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def navsat_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    fields = list(struct_type)
    frame_ids: list[str | None] = []
    lat: list[float | None] = []
    lon: list[float | None] = []
    alt: list[float | None] = []
    status: list[int | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            lat.append(None)
            lon.append(None)
            alt.append(None)
            status.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        lat.append(float(m.latitude))
        lon.append(float(m.longitude))
        alt.append(float(m.altitude))
        s = getattr(m, "status", None)
        status.append(int(s.status) if s is not None and hasattr(s, "status") else None)
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(lat, type=pa.float64()),
        pa.array(lon, type=pa.float64()),
        pa.array(alt, type=pa.float64()),
        pa.array(status, type=pa.int8()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def compressed_image_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    fields = list(struct_type)
    fmt: list[str | None] = []
    frame_ids: list[str | None] = []
    data: list[bytes | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            fmt.append(None)
            frame_ids.append(None)
            data.append(None)
            mask.append(True)
            continue
        fmt.append(str(getattr(m, "format", "") or ""))
        frame_ids.append(_frame_id(m))
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(fmt, type=pa.string()),
        pa.array(frame_ids, type=pa.string()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


def image_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    fields = list(struct_type)
    width: list[int | None] = []
    height: list[int | None] = []
    encoding: list[str | None] = []
    step: list[int | None] = []
    frame_ids: list[str | None] = []
    data: list[bytes | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            width.append(None)
            height.append(None)
            encoding.append(None)
            step.append(None)
            frame_ids.append(None)
            data.append(None)
            mask.append(True)
            continue
        width.append(int(m.width))
        height.append(int(m.height))
        encoding.append(str(getattr(m, "encoding", "") or ""))
        # `step` is the row byte-stride for raw images. In-house image
        # variants surfaced via structural typing (backlog 0009) may omit
        # it — default to 0 rather than crash the whole ingest.
        step.append(int(getattr(m, "step", 0) or 0))
        frame_ids.append(_frame_id(m))
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(width, type=pa.int32()),
        pa.array(height, type=pa.int32()),
        pa.array(encoding, type=pa.string()),
        pa.array(step, type=pa.int32()),
        pa.array(frame_ids, type=pa.string()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


def range_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`sensor_msgs/Range` -> `radar_returns` struct.

    Single-beam range reading (ultrasonic / IR / radar). Header is the
    standard `sensor_msgs/Header`; the message proper carries
    `radiation_type`, `field_of_view`, `min_range`, `max_range`, and
    `range`. The struct mirrors those fields verbatim.
    """
    fields = list(struct_type)
    frame_ids: list[str | None] = []
    rng: list[float | None] = []
    rng_min: list[float | None] = []
    rng_max: list[float | None] = []
    fov: list[float | None] = []
    rad_type: list[int | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            rng.append(None)
            rng_min.append(None)
            rng_max.append(None)
            fov.append(None)
            rad_type.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        rng.append(float(getattr(m, "range", 0.0)))
        rng_min.append(float(getattr(m, "min_range", 0.0)))
        rng_max.append(float(getattr(m, "max_range", 0.0)))
        fov.append(float(getattr(m, "field_of_view", 0.0)))
        rad_type.append(int(getattr(m, "radiation_type", 0)))
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(rng, type=pa.float32()),
        pa.array(rng_min, type=pa.float32()),
        pa.array(rng_max, type=pa.float32()),
        pa.array(fov, type=pa.float32()),
        pa.array(rad_type, type=pa.int8()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def laserscan_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`sensor_msgs/LaserScan` -> `laserscan` struct.

    The ranges/intensities arrays are the data — small enough (typically
    < 4 KB per scan) to live inline as Arrow list<float32> children rather
    than in a separate blob column. Inner list element is named `element`
    per the `item -> element` rename (commit adc439b).
    """
    fields = list(struct_type)
    ranges_field = fields[8]  # list<element: float32>
    intensities_field = fields[9]
    range_elem_field = ranges_field.type.value_field
    intens_elem_field = intensities_field.type.value_field

    frame_ids: list[str | None] = []
    angle_min: list[float | None] = []
    angle_max: list[float | None] = []
    angle_inc: list[float | None] = []
    time_inc: list[float | None] = []
    scan_time: list[float | None] = []
    range_min: list[float | None] = []
    range_max: list[float | None] = []
    ranges_lists: list[list[float] | None] = []
    intensities_lists: list[list[float] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            angle_min.append(None)
            angle_max.append(None)
            angle_inc.append(None)
            time_inc.append(None)
            scan_time.append(None)
            range_min.append(None)
            range_max.append(None)
            ranges_lists.append(None)
            intensities_lists.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        angle_min.append(float(m.angle_min))
        angle_max.append(float(m.angle_max))
        angle_inc.append(float(m.angle_increment))
        time_inc.append(float(getattr(m, "time_increment", 0.0)))
        scan_time.append(float(getattr(m, "scan_time", 0.0)))
        range_min.append(float(m.range_min))
        range_max.append(float(m.range_max))
        ranges_lists.append([float(x) for x in getattr(m, "ranges", [])])
        intensities_lists.append([float(x) for x in getattr(m, "intensities", [])])
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(angle_min, type=pa.float32()),
        pa.array(angle_max, type=pa.float32()),
        pa.array(angle_inc, type=pa.float32()),
        pa.array(time_inc, type=pa.float32()),
        pa.array(scan_time, type=pa.float32()),
        pa.array(range_min, type=pa.float32()),
        pa.array(range_max, type=pa.float32()),
        pa.array(ranges_lists, type=pa.list_(range_elem_field)),
        pa.array(intensities_lists, type=pa.list_(intens_elem_field)),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def _stamp_to_ns(stamp: Any) -> int | None:
    """`Time` / `{sec|secs, nanosec|nsec|nsecs}` -> int64 ns, or None.

    ROS1 (`genpy.rostime.Time`): `secs` + `nsecs` plus a `to_nsec()` method.
    ROS2 (`builtin_interfaces.msg.Time`): `sec` + `nanosec`.
    foxglove jsonschema sometimes: `sec` + `nanoseconds`.
    """
    if stamp is None:
        return None
    # Shortcut: ROS1 Time exposes to_nsec() that does the math correctly,
    # including for the "secs=0, nsecs=0" edge case (returns 0, not None).
    to_nsec = getattr(stamp, "to_nsec", None)
    if callable(to_nsec):
        try:
            return int(to_nsec())
        except Exception:
            pass
    sec = getattr(stamp, "sec", None)
    if sec is None:
        sec = getattr(stamp, "secs", None)
    nsec = getattr(stamp, "nanosec", None)
    if nsec is None:
        nsec = getattr(stamp, "nsec", None)
    if nsec is None:
        nsec = getattr(stamp, "nsecs", None)
    if nsec is None:
        nsec = getattr(stamp, "nanoseconds", None)
    if sec is None and nsec is None:
        return None
    return int(sec or 0) * 1_000_000_000 + int(nsec or 0)


def radar_tracks_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`radar_driver/RadarTracks` -> `radar_tracks` struct.

    Inline `list<element: struct<...>>` of Track items per
    decision 0011. The inner struct keeps the ROS spec field
    names verbatim; canonical units are documented in
    `schema._radar_tracks_struct`. Outer header is hoisted to
    scalar `frame_id` + `timestamp_ns` so message-level filtering
    ("which drives had any track within 5m?") stays scalar.

    Distinct from tier-1 `range_to_struct` which handles the
    single-beam `sensor_msgs/Range` shape.
    """
    fields = list(struct_type)
    tracks_field = fields[2]  # list<element: struct<status, ..., absolute_rate>>
    list_elem_field = tracks_field.type.value_field
    inner_track_type = list_elem_field.type

    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    track_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            track_lists.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        header = getattr(m, "header", None)
        stamps_ns.append(
            _stamp_to_ns(getattr(header, "stamp", None) if header is not None else None)
        )
        inner_rows: list[dict[str, Any]] = []
        for t in getattr(m, "tracks", []) or []:
            inner_rows.append(
                {
                    "status": int(getattr(t, "status", 0)),
                    "number": int(getattr(t, "number", 0)),
                    "range": float(getattr(t, "range", 0.0)),
                    "rate": float(getattr(t, "rate", 0.0)),
                    "accel": float(getattr(t, "accel", 0.0)),
                    "angle": float(getattr(t, "angle", 0.0)),
                    "width": float(getattr(t, "width", 0.0)),
                    "late_rate": float(getattr(t, "late_rate", 0.0)),
                    "moving": bool(getattr(t, "moving", False)),
                    "power": float(getattr(t, "power", 0.0)),
                    "absolute_rate": float(getattr(t, "absolute_rate", 0.0)),
                }
            )
        track_lists.append(inner_rows)
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        pa.array(track_lists, type=pa.list_(pa.field("element", inner_track_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def diagnostics_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`diagnostic_msgs/DiagnosticArray` -> `diagnostics` struct.

    One row per MCAP DiagnosticArray message; the `status` list child
    carries one element per DiagnosticStatus, each with its own inner
    `values` list of `(key, value)` KeyValue pairs (see decision 0011
    on the inline list-of-struct shape). The outer `frame_id` +
    `timestamp_ns` are hoisted from `header.stamp` so message-level
    filtering ("which drives had a WARN in the last 60s?") stays
    scalar without unnesting.

    Level enum: ROS1/2 `diagnostic_msgs/DiagnosticStatus` defines
    OK=0, WARN=1, ERROR=2, STALE=3.
    """
    fields = list(struct_type)
    status_field = fields[2]  # list<element: struct<level, name, ..., values>>
    list_elem_field = status_field.type.value_field
    inner_status_type = list_elem_field.type

    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    status_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            status_lists.append(None)
            mask.append(True)
            continue
        frame_ids.append(_frame_id(m))
        header = getattr(m, "header", None)
        stamps_ns.append(
            _stamp_to_ns(getattr(header, "stamp", None) if header is not None else None)
        )
        inner_rows: list[dict[str, Any]] = []
        for s in getattr(m, "status", []) or []:
            inner_rows.append(
                {
                    "level": int(getattr(s, "level", 0)),
                    "name": str(getattr(s, "name", "") or ""),
                    "message": str(getattr(s, "message", "") or ""),
                    "hardware_id": str(getattr(s, "hardware_id", "") or ""),
                    "values": [
                        {
                            "key": str(getattr(kv, "key", "") or ""),
                            "value": str(getattr(kv, "value", "") or ""),
                        }
                        for kv in (getattr(s, "values", []) or [])
                    ],
                }
            )
        status_lists.append(inner_rows)
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        pa.array(status_lists, type=pa.list_(pa.field("element", inner_status_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def tf_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`tf2_msgs/TFMessage` -> `tf` struct with a `transforms` list child.

    The container has no header — each inner `TransformStamped` carries
    its own `header.frame_id` (parent) and `header.stamp`, plus a
    `child_frame_id` and a `transform` (translation + rotation). Per
    decision 0011 we keep one row per MCAP message and store the inner
    transforms as a `list<element: struct<...>>` to preserve the
    "row = message" invariant the rest of the wide table assumes.
    """
    fields = list(struct_type)
    transforms_field = fields[0]  # list<element: struct<...>>
    list_elem_field = transforms_field.type.value_field
    inner_struct_type = list_elem_field.type

    transforms_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            transforms_lists.append(None)
            mask.append(True)
            continue
        inner: list[dict[str, Any]] = []
        for ts in getattr(m, "transforms", []) or []:
            header = getattr(ts, "header", None)
            parent = getattr(header, "frame_id", None) if header is not None else None
            stamp_ns = _stamp_to_ns(getattr(header, "stamp", None) if header is not None else None)
            child = getattr(ts, "child_frame_id", None)
            tf = getattr(ts, "transform", None)
            translation = getattr(tf, "translation", None) if tf is not None else None
            rotation = getattr(tf, "rotation", None) if tf is not None else None
            inner.append(
                {
                    "parent_frame_id": str(parent) if parent is not None else None,
                    "child_frame_id": str(child) if child is not None else None,
                    "timestamp_ns": stamp_ns,
                    "translation_x": float(getattr(translation, "x", 0.0)) if translation is not None else None,
                    "translation_y": float(getattr(translation, "y", 0.0)) if translation is not None else None,
                    "translation_z": float(getattr(translation, "z", 0.0)) if translation is not None else None,
                    "rotation_x": float(getattr(rotation, "x", 0.0)) if rotation is not None else None,
                    "rotation_y": float(getattr(rotation, "y", 0.0)) if rotation is not None else None,
                    "rotation_z": float(getattr(rotation, "z", 0.0)) if rotation is not None else None,
                    "rotation_w": float(getattr(rotation, "w", 1.0)) if rotation is not None else None,
                }
            )
        transforms_lists.append(inner)
        mask.append(False)

    arrays = [
        pa.array(transforms_lists, type=pa.list_(pa.field("element", inner_struct_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def pointcloud_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    fields = list(struct_type)
    fields_field = fields[5]  # list<struct<name, offset, datatype, count>>
    point_field_struct = fields_field.type.value_type

    width: list[int | None] = []
    height: list[int | None] = []
    point_step: list[int | None] = []
    is_dense: list[bool | None] = []
    frame_ids: list[str | None] = []
    field_lists: list[list[dict[str, Any]] | None] = []
    data: list[bytes | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            width.append(None)
            height.append(None)
            point_step.append(None)
            is_dense.append(None)
            frame_ids.append(None)
            field_lists.append(None)
            data.append(None)
            mask.append(True)
            continue
        width.append(int(m.width))
        height.append(int(m.height))
        point_step.append(int(m.point_step))
        is_dense.append(bool(getattr(m, "is_dense", True)))
        frame_ids.append(_frame_id(m))
        field_lists.append(
            [
                {
                    "name": str(pf.name),
                    "offset": int(pf.offset),
                    "datatype": int(pf.datatype),
                    "count": int(pf.count),
                }
                for pf in getattr(m, "fields", [])
            ]
        )
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(width, type=pa.int32()),
        pa.array(height, type=pa.int32()),
        pa.array(point_step, type=pa.int32()),
        pa.array(is_dense, type=pa.bool_()),
        pa.array(frame_ids, type=pa.string()),
        pa.array(field_lists, type=pa.list_(pa.field("item", point_field_struct))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


# schema_name -> (typed_column_name, builder_fn)
SENSOR_BUILDERS: dict[str, tuple[str, StructBuilder]] = {}


def _register(names: tuple[str, ...], column: str, builder: StructBuilder) -> None:
    for name in names:
        SENSOR_BUILDERS[name] = (column, builder)


# Both the legacy `sensor_msgs/Imu` form (used by mcap_ros2 / Foxglove samples)
# and the newer `sensor_msgs/msg/Imu` ROS2 convention map to the same column.
_register(("sensor_msgs/Imu", "sensor_msgs/msg/Imu"), "imu", imu_to_struct)
_register(
    ("sensor_msgs/NavSatFix", "sensor_msgs/msg/NavSatFix"),
    "navsat",
    navsat_to_struct,
)
_register(
    ("sensor_msgs/CompressedImage", "sensor_msgs/msg/CompressedImage"),
    "compressed_image",
    compressed_image_to_struct,
)
_register(("sensor_msgs/Image", "sensor_msgs/msg/Image"), "image", image_to_struct)
_register(
    ("sensor_msgs/PointCloud2", "sensor_msgs/msg/PointCloud2"),
    "pointcloud",
    pointcloud_to_struct,
)
_register(
    ("sensor_msgs/Range", "sensor_msgs/msg/Range"),
    "radar_returns",
    range_to_struct,
)
_register(
    ("sensor_msgs/LaserScan", "sensor_msgs/msg/LaserScan"),
    "laserscan",
    laserscan_to_struct,
)
_register(
    ("tf2_msgs/TFMessage", "tf2_msgs/msg/TFMessage"),
    "tf",
    tf_to_struct,
)
_register(
    ("diagnostic_msgs/DiagnosticArray", "diagnostic_msgs/msg/DiagnosticArray"),
    "diagnostics",
    diagnostics_to_struct,
)
_register(
    ("radar_driver/RadarTracks",),
    "radar_tracks",
    radar_tracks_to_struct,
)


__all__ = [
    "SENSOR_BUILDERS",
    "StructBuilder",
    "imu_to_struct",
    "navsat_to_struct",
    "compressed_image_to_struct",
    "image_to_struct",
    "pointcloud_to_struct",
    "range_to_struct",
    "laserscan_to_struct",
    "tf_to_struct",
    "diagnostics_to_struct",
    "radar_tracks_to_struct",
]
