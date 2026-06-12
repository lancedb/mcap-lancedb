# mcap-lancedb

[![tests](https://github.com/lancedb/mcap-lancedb/actions/workflows/tests.yml/badge.svg)](https://github.com/lancedb/mcap-lancedb/actions/workflows/tests.yml)

Ingest MCAP and ROS bag files into a [LanceDB](https://lancedb.com) wide-table dataset.

```bash
pip install "mcap-lancedb[all]"  # includes ROS1, ROS2, and protobuf decoders

mcap-lancedb ingest scene-0061.mcap s3://my-bucket/drives.lance
```

Or use the Python API:

```python
from mcap_lancedb import ingest, McapSource

# One-liner
n = ingest("scene-0061.mcap", "s3://my-bucket/drives.lance", mode="append")

# Streaming
for batch in McapSource("scene-0061.mcap"):
    process(batch)  # pyarrow.RecordBatch, 35-column wide schema
```

## What it produces

Every row in the destination table conforms to a 35-column wide schema:

- **10 universal columns** — `log_id`, `source_uri`, `log_time_ns`, `topic`, `schema_name`, …
- **16 typed struct columns** — `image`, `compressed_image`, `pointcloud`, `imu`, `navsat`, `radar_returns`, `laserscan`, `compressed_video`, `tf`, `diagnostics`, `radar_tracks`, `image_annotations`, `camera_calibration`, `pose`, `grid`, `scene_update`
- **5 blob columns** — `image_data`, `compressed_image_data`, `pointcloud_data`, `compressed_video_data`, `grid_data` (Lance blob sidecar)
- **1 custom catch-all column** — `custom` (decoded-but-unrouted fields flatten to `list<struct<key, value>>`)
- **3 fallback columns** — `raw_payload`, `raw_encoding`, `decode_error`

## Sensor coverage

ROS1 / ROS2 (`sensor_msgs/*`) and Foxglove protobuf (`foxglove.*`) schemas are both decoded into the same schema. Unknown message types land in `raw_payload`.

## Benchmark the train loader

`mcap-lancedb benchmark` measures train-loader throughput across three fetch paths
on a synthetic (or real) lake — so you can pick a layout and size hardware on
your own data:

```bash
mcap-lancedb benchmark                                  # synthetic, auto device
mcap-lancedb benchmark --rows 2000 --batch 32 --device cuda
mcap-lancedb benchmark --lake s3://bucket/lake --table drives --json report.json
```

```python
from mcap_lancedb import run_benchmark, format_report

report = run_benchmark(n_rows=600, batch_size=16, device="auto")
print(format_report(report))
report.to_dict()   # JSON-serializable: rows/s, MB/s, A->C / C->B / A->B ratios
```

It times three layouts over a shuffled full pass, fetch-only and end-to-end:

- **A** — blob-v2 per-row (`fetch_blobs` one row at a time)
- **C** — blob-v2 batched (one `fetch_blobs(offsets)` per minibatch)
- **B** — inline + `Permutation` (the lerobot layout
  [`PermutationFrameDataset`](src/mcap_lancedb/torch/permutation.py) ships)

Representative numbers (dev MacBook, CPU decode, 600×320×240 JPEG, batch 16):

| Layout | Fetch-only | End-to-end (CPU) |
|---|---|---|
| A blob-v2 per-row | 1,370 rows/s | 571 rows/s |
| C blob-v2 batched | 14,140 rows/s | 923 rows/s |
| B inline + Permutation | 15,980 rows/s | 921 rows/s |

The headline: **the bottleneck is per-row fetching, not blob-v2.** Batching the
existing blob column (A→C) buys ~10× on the fetch path; switching to inline
(C→B) buys a further ~1.1×. End-to-end on CPU the win shrinks to ~1.6× because
PIL decode dominates — a floor, not the GPU number. On CUDA, NVJPEG collapses
decode and the fetch edge re-dominates; run with `--device cuda` to measure it
on your hardware.

## Development

```bash
uv sync --extra dev
uv run ruff check src tests
uv run pytest -q
uv build
uv run twine check dist/*
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the repo layout and release checklist.

## License

Apache 2.0.
