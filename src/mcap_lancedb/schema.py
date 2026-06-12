"""Unified wide Arrow schema for the MCAP -> LanceDB lakehouse.

Every row of the `drives` table conforms to this schema regardless of which
sensor produced it: 10 universal columns identifying the message and its
provenance, 14 nullable typed struct columns for known sensor schemas
(image / compressed_image / pointcloud / imu / navsat / radar_returns /
laserscan / compressed_video / tf / diagnostics / radar_tracks /
image_annotations / camera_calibration / pose) carrying *metadata only*,
4 top-level large_binary blob columns for the typed payloads
(image_data / compressed_image_data / pointcloud_data /
compressed_video_data), and a `raw_payload` + `raw_encoding` +
`decode_error` fallback for schemas without a typed builder OR rows
whose decoder raised. `source_uri` records the originating MCAP path
(local or `s3://...`) so multi-source lakehouses stay traceable;
`decode_error` is null on healthy rows and carries the decoder's
exception message on failed ones (the row still drops to raw_payload
so it stays queryable).

**Day 4 schema decision** — blob bytes live at the top level, not nested
inside the typed structs. Day 3 discovered that pylance 4.0.1 silently
drops nested `large_binary + lance-encoding:blob=true` bytes on read
(documented in `tests/test_lance_roundtrip.py`). Hoisting the bytes to
top-level columns keeps Lance's blob sidecar working (Train page's
"bytes-fetched" demo depends on it) and leaves the metadata structs
cheap to scan. The struct→blob coupling is restored by parallel column
naming (`image` / `image_data`, `compressed_image` / `compressed_image_data`,
`pointcloud` / `pointcloud_data`, `compressed_video` /
`compressed_video_data`).

**Tier-1 sensors** (`radar_returns`, `laserscan`, `compressed_video`)
follow the same conventions. List-typed children inside structs name
their inner element `element` (the rename codified by commit adc439b)
to dodge the `item` clash on Lance read.

**Tier-2 sensors** (`tf`, `diagnostics`, `radar_tracks`,
`image_annotations`, ...) ship as list-of-struct columns wrapped in
a struct (see decision 0011). Each multi-item sensor message becomes
one row whose typed column carries a `list<element: struct<...>>`
child; row count remains = MCAP message count, and per-item metadata
(e.g. TF `header.stamp` -> inner `timestamp_ns`, DiagnosticStatus
`level` / `name` / `values`, RadarTrack `range` / `rate` / `angle`,
TextAnnotation `text` / `position`) lives inside the struct.
Outer-header scalars (`frame_id`, `timestamp_ns`) are hoisted onto
`diagnostics` and `radar_tracks` so queries can filter at message
level without unnesting. `image_annotations` has no outer header
(foxglove protobuf design); its three sibling lists (`circles`,
`points`, `texts`) carry per-item `timestamp_ns` instead. Field
names for vendor schemas are kept verbatim from the ROS spec; units
are documented per-struct.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa

if TYPE_CHECKING:
    from mcap_lancedb.plugins import BuilderPlugin

# Lance blob storage opt-in. Plain `large_binary` data type, sidecar storage
# applied at write time when this metadata is present on the field.
BLOB_METADATA: dict[bytes, bytes] = {b"lance-encoding:blob": b"true"}


def _blob(name: str, *, nullable: bool = True) -> pa.Field:
    return pa.field(name, pa.large_binary(), nullable=nullable, metadata=BLOB_METADATA)


def _orient_tensor() -> pa.DataType:
    return pa.fixed_shape_tensor(pa.float64(), [4])


def _vec3_tensor() -> pa.DataType:
    return pa.fixed_shape_tensor(pa.float64(), [3])


def _image_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("width", pa.int32()),
            pa.field("height", pa.int32()),
            pa.field("encoding", pa.string()),
            pa.field("step", pa.int32()),
            pa.field("frame_id", pa.string()),
        ]
    )


def _compressed_image_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("format", pa.string()),
            pa.field("frame_id", pa.string()),
        ]
    )


def _pointcloud_struct() -> pa.DataType:
    field_struct = pa.struct(
        [
            pa.field("name", pa.string()),
            pa.field("offset", pa.int32()),
            pa.field("datatype", pa.int8()),
            pa.field("count", pa.int32()),
        ]
    )
    return pa.struct(
        [
            pa.field("width", pa.int32()),
            pa.field("height", pa.int32()),
            pa.field("point_step", pa.int32()),
            pa.field("is_dense", pa.bool_()),
            pa.field("frame_id", pa.string()),
            pa.field("fields", pa.list_(pa.field("item", field_struct))),
        ]
    )


def _imu_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("orientation", _orient_tensor()),
            pa.field("angular_vel", _vec3_tensor()),
            pa.field("linear_acc", _vec3_tensor()),
        ]
    )


def _navsat_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("lat", pa.float64()),
            pa.field("lon", pa.float64()),
            pa.field("alt", pa.float64()),
            pa.field("status", pa.int8()),
        ]
    )


def _radar_returns_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("range_m", pa.float32()),
            pa.field("min_range_m", pa.float32()),
            pa.field("max_range_m", pa.float32()),
            pa.field("field_of_view_rad", pa.float32()),
            pa.field("radiation_type", pa.int8()),
        ]
    )


def _laserscan_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("angle_min_rad", pa.float32()),
            pa.field("angle_max_rad", pa.float32()),
            pa.field("angle_increment_rad", pa.float32()),
            pa.field("time_increment_s", pa.float32()),
            pa.field("scan_time_s", pa.float32()),
            pa.field("range_min_m", pa.float32()),
            pa.field("range_max_m", pa.float32()),
            pa.field("ranges", pa.list_(pa.field("element", pa.float32()))),
            pa.field("intensities", pa.list_(pa.field("element", pa.float32()))),
        ]
    )


def _compressed_video_struct() -> pa.DataType:
    return pa.struct(
        [
            pa.field("format", pa.string()),
            pa.field("frame_id", pa.string()),
            pa.field("is_key_frame", pa.bool_()),
        ]
    )


def _diagnostics_struct() -> pa.DataType:
    """`diagnostics` wraps a `list<element: struct<...>>` of inner status
    reports plus the outer-header scalars.

    One row = one MCAP `diagnostic_msgs/DiagnosticArray` message; the
    inner `status` list carries one element per DiagnosticStatus
    (typically 1–3 components per message in practice). Each
    DiagnosticStatus further carries its own inline `values` list of
    `KeyValue` rows for free-form metric/threshold annotations.

    The outer struct also hoists `frame_id` + `timestamp_ns` from the
    standard ROS `header` so queries like "find drives where any
    diagnostic reached WARN or above" can stay scalar without
    unnesting the inner list (decision 0011).
    """
    key_value_struct = pa.struct(
        [
            pa.field("key", pa.string()),
            pa.field("value", pa.string()),
        ]
    )
    status_struct = pa.struct(
        [
            pa.field("level", pa.int8()),
            pa.field("name", pa.string()),
            pa.field("message", pa.string()),
            pa.field("hardware_id", pa.string()),
            pa.field("values", pa.list_(pa.field("element", key_value_struct))),
        ]
    )
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("status", pa.list_(pa.field("element", status_struct))),
        ]
    )


def _image_annotations_struct() -> pa.DataType:
    """`image_annotations` wraps a foxglove.ImageAnnotations message.

    Three sibling lists, one per annotation kind:
      - `circles`: list of CircleAnnotation (position + diameter)
      - `points` : list of PointsAnnotation (list of Point2 + `type`
                   enum: POINTS=1, LINE_LOOP=2, LINE_STRIP=3,
                   LINE_LIST=4 — see foxglove.PointsAnnotationType)
      - `texts`  : list of TextAnnotation (position + `text` string —
                   the money-demo asset: "drives with N pedestrians"
                   queries the `text` field for labels like
                   `human.pedestrian.adult`).

    Each inner annotation carries its own `timestamp_ns` (foxglove
    designs the message without an outer header). Per decision 0011
    we keep one row per MCAP message and store the inner annotations
    inline as `list<element: struct<...>>` — same shape as TF, just
    with three sibling lists instead of one.

    Color fields (`text_color`, `outline_color`, ...) are intentionally
    omitted: they're not queryable for the Curation demos and storing
    nested Color structs would inflate the per-row size without adding
    customer value. If a future UI item wants to render the
    annotations, the original colors are still on `raw_payload`-free
    side via a Foxglove re-export.
    """
    point2_struct = pa.struct(
        [
            pa.field("x", pa.float64()),
            pa.field("y", pa.float64()),
        ]
    )
    circle_struct = pa.struct(
        [
            pa.field("timestamp_ns", pa.int64()),
            pa.field("position", point2_struct),
            pa.field("diameter", pa.float64()),
            pa.field("thickness", pa.float64()),
        ]
    )
    points_struct = pa.struct(
        [
            pa.field("timestamp_ns", pa.int64()),
            pa.field("type", pa.int32()),
            pa.field("points", pa.list_(pa.field("element", point2_struct))),
            pa.field("thickness", pa.float64()),
        ]
    )
    text_struct = pa.struct(
        [
            pa.field("timestamp_ns", pa.int64()),
            pa.field("position", point2_struct),
            pa.field("text", pa.string()),
            pa.field("font_size", pa.float64()),
        ]
    )
    return pa.struct(
        [
            pa.field("circles", pa.list_(pa.field("element", circle_struct))),
            pa.field("points", pa.list_(pa.field("element", points_struct))),
            pa.field("texts", pa.list_(pa.field("element", text_struct))),
        ]
    )


def _radar_tracks_struct() -> pa.DataType:
    """`radar_tracks` wraps multi-target vendor radar tracks.

    Modeled after `radar_driver/RadarTracks` (one row per MCAP
    message; the `tracks` list child carries the inner Track items —
    typically 6–26 tracks per message on real bags). Field names
    match the ROS spec verbatim so a customer's existing
    `radar_driver` documentation maps 1:1; canonical units per the
    `radar_driver/Track` definition are:

      status, number        - uint32 (track ID + state code)
      range                 - metres (forward distance to target)
      rate, late_rate,
      absolute_rate         - m/s   (radial / lateral / absolute velocity)
      accel                 - m/s^2 (longitudinal acceleration)
      angle                 - degrees (azimuth)
      width                 - metres (target width estimate)
      moving                - bool   (target classified as moving)
      power                 - dB     (radar return strength)

    Distinct from tier-1 `radar_returns` which models the single-beam
    `sensor_msgs/Range` shape; vendor multi-track radar lives here.
    """
    track_struct = pa.struct(
        [
            pa.field("status", pa.uint32()),
            pa.field("number", pa.uint32()),
            pa.field("range", pa.float32()),
            pa.field("rate", pa.float32()),
            pa.field("accel", pa.float32()),
            pa.field("angle", pa.float32()),
            pa.field("width", pa.float32()),
            pa.field("late_rate", pa.float32()),
            pa.field("moving", pa.bool_()),
            pa.field("power", pa.float32()),
            pa.field("absolute_rate", pa.float32()),
        ]
    )
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("tracks", pa.list_(pa.field("element", track_struct))),
        ]
    )


def _camera_calibration_struct() -> pa.DataType:
    """`camera_calibration` — intrinsics + extrinsics for one camera.

    Models `foxglove.CameraCalibration` (and the equivalent
    `sensor_msgs/CameraInfo`): the standard pinhole-camera parameters
    every multi-modal AV training pipeline needs to project lidar
    points into image space or reproject 3D detections into 2D bboxes.

    Field shapes match the foxglove proto verbatim:

      frame_id          — camera identifier (e.g. `CAM_FRONT`)
      timestamp_ns      — hoisted from header.stamp (decision 0011
                          outer-scalar convention)
      width, height     — image dimensions in pixels
      distortion_model  — `"plumb_bob"`, `"rational_polynomial"`,
                          `"equidistant"`, or empty
      D                 — variable-length distortion coefficients
                          (5 for plumb_bob, 8 for fisheye); stored as
                          inline `list<float64>`
      K                 — 3x3 intrinsics matrix (row-major, length 9)
      R                 — 3x3 rectification matrix (length 9; identity
                          for monocular cameras)
      P                 — 3x4 projection matrix (row-major, length 12)

    K / R / P use `fixed_shape_tensor(float64, [N])` rather than plain
    lists so consumers can `np.array(rec["K"]).reshape(3, 3)` cheaply
    and Arrow tooling treats them as opaque tensors (matches the
    `imu.orientation` / `angular_vel` / `linear_acc` precedent from
    Day 2). Note: stored as 1-D fixed-shape tensors of the canonical
    length; the 2-D shape is conventional (callers reshape).
    """
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("width", pa.uint32()),
            pa.field("height", pa.uint32()),
            pa.field("distortion_model", pa.string()),
            pa.field("D", pa.list_(pa.field("element", pa.float64()))),
            pa.field("K", pa.fixed_shape_tensor(pa.float64(), [9])),
            pa.field("R", pa.fixed_shape_tensor(pa.float64(), [9])),
            pa.field("P", pa.fixed_shape_tensor(pa.float64(), [12])),
        ]
    )


def _pose_struct() -> pa.DataType:
    """`pose` — unified ego/sensor pose.

    Both `foxglove.PoseInFrame` (protobuf) and the foxglove-pipeline
    `Pose` (jsonschema, the nuScenes converter's rich ego-state)
    route into this column:

      - `frame_id` / `timestamp_ns` — universal scalars
      - `position` — Vec3 (fixed_shape_tensor [3]) always populated
        on a non-null pose row. PoseInFrame uses `pose.position`;
        Pose (jsonschema) uses `pos`.
      - `orientation` — Quat (fixed_shape_tensor [4], [x, y, z, w])
        always populated.
      - `vel_{x,y,z}` / `accel_{x,y,z}` / `rotation_rate_{x,y,z}` —
        nullable `float64` scalars. Populated when the source is
        the rich jsonschema `Pose` (ego-dynamics for ML training
        inputs); `None` when the source is plain
        `foxglove.PoseInFrame`. Consumers reconstruct with
        `np.array([rec["vel_x"], rec["vel_y"], rec["vel_z"]])`.

    Dynamics are stored as flat scalar fields (not nested
    `struct<x, y, z>`) because Lance does not round-trip nested
    struct nullity cleanly — null nested-structs become all-zero
    on read, which would silently corrupt the "PoseInFrame has no
    dynamics" contract. See the developer-side memory
    `feedback_lance_nested_struct_null_round_trip` for the probe
    that established this.

    Coexists with `imu` (`angular_vel` + `linear_acc` overlap with
    `rotation_rate_*` + `accel_*`); training pipelines that want
    one source-of-truth ego dynamics should prefer `pose.*` when
    populated and fall back to `imu.*` otherwise.
    """
    vec3 = _vec3_tensor()
    quat = _orient_tensor()
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("position", vec3),
            pa.field("orientation", quat),
            pa.field("vel_x", pa.float64()),
            pa.field("vel_y", pa.float64()),
            pa.field("vel_z", pa.float64()),
            pa.field("accel_x", pa.float64()),
            pa.field("accel_y", pa.float64()),
            pa.field("accel_z", pa.float64()),
            pa.field("rotation_rate_x", pa.float64()),
            pa.field("rotation_rate_y", pa.float64()),
            pa.field("rotation_rate_z", pa.float64()),
        ]
    )


def _tf_struct() -> pa.DataType:
    """`tf` wraps a `list<element: struct<...>>` of inner transforms.

    One row = one MCAP TF message (`tf2_msgs/TFMessage` or
    `foxglove.FrameTransforms`); the inner `transforms` list carries
    one element per `TransformStamped` / `foxglove.FrameTransform`.
    The single-field wrapper struct keeps the column shape uniform
    with the flat tier-1 typed columns so the alignment classifier
    and the Curation page don't need a list-rooted special case
    (decision 0011).
    """
    transform_struct = pa.struct(
        [
            pa.field("parent_frame_id", pa.string()),
            pa.field("child_frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("translation_x", pa.float64()),
            pa.field("translation_y", pa.float64()),
            pa.field("translation_z", pa.float64()),
            pa.field("rotation_x", pa.float64()),
            pa.field("rotation_y", pa.float64()),
            pa.field("rotation_z", pa.float64()),
            pa.field("rotation_w", pa.float64()),
        ]
    )
    return pa.struct(
        [
            pa.field("transforms", pa.list_(pa.field("element", transform_struct))),
        ]
    )


def _grid_struct() -> pa.DataType:
    """`grid` — metadata for a `foxglove.Grid` occupancy/map raster.

    One row = one MCAP `foxglove.Grid` message. The raw cell bytes live
    in the parallel `grid_data` blob column (same blob-sidecar pattern as
    `compressed_image` / `compressed_image_data`). Fields:

      frame_id       — coordinate frame the grid origin is expressed in
      timestamp_ns   — message stamp
      column_count   — number of columns in the grid
      cell_size_x/y  — metres per cell in each dimension
      row_stride     — bytes per row in `grid_data`
      cell_stride    — bytes per cell in `grid_data`
      pose_pos_x/y/z — grid origin position (flat scalars; avoids Lance
                       nested-struct null roundtrip)

    Covers `/map` (static HD map raster, 1 message/scene) and
    `/drivable_area` (per-frame drivable region, ~39 messages/scene).
    """
    return pa.struct(
        [
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("column_count", pa.int32()),
            pa.field("cell_size_x", pa.float64()),
            pa.field("cell_size_y", pa.float64()),
            pa.field("row_stride", pa.int32()),
            pa.field("cell_stride", pa.int32()),
            pa.field("pose_pos_x", pa.float64()),
            pa.field("pose_pos_y", pa.float64()),
            pa.field("pose_pos_z", pa.float64()),
        ]
    )


def _scene_update_struct() -> pa.DataType:
    """`scene_update` — summary of a `foxglove.SceneUpdate` message.

    One row = one MCAP `foxglove.SceneUpdate` message. `entity_count`
    and `deletion_count` are hoisted as outer scalars so queries like
    "frames with ≥10 annotated objects" stay scalar without unnesting.
    The `entities` list carries per-entity primitive counts:

      id             — entity identifier string
      frame_id       — coordinate frame
      timestamp_ns   — entity timestamp
      cube_count     — CubePrimitive count (3D bounding boxes)
      line_count     — LinePrimitive count (lane boundaries, etc.)
      triangle_count — TriangleListPrimitive count (surface meshes)
      text_count     — TextPrimitive count
      model_count    — ModelPrimitive count (GLTF/GLB assets)

    Covers `/semantic_map` (lane geometry, 1 msg/scene),
    `/markers/annotations` (per-frame 3D bboxes, one entity per object),
    and `/markers/car` (ego vehicle GLTF model, 1 entity/frame).
    """
    entity_struct = pa.struct(
        [
            pa.field("id", pa.string()),
            pa.field("frame_id", pa.string()),
            pa.field("timestamp_ns", pa.int64()),
            pa.field("cube_count", pa.int32()),
            pa.field("line_count", pa.int32()),
            pa.field("triangle_count", pa.int32()),
            pa.field("text_count", pa.int32()),
            pa.field("model_count", pa.int32()),
        ]
    )
    return pa.struct(
        [
            pa.field("entity_count", pa.int32()),
            pa.field("deletion_count", pa.int32()),
            pa.field("entities", pa.list_(pa.field("element", entity_struct))),
        ]
    )


def _custom_struct() -> pa.DataType:
    """`custom` — generic key/value catch-all for decoded-but-unrouted rows.

    Backlog 0009 Phase 3 ("infinite schema" answer). A message that decodes
    successfully but matches no typed column — no exact-name builder, no
    structural matcher, no customer plug-in — has its top-level fields
    flattened into this single ``list<element: struct<key, value>>`` column
    instead of dropping to ``raw_payload``. One fixed column absorbs an
    unbounded variety of in-house message types, keeping the wide schema
    bounded while leaving the data *inspectable / queryable* (unnest or
    ``array_contains`` on ``custom``) rather than opaque bytes.

    Values are stringified (scalars verbatim; bytes as ``<bytes:N>``;
    nested/complex values JSON-encoded and length-capped) — a lossy,
    best-effort projection, not a faithful re-decode source. A customer
    who wants a typed, lossless column ships a plug-in (Phase 2) and
    re-ingests. Uses the proven ``list<element: struct<...>>`` shape (same
    as ``diagnostics.status[].values``) so it round-trips Lance cleanly.
    """
    kv_struct = pa.struct(
        [
            pa.field("key", pa.string()),
            pa.field("value", pa.string()),
        ]
    )
    return pa.list_(pa.field("element", kv_struct))


def build_schema(plugins: list[BuilderPlugin] | None = None) -> pa.Schema:
    """Return the unified wide Arrow schema.

    Base shape: 10 universal + 16 typed structs + 5 blob payloads +
    `custom` + 3 raw/error = 35 columns.

    ``plugins`` (backlog 0009 Phase 2) extends the wide table: each
    plugin contributing a *new* typed column appends its struct field to
    the typed band, and any parallel blob column appends to the blob
    band — leaving the universal columns first and the custom/raw band
    last. With no plugins the output is byte-for-byte the 35-column base
    schema, so all existing callers are unaffected.

    The ``custom`` catch-all column (Phase 3) sits just before the
    raw/error band: decoded-but-unrouted rows flatten their fields there
    instead of dropping to ``raw_payload``.
    """
    universal = [
        pa.field("log_id", pa.string(), nullable=False),
        pa.field("source_uri", pa.string(), nullable=False),
        pa.field("log_time_ns", pa.int64(), nullable=False),
        pa.field("publish_time_ns", pa.int64(), nullable=False),
        pa.field("sequence", pa.uint32(), nullable=False),
        pa.field("channel_id", pa.uint16(), nullable=False),
        pa.field("schema_id", pa.uint16(), nullable=False),
        pa.field("topic", pa.string(), nullable=False),
        pa.field("schema_name", pa.string(), nullable=False),
        pa.field("schema_fingerprint", pa.string(), nullable=False),
    ]
    # --- typed metadata structs (one non-null per decoded row) ---
    typed = [
        pa.field("image", _image_struct(), nullable=True),
        pa.field("compressed_image", _compressed_image_struct(), nullable=True),
        pa.field("pointcloud", _pointcloud_struct(), nullable=True),
        pa.field("imu", _imu_struct(), nullable=True),
        pa.field("navsat", _navsat_struct(), nullable=True),
        pa.field("radar_returns", _radar_returns_struct(), nullable=True),
        pa.field("laserscan", _laserscan_struct(), nullable=True),
        pa.field("compressed_video", _compressed_video_struct(), nullable=True),
        pa.field("tf", _tf_struct(), nullable=True),
        pa.field("diagnostics", _diagnostics_struct(), nullable=True),
        pa.field("radar_tracks", _radar_tracks_struct(), nullable=True),
        pa.field("image_annotations", _image_annotations_struct(), nullable=True),
        pa.field("camera_calibration", _camera_calibration_struct(), nullable=True),
        pa.field("pose", _pose_struct(), nullable=True),
        pa.field("grid", _grid_struct(), nullable=True),
        pa.field("scene_update", _scene_update_struct(), nullable=True),
    ]
    # --- top-level lazy blob payloads (parallel to the metadata structs) ---
    blobs = [
        _blob("image_data"),
        _blob("compressed_image_data"),
        _blob("pointcloud_data"),
        _blob("compressed_video_data"),
        _blob("grid_data"),
    ]
    # --- generic catch-all (Phase 3) + universal fallback for undecodable
    #     schemas / decode failures ---
    raw = [
        pa.field("custom", _custom_struct(), nullable=True),
        _blob("raw_payload"),
        pa.field("raw_encoding", pa.string(), nullable=True),
        pa.field("decode_error", pa.string(), nullable=True),
    ]

    if plugins:
        from mcap_lancedb.plugins import new_blob_fields, new_typed_fields

        base_cols = [f.name for f in typed]
        base_blobs = [f.name for f in blobs]
        typed += new_typed_fields(plugins, base_cols)
        blobs += [_blob(name) for name in new_blob_fields(plugins, base_blobs)]

    return pa.schema(universal + typed + blobs + raw)


UNIVERSAL_COLUMNS: tuple[str, ...] = (
    "log_id",
    "source_uri",
    "log_time_ns",
    "publish_time_ns",
    "sequence",
    "channel_id",
    "schema_id",
    "topic",
    "schema_name",
    "schema_fingerprint",
)

TYPED_STRUCT_COLUMNS: tuple[str, ...] = (
    "image",
    "compressed_image",
    "pointcloud",
    "imu",
    "navsat",
    "radar_returns",
    "laserscan",
    "compressed_video",
    "tf",
    "diagnostics",
    "radar_tracks",
    "image_annotations",
    "camera_calibration",
    "pose",
    "grid",
    "scene_update",
)

# Maps a typed metadata struct column to its parallel top-level large_binary
# blob payload column, when one exists. IMU / NavSat / RadarReturns / LaserScan
# have no separate blob — their ranges/intensities live inline as list fields.
PAYLOAD_BLOB_COLUMNS: dict[str, str] = {
    "image": "image_data",
    "compressed_image": "compressed_image_data",
    "pointcloud": "pointcloud_data",
    "compressed_video": "compressed_video_data",
    "grid": "grid_data",
}

# Phase 3 generic catch-all column for decoded-but-unrouted rows.
CUSTOM_COLUMN: str = "custom"
