"""Per-sensor `pa.StructArray` builders for foxglove_msgs.

Foxglove explicitly designed the `foxglove.*` protobuf schemas to replace
ROS `sensor_msgs/*` as the MCAP lingua franca. `nuscenes2mcap` (the only
working pipeline since assets.foxglove.dev's pre-baked sample rotted)
emits foxglove_msgs by default, so any AV/robotics MCAP a prospect
hands us is overwhelmingly likely to be foxglove-typed.

The Day-4 plan therefore extends the wide table's typed columns to
accept foxglove encodings. Each builder mirrors the matching
sensor_msgs builder's signature and target column — they emit the
SAME `(metadata-StructArray, optional payload-bytes-list)` shape, so
the wide-table contract stays "encoding-agnostic".

Coverage:
- `foxglove.CompressedImage` -> compressed_image  (direct field map)
- `foxglove.CompressedVideo` -> compressed_video  (H.264/H.265 chunk + key-frame flag)
- `foxglove.PointCloud`      -> pointcloud        (translates point_stride + flat fields)
- `foxglove.LocationFix`     -> navsat            (no `status` field; -> 0)
- `IMU` (jsonschema)         -> imu               (handled here so all foxglove-pipeline schemas live together)

Coverage also includes:
- `foxglove.Grid`        -> grid         (map raster + drivable area; cell bytes -> grid_data blob)
- `foxglove.SceneUpdate` -> scene_update (3D bbox markers + semantic map lane geometry)
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pyarrow as pa

from mcap_lancedb.messages.sensor import (
    StructBuilder,
    _tensor,
)

# Foxglove PackedElementField.NumericType -> sensor_msgs/PointField.datatype.
# Foxglove uses 1=UINT8, 2=INT8, 3=UINT16, 4=INT16, 5=UINT32, 6=INT32,
#               7=FLOAT32, 8=FLOAT64.
# sensor_msgs uses 1=INT8,  2=UINT8, 3=INT16, 4=UINT16, 5=INT32, 6=UINT32,
#                  7=FLOAT32, 8=FLOAT64.
# (signed/unsigned swapped for 1..6; floats already align.)
_FOXGLOVE_TO_ROS_DATATYPE = {1: 2, 2: 1, 3: 4, 4: 3, 5: 6, 6: 5, 7: 7, 8: 8}


def fg_compressed_image_to_struct(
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
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(fmt, type=pa.string()),
        pa.array(frame_ids, type=pa.string()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


def fg_compressed_video_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    """`foxglove.CompressedVideo` -> compressed_video struct + chunk bytes.

    Foxglove's columnar successor to per-frame JPEG: each message is one
    H.264/H.265/AV1 chunk plus a `format` tag. The schema also exposes
    a `is_key_frame` marker on protobuf >= 0.4; older builds don't carry
    it, so we treat missing as None and let the consumer (e.g. the
    Train page) skip non-key-frame rows for now.
    """
    fields = list(struct_type)
    fmt: list[str | None] = []
    frame_ids: list[str | None] = []
    is_key: list[bool | None] = []
    data: list[bytes | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            fmt.append(None)
            frame_ids.append(None)
            is_key.append(None)
            data.append(None)
            mask.append(True)
            continue
        fmt.append(str(getattr(m, "format", "") or ""))
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        kf = getattr(m, "is_key_frame", None)
        is_key.append(bool(kf) if kf is not None else None)
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(fmt, type=pa.string()),
        pa.array(frame_ids, type=pa.string()),
        pa.array(is_key, type=pa.bool_()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


def fg_pointcloud_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    """foxglove.PointCloud -> sensor_msgs/PointCloud2-shaped struct.

    foxglove.PointCloud is unstructured: only `point_stride` (==point_step)
    and a flat list of `PackedElementField`. We synthesise a width
    (= number of points = `len(data) // point_stride`) and `height = 1`,
    matching how unstructured ROS2 point clouds are conventionally laid
    out. `is_dense` is assumed True (foxglove encodings have no
    sentinel for invalid points).
    """
    fields = list(struct_type)
    fields_field = fields[5]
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
        stride = int(m.point_stride)
        payload = bytes(m.data)
        width.append(len(payload) // stride if stride else 0)
        height.append(1)
        point_step.append(stride)
        is_dense.append(True)
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        field_lists.append(
            [
                {
                    "name": str(pf.name),
                    "offset": int(pf.offset),
                    "datatype": _FOXGLOVE_TO_ROS_DATATYPE.get(int(pf.type), 0),
                    "count": 1,
                }
                for pf in getattr(m, "fields", [])
            ]
        )
        data.append(payload)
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


def fg_locationfix_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """foxglove.LocationFix -> navsat struct.

    foxglove.LocationFix has no `status` enum (NavSatStatus); we report
    0 (= STATUS_FIX in sensor_msgs/NavSatStatus) for any non-null row.
    `frame_id` is a plain string field, not a header substruct.
    """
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
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        lat.append(float(m.latitude))
        lon.append(float(m.longitude))
        alt.append(float(m.altitude))
        status.append(0)
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(lat, type=pa.float64()),
        pa.array(lon, type=pa.float64()),
        pa.array(alt, type=pa.float64()),
        pa.array(status, type=pa.int8()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def _fg_stamp_to_ns(stamp: Any) -> int | None:
    """`google.protobuf.Timestamp` (or dict-like) -> int64 ns, or None."""
    if stamp is None:
        return None
    sec = getattr(stamp, "seconds", None)
    nsec = getattr(stamp, "nanos", None)
    if sec is None and nsec is None:
        # foxglove JSON / dict path
        if isinstance(stamp, dict):
            sec = stamp.get("sec") or stamp.get("seconds")
            nsec = stamp.get("nsec") or stamp.get("nanos") or stamp.get("nanosec")
    if sec is None and nsec is None:
        return None
    return int(sec or 0) * 1_000_000_000 + int(nsec or 0)


def _fg_transform_to_dict(t: Any) -> dict[str, Any]:
    translation = getattr(t, "translation", None)
    rotation = getattr(t, "rotation", None)
    return {
        "parent_frame_id": str(getattr(t, "parent_frame_id", "") or ""),
        "child_frame_id": str(getattr(t, "child_frame_id", "") or ""),
        "timestamp_ns": _fg_stamp_to_ns(getattr(t, "timestamp", None)),
        "translation_x": float(getattr(translation, "x", 0.0)) if translation is not None else None,
        "translation_y": float(getattr(translation, "y", 0.0)) if translation is not None else None,
        "translation_z": float(getattr(translation, "z", 0.0)) if translation is not None else None,
        "rotation_x": float(getattr(rotation, "x", 0.0)) if rotation is not None else None,
        "rotation_y": float(getattr(rotation, "y", 0.0)) if rotation is not None else None,
        "rotation_z": float(getattr(rotation, "z", 0.0)) if rotation is not None else None,
        "rotation_w": float(getattr(rotation, "w", 1.0)) if rotation is not None else None,
    }


def fg_frame_transform_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.FrameTransform` -> `tf` struct with a single-element list.

    Unlike `tf2_msgs/TFMessage`, the foxglove protobuf message
    carries ONE transform per message; we wrap it in a 1-element list
    so the wide-table column shape stays uniform with the batched
    `FrameTransforms` form (and with the ROS tier-2 design in
    decision 0011).
    """
    fields = list(struct_type)
    transforms_field = fields[0]
    list_elem_field = transforms_field.type.value_field
    inner_struct_type = list_elem_field.type

    transforms_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            transforms_lists.append(None)
            mask.append(True)
            continue
        transforms_lists.append([_fg_transform_to_dict(m)])
        mask.append(False)

    arrays = [
        pa.array(transforms_lists, type=pa.list_(pa.field("element", inner_struct_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_frame_transforms_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.FrameTransforms` -> `tf` struct with the batched list."""
    fields = list(struct_type)
    transforms_field = fields[0]
    list_elem_field = transforms_field.type.value_field
    inner_struct_type = list_elem_field.type

    transforms_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            transforms_lists.append(None)
            mask.append(True)
            continue
        transforms_lists.append(
            [_fg_transform_to_dict(t) for t in (getattr(m, "transforms", []) or [])]
        )
        mask.append(False)

    arrays = [
        pa.array(transforms_lists, type=pa.list_(pa.field("element", inner_struct_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def _fg_point2_dict(p: Any) -> dict[str, float]:
    return {
        "x": float(getattr(p, "x", 0.0) or 0.0),
        "y": float(getattr(p, "y", 0.0) or 0.0),
    }


def fg_image_annotations_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.ImageAnnotations` -> `image_annotations` struct.

    Three sibling lists: `circles`, `points`, `texts`. Each inner
    annotation type has its own `timestamp` (per-annotation; foxglove
    designed the protobuf without an outer header).

    The `texts[].text` field is the money-demo asset — Curation
    queries like "drives with N pedestrians" filter on label strings
    like `human.pedestrian.adult`. The `points[]` list carries
    bounding-box geometry (a list-of-Point2 per annotation; the
    `type` enum says whether the points form POINTS=1, LINE_LOOP=2,
    LINE_STRIP=3, or LINE_LIST=4).

    Per decision 0011, one MCAP message stays one row; the three
    sibling lists are stored inline with `list<element: struct<...>>`.
    Color fields are intentionally dropped per the schema docstring.
    """
    fields = list(struct_type)
    circles_field = fields[0]
    points_field = fields[1]
    texts_field = fields[2]
    circle_elem_type = circles_field.type.value_field.type
    points_elem_type = points_field.type.value_field.type
    text_elem_type = texts_field.type.value_field.type

    circles_lists: list[list[dict[str, Any]] | None] = []
    points_lists: list[list[dict[str, Any]] | None] = []
    texts_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            circles_lists.append(None)
            points_lists.append(None)
            texts_lists.append(None)
            mask.append(True)
            continue
        circles_lists.append(
            [
                {
                    "timestamp_ns": _fg_stamp_to_ns(getattr(c, "timestamp", None)),
                    "position": _fg_point2_dict(getattr(c, "position", None)),
                    "diameter": float(getattr(c, "diameter", 0.0)),
                    "thickness": float(getattr(c, "thickness", 0.0)),
                }
                for c in (getattr(m, "circles", []) or [])
            ]
        )
        points_lists.append(
            [
                {
                    "timestamp_ns": _fg_stamp_to_ns(getattr(p, "timestamp", None)),
                    "type": int(getattr(p, "type", 0)),
                    "points": [
                        _fg_point2_dict(pt) for pt in (getattr(p, "points", []) or [])
                    ],
                    "thickness": float(getattr(p, "thickness", 0.0)),
                }
                for p in (getattr(m, "points", []) or [])
            ]
        )
        texts_lists.append(
            [
                {
                    "timestamp_ns": _fg_stamp_to_ns(getattr(t, "timestamp", None)),
                    "position": _fg_point2_dict(getattr(t, "position", None)),
                    "text": str(getattr(t, "text", "") or ""),
                    "font_size": float(getattr(t, "font_size", 0.0)),
                }
                for t in (getattr(m, "texts", []) or [])
            ]
        )
        mask.append(False)

    arrays = [
        pa.array(circles_lists, type=pa.list_(pa.field("element", circle_elem_type))),
        pa.array(points_lists, type=pa.list_(pa.field("element", points_elem_type))),
        pa.array(texts_lists, type=pa.list_(pa.field("element", text_elem_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_camera_calibration_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.CameraCalibration` -> `camera_calibration` struct.

    Maps the foxglove proto verbatim: `frame_id` + `timestamp` + image
    dimensions + distortion params + the K / R / P matrices. The
    matrices arrive as flat repeated-double lists of canonical
    length (K=9, R=9, P=12) so we drop them straight into the
    `fixed_shape_tensor` fields without reshape.

    Mandatory for any sensor-fusion / multi-modal training workflow
    against the lake — without intrinsics+extrinsics, `compressed_image`
    and `pointcloud` rows that share a `log_id` can't be projected
    into a common frame. See `schema._camera_calibration_struct`
    for the field-by-field unit documentation.
    """
    fields = list(struct_type)
    K_field = fields[6]
    R_field = fields[7]
    P_field = fields[8]
    K_type = K_field.type  # fixed_shape_tensor(float64, [9])
    R_type = R_field.type
    P_type = P_field.type

    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    widths: list[int | None] = []
    heights: list[int | None] = []
    distortion: list[str | None] = []
    Ds: list[list[float] | None] = []
    Ks: list[list[float] | None] = []
    Rs: list[list[float] | None] = []
    Ps: list[list[float] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            widths.append(None)
            heights.append(None)
            distortion.append(None)
            Ds.append(None)
            Ks.append(None)
            Rs.append(None)
            Ps.append(None)
            mask.append(True)
            continue
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        stamps_ns.append(_fg_stamp_to_ns(getattr(m, "timestamp", None)))
        widths.append(int(getattr(m, "width", 0)))
        heights.append(int(getattr(m, "height", 0)))
        distortion.append(str(getattr(m, "distortion_model", "") or ""))
        Ds.append([float(x) for x in (getattr(m, "D", None) or [])])
        Ks.append([float(x) for x in (getattr(m, "K", None) or [])])
        Rs.append([float(x) for x in (getattr(m, "R", None) or [])])
        Ps.append([float(x) for x in (getattr(m, "P", None) or [])])
        mask.append(False)

    K_storage = pa.array(Ks, type=K_type.storage_type)
    R_storage = pa.array(Rs, type=R_type.storage_type)
    P_storage = pa.array(Ps, type=P_type.storage_type)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        pa.array(widths, type=pa.uint32()),
        pa.array(heights, type=pa.uint32()),
        pa.array(distortion, type=pa.string()),
        pa.array(Ds, type=pa.list_(pa.field("element", pa.float64()))),
        pa.ExtensionArray.from_storage(K_type, K_storage),
        pa.ExtensionArray.from_storage(R_type, R_storage),
        pa.ExtensionArray.from_storage(P_type, P_storage),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_pose_in_frame_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.PoseInFrame` -> `pose` struct.

    PoseInFrame carries `frame_id` + `timestamp` + a `pose` substruct
    (position + orientation). The dynamics extras
    (`vel_x/y/z` / `accel_x/y/z` / `rotation_rate_x/y/z`) are absent
    from this schema — populated as `None` so consumers can
    distinguish "PoseInFrame source" from "rich jsonschema Pose
    source" via `rec["vel_x"] is None`.
    """
    fields = list(struct_type)
    position_field = fields[2]
    orientation_field = fields[3]

    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    positions: list[list[float] | None] = []
    orientations: list[list[float] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            positions.append(None)
            orientations.append(None)
            mask.append(True)
            continue
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        stamps_ns.append(_fg_stamp_to_ns(getattr(m, "timestamp", None)))
        pose = getattr(m, "pose", None)
        if pose is None:
            positions.append([0.0, 0.0, 0.0])
            orientations.append([0.0, 0.0, 0.0, 1.0])
        else:
            p = getattr(pose, "position", None)
            o = getattr(pose, "orientation", None)
            positions.append(
                [
                    float(getattr(p, "x", 0.0) or 0.0),
                    float(getattr(p, "y", 0.0) or 0.0),
                    float(getattr(p, "z", 0.0) or 0.0),
                ]
            )
            orientations.append(
                [
                    float(getattr(o, "x", 0.0) or 0.0),
                    float(getattr(o, "y", 0.0) or 0.0),
                    float(getattr(o, "z", 0.0) or 0.0),
                    float(getattr(o, "w", 1.0) or 0.0),
                ]
            )
        mask.append(False)

    n = len(messages)
    nulls_f64 = pa.array([None] * n, type=pa.float64())
    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        _tensor(position_field, positions),
        _tensor(orientation_field, orientations),
        nulls_f64, nulls_f64, nulls_f64,  # vel_x, vel_y, vel_z
        nulls_f64, nulls_f64, nulls_f64,  # accel_x, accel_y, accel_z
        nulls_f64, nulls_f64, nulls_f64,  # rotation_rate_x, y, z
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_jsonschema_pose_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """foxglove jsonschema `Pose` -> `pose` struct.

    The nuScenes converter's rich ego-state — dict with keys
    `pos` (Vec3), `orientation` (Quat xyzw), `vel` (Vec3),
    `accel` (Vec3), `rotation_rate` (Vec3). No `frame_id` /
    `timestamp` in the schema; stamp empty / 0 to honor the unified
    struct shape. Dynamics fields populated as flat scalars so
    consumers see `rec["vel_x"] is not None` for real-source rows.
    """
    fields = list(struct_type)
    position_field = fields[2]
    orientation_field = fields[3]

    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    positions: list[list[float] | None] = []
    orientations: list[list[float] | None] = []
    vel_x: list[float | None] = []
    vel_y: list[float | None] = []
    vel_z: list[float | None] = []
    accel_x: list[float | None] = []
    accel_y: list[float | None] = []
    accel_z: list[float | None] = []
    rot_x: list[float | None] = []
    rot_y: list[float | None] = []
    rot_z: list[float | None] = []
    mask: list[bool] = []

    def _xyz_components(d: dict | None) -> tuple[float | None, float | None, float | None]:
        if not d:
            return (None, None, None)
        return (
            float(d.get("x", 0.0)),
            float(d.get("y", 0.0)),
            float(d.get("z", 0.0)),
        )

    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            positions.append(None)
            orientations.append(None)
            for lst in (vel_x, vel_y, vel_z, accel_x, accel_y, accel_z, rot_x, rot_y, rot_z):
                lst.append(None)
            mask.append(True)
            continue
        frame_ids.append("")  # jsonschema Pose has no frame_id
        stamps_ns.append(0)
        p = m.get("pos", {}) or {}
        o = m.get("orientation", {}) or {}
        positions.append(
            [
                float(p.get("x", 0.0)),
                float(p.get("y", 0.0)),
                float(p.get("z", 0.0)),
            ]
        )
        orientations.append(
            [
                float(o.get("x", 0.0)),
                float(o.get("y", 0.0)),
                float(o.get("z", 0.0)),
                float(o.get("w", 1.0)),
            ]
        )
        vx, vy, vz = _xyz_components(m.get("vel"))
        vel_x.append(vx)
        vel_y.append(vy)
        vel_z.append(vz)
        ax, ay, az = _xyz_components(m.get("accel"))
        accel_x.append(ax)
        accel_y.append(ay)
        accel_z.append(az)
        rx, ry, rz = _xyz_components(m.get("rotation_rate"))
        rot_x.append(rx)
        rot_y.append(ry)
        rot_z.append(rz)
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        _tensor(position_field, positions),
        _tensor(orientation_field, orientations),
        pa.array(vel_x, type=pa.float64()),
        pa.array(vel_y, type=pa.float64()),
        pa.array(vel_z, type=pa.float64()),
        pa.array(accel_x, type=pa.float64()),
        pa.array(accel_y, type=pa.float64()),
        pa.array(accel_z, type=pa.float64()),
        pa.array(rot_x, type=pa.float64()),
        pa.array(rot_y, type=pa.float64()),
        pa.array(rot_z, type=pa.float64()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_grid_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, list[bytes | None]]:
    """`foxglove.Grid` -> `grid` struct + raw cell bytes blob.

    Extracts the queryable metadata (frame, stamp, dimensions, origin)
    into the typed column; the raw RGBA/occupancy cell bytes go to
    `grid_data` via the parallel blob column (same pattern as
    `compressed_image` / `compressed_image_data`).

    `pose_pos_x/y/z` are stored as flat scalars rather than a nested
    struct to avoid Lance nested-struct null roundtrip corruption.
    """
    fields = list(struct_type)
    frame_ids: list[str | None] = []
    stamps_ns: list[int | None] = []
    column_counts: list[int | None] = []
    cell_size_x: list[float | None] = []
    cell_size_y: list[float | None] = []
    row_strides: list[int | None] = []
    cell_strides: list[int | None] = []
    pose_x: list[float | None] = []
    pose_y: list[float | None] = []
    pose_z: list[float | None] = []
    data: list[bytes | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            frame_ids.append(None)
            stamps_ns.append(None)
            column_counts.append(None)
            cell_size_x.append(None)
            cell_size_y.append(None)
            row_strides.append(None)
            cell_strides.append(None)
            pose_x.append(None)
            pose_y.append(None)
            pose_z.append(None)
            data.append(None)
            mask.append(True)
            continue
        frame_ids.append(str(getattr(m, "frame_id", "") or ""))
        stamps_ns.append(_fg_stamp_to_ns(getattr(m, "timestamp", None)))
        column_counts.append(int(getattr(m, "column_count", 0)))
        cs = getattr(m, "cell_size", None)
        cell_size_x.append(float(getattr(cs, "x", 0.0)) if cs is not None else 0.0)
        cell_size_y.append(float(getattr(cs, "y", 0.0)) if cs is not None else 0.0)
        row_strides.append(int(getattr(m, "row_stride", 0)))
        cell_strides.append(int(getattr(m, "cell_stride", 0)))
        pose = getattr(m, "pose", None)
        pos = getattr(pose, "position", None) if pose is not None else None
        pose_x.append(float(getattr(pos, "x", 0.0)) if pos is not None else 0.0)
        pose_y.append(float(getattr(pos, "y", 0.0)) if pos is not None else 0.0)
        pose_z.append(float(getattr(pos, "z", 0.0)) if pos is not None else 0.0)
        data.append(bytes(m.data))
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        pa.array(stamps_ns, type=pa.int64()),
        pa.array(column_counts, type=pa.int32()),
        pa.array(cell_size_x, type=pa.float64()),
        pa.array(cell_size_y, type=pa.float64()),
        pa.array(row_strides, type=pa.int32()),
        pa.array(cell_strides, type=pa.int32()),
        pa.array(pose_x, type=pa.float64()),
        pa.array(pose_y, type=pa.float64()),
        pa.array(pose_z, type=pa.float64()),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), data


def fg_scene_update_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """`foxglove.SceneUpdate` -> `scene_update` struct.

    Summarises each message as scalar entity/deletion counts plus a
    per-entity list of primitive counts. The outer `entity_count` and
    `deletion_count` scalars allow scalar-only filters ("frames with
    ≥10 annotated objects") without unnesting the inner list.

    Covers `/markers/annotations` (per-frame 3D bboxes; `cube_count`
    per entity = 1 for every annotated object), `/semantic_map`
    (lane geometry; `line_count` per entity), and `/markers/car`
    (ego model; `model_count = 1`).
    """
    fields = list(struct_type)
    entities_field = fields[2]
    entity_elem_type = entities_field.type.value_field.type

    entity_counts: list[int | None] = []
    deletion_counts: list[int | None] = []
    entities_lists: list[list[dict[str, Any]] | None] = []
    mask: list[bool] = []
    for m in messages:
        if m is None:
            entity_counts.append(None)
            deletion_counts.append(None)
            entities_lists.append(None)
            mask.append(True)
            continue
        entities = list(getattr(m, "entities", []) or [])
        deletions = list(getattr(m, "deletions", []) or [])
        entity_counts.append(len(entities))
        deletion_counts.append(len(deletions))
        entities_lists.append(
            [
                {
                    "id": str(getattr(e, "id", "") or ""),
                    "frame_id": str(getattr(e, "frame_id", "") or ""),
                    "timestamp_ns": _fg_stamp_to_ns(getattr(e, "timestamp", None)),
                    "cube_count": len(list(getattr(e, "cubes", []) or [])),
                    "line_count": len(list(getattr(e, "lines", []) or [])),
                    "triangle_count": len(list(getattr(e, "triangles", []) or [])),
                    "text_count": len(list(getattr(e, "texts", []) or [])),
                    "model_count": len(list(getattr(e, "models", []) or [])),
                }
                for e in entities
            ]
        )
        mask.append(False)

    arrays = [
        pa.array(entity_counts, type=pa.int32()),
        pa.array(deletion_counts, type=pa.int32()),
        pa.array(entities_lists, type=pa.list_(pa.field("element", entity_elem_type))),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


def fg_jsonschema_imu_to_struct(
    messages: Sequence[Any], struct_type: pa.StructType
) -> tuple[pa.StructArray, None]:
    """foxglove jsonschema `IMU` -> imu struct.

    Decoded form is a plain dict with `linear_accel`, `q` (quaternion),
    `rotation_rate` substructs. Frame is unspecified by the schema —
    use the empty string so the Curation page can still display "IMU"
    rows uniformly.
    """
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
        frame_ids.append("")
        q = m.get("q", {}) or {}
        orient.append(
            [float(q.get("x", 0.0)), float(q.get("y", 0.0)), float(q.get("z", 0.0)), float(q.get("w", 1.0))]
        )
        rr = m.get("rotation_rate", {}) or {}
        angular.append([float(rr.get("x", 0.0)), float(rr.get("y", 0.0)), float(rr.get("z", 0.0))])
        la = m.get("linear_accel", {}) or {}
        linear.append([float(la.get("x", 0.0)), float(la.get("y", 0.0)), float(la.get("z", 0.0))])
        mask.append(False)

    arrays = [
        pa.array(frame_ids, type=pa.string()),
        _tensor(fields[1], orient),
        _tensor(fields[2], angular),
        _tensor(fields[3], linear),
    ]
    return pa.StructArray.from_arrays(arrays, fields=fields, mask=pa.array(mask)), None


# schema_name -> (typed_column_name, builder_fn)
FOXGLOVE_BUILDERS: dict[str, tuple[str, StructBuilder]] = {
    "foxglove.CompressedImage": ("compressed_image", fg_compressed_image_to_struct),
    "foxglove.CompressedVideo": ("compressed_video", fg_compressed_video_to_struct),
    "foxglove.PointCloud": ("pointcloud", fg_pointcloud_to_struct),
    "foxglove.LocationFix": ("navsat", fg_locationfix_to_struct),
    "foxglove.FrameTransform": ("tf", fg_frame_transform_to_struct),
    "foxglove.FrameTransforms": ("tf", fg_frame_transforms_to_struct),
    "foxglove.ImageAnnotations": ("image_annotations", fg_image_annotations_to_struct),
    "foxglove.CameraCalibration": ("camera_calibration", fg_camera_calibration_to_struct),
    "foxglove.PoseInFrame": ("pose", fg_pose_in_frame_to_struct),
    "foxglove.Grid": ("grid", fg_grid_to_struct),
    "foxglove.SceneUpdate": ("scene_update", fg_scene_update_to_struct),
    # Foxglove pipeline emits ego state under the bare `Pose` jsonschema
    # name (the nuScenes converter's rich form: pos / vel / accel /
    # orientation / rotation_rate). Registered alongside `IMU` under the
    # same foxglove-pipeline umbrella.
    "Pose": ("pose", fg_jsonschema_pose_to_struct),
    # The foxglove pipeline emits IMU via jsonschema, not protobuf — we
    # accept it here under the same `foxglove pipeline` umbrella so all
    # the route-from-foxglove builders sit together.
    "IMU": ("imu", fg_jsonschema_imu_to_struct),
}


__all__ = [
    "FOXGLOVE_BUILDERS",
    "fg_compressed_image_to_struct",
    "fg_compressed_video_to_struct",
    "fg_pointcloud_to_struct",
    "fg_locationfix_to_struct",
    "fg_frame_transform_to_struct",
    "fg_frame_transforms_to_struct",
    "fg_image_annotations_to_struct",
    "fg_camera_calibration_to_struct",
    "fg_pose_in_frame_to_struct",
    "fg_grid_to_struct",
    "fg_scene_update_to_struct",
    "fg_jsonschema_pose_to_struct",
    "fg_jsonschema_imu_to_struct",
]
