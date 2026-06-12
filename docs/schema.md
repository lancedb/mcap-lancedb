# Schema

The default schema has 35 columns. The schema is intentionally wide: each row is
one MCAP message, and each known message family has a stable destination column.

## Universal Columns

These 10 columns are populated for every row.

| Column | Type | Meaning |
|---|---|---|
| `log_id` | string | Stable logical id for the source log. Defaults to filename stem. |
| `source_uri` | string | Local or remote URI for the source MCAP. |
| `log_time_ns` | int64 | MCAP log time in nanoseconds. |
| `publish_time_ns` | int64 | MCAP publish time in nanoseconds. |
| `sequence` | uint32 | Per-row sequence assigned during scan. |
| `channel_id` | uint16 | MCAP channel id. |
| `schema_id` | uint16 | MCAP schema id. |
| `topic` | string | MCAP topic. |
| `schema_name` | string | MCAP schema name. |
| `schema_fingerprint` | string | SHA-256-style fingerprint for schema stability checks. |

## Typed Struct Columns

Known messages route to one of these columns:

| Column | Typical Sources |
|---|---|
| `image` | raw image messages. |
| `compressed_image` | ROS `sensor_msgs/CompressedImage`, Foxglove compressed images. |
| `pointcloud` | ROS `PointCloud2`, Foxglove point clouds. |
| `imu` | IMU orientation, angular velocity, linear acceleration. |
| `navsat` | GNSS latitude, longitude, altitude, status. |
| `radar_returns` | scalar radar-return style messages. |
| `laserscan` | 2D scan ranges and intensities. |
| `compressed_video` | compressed video payload metadata. |
| `tf` | transform trees / transform snapshots. |
| `diagnostics` | diagnostic status arrays. |
| `radar_tracks` | tracked objects from radar-like sensors. |
| `image_annotations` | 2D annotations associated with images. |
| `camera_calibration` | camera intrinsics and projection metadata. |
| `pose` | pose, velocity, acceleration, orientation fields. |
| `grid` | occupancy or image-like grid data. |
| `scene_update` | Foxglove scene updates. |

Struct fields are deliberately compact. Large bytes are split into payload
columns so metadata scans do not need to read image or point-cloud payloads.

## Payload Blob Columns

| Metadata Column | Payload Column |
|---|---|
| `image` | `image_data` |
| `compressed_image` | `compressed_image_data` |
| `pointcloud` | `pointcloud_data` |
| `compressed_video` | `compressed_video_data` |
| `grid` | `grid_data` |

Use `mcap_lancedb.fetch_blobs()` to read payload bytes by row offset.

## Fallback Columns

| Column | Meaning |
|---|---|
| `custom` | Decoded fields for schemas that do not route to a typed column. |
| `raw_payload` | Original bytes for unknown schemas or decode failures. |
| `raw_encoding` | Message encoding for raw payload rows. |
| `decode_error` | Exception summary when decoding failed. |

## Query Patterns

Find camera rows:

```python
import lance

ds = lance.dataset("./drives.lance")
camera = ds.scanner(
    columns=["log_id", "log_time_ns", "topic", "compressed_image"],
    filter="compressed_image.format IS NOT NULL",
).to_table()
```

Find failed decodes:

```python
errors = ds.scanner(
    columns=["log_id", "topic", "schema_name", "raw_encoding", "decode_error"],
    filter="decode_error IS NOT NULL",
).to_table()
```

Find schemas that landed in the generic custom column:

```python
custom = ds.scanner(
    columns=["schema_name", "topic", "custom"],
    filter="custom IS NOT NULL",
).to_table()
```

## Schema Evolution

Built-in typed columns may grow as more robotics schemas become common. When
adding columns:

1. Update `src/mcap_lancedb/schema.py`.
2. Add or update a message builder.
3. Update this page and `README.md`.
4. Add tests that prove routing and fallback behavior.
