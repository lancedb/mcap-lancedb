# Quickstart

This page walks through a minimal local workflow. It does not require a running
LanceDB server.

## Install

```bash
pip install "mcap-lancedb[all,cli]"
```

Use narrower extras if you already know your MCAP encoding:

| Extra | Use When |
|---|---|
| `ros2` | MCAP schemas use `ros2msg` and payloads use CDR. |
| `ros1` | MCAP files came from ROS1 bag conversions. |
| `protobuf` | MCAP files contain Foxglove protobuf messages. |
| `all` | You want ROS1, ROS2, and protobuf decoders. |
| `cli` | You want the `mcap-lancedb` command. |
| `torch` | You want DataLoader helpers and training benchmarks. |

## Ingest One File

```bash
mcap-lancedb ingest scene-0061.mcap ./drives.lance --mode overwrite
```

Expected output:

```text
mcap-lancedb ingest scene-0061.mcap -> ./drives.lance
  batch: ...
ok — ... rows
```

## Inspect with Python

```python
import lance

ds = lance.dataset("./drives.lance")
print(ds.count_rows())
print(ds.schema.names)

topics = ds.to_table(columns=["topic", "schema_name"]).to_pandas()
print(topics.value_counts(["topic", "schema_name"]).head(20))
```

## Stream Without Writing

```python
from mcap_lancedb import McapSource

source = McapSource("scene-0061.mcap", batch_size=256)
for batch in source.scan_as_stream():
    print(batch.num_rows, batch.column("topic")[0].as_py())
```

## Ingest to S3

```python
from mcap_lancedb import ingest

ingest(
    "s3://raw-logs/scene-0061.mcap",
    "s3://robotics-lake/drives.lance",
    mode="append",
    log_id="scene-0061",
    storage_options={"region": "us-east-1"},
)
```

For the CLI, credentials come from the normal AWS environment. Set `AWS_REGION`
or configure a profile before running.

## Common Next Steps

- Read [Schema](schema.md) to understand where your messages landed.
- Read [Ingest](ingest.md) for append/replace behavior.
- Read [Plugins](plugins.md) if a proprietary message lands in `custom` or
  `raw_payload`.
- Read [Training](training.md) if your next step is a PyTorch input pipeline.
