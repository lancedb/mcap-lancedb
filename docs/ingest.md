# Ingest

`mcap-lancedb` has two ingest surfaces:

- `mcap-lancedb ingest` for shell and CI workflows.
- `mcap_lancedb.ingest()` / `McapSource` for Python workflows.

## CLI

```bash
mcap-lancedb ingest SOURCE_MCAP DEST_LANCE [OPTIONS]
```

Important options:

| Option | Default | Meaning |
|---|---|---|
| `--mode` | `create` | Write mode passed to Lance: usually `create`, `overwrite`, or `append`. |
| `--batch-size` | `1024` | Arrow batch size. Use smaller values for image-heavy or point-cloud-heavy logs. |
| `--topics` | all topics | Comma-separated topic allowlist. |
| `--log-id` | source filename stem | Value stamped into the `log_id` column. |
| `--replace` | false | In append mode, delete existing rows for the same `log_id` before appending. |
| `--no-plugins` | false | Disable entry-point plugin discovery. |

## Python API

```python
from mcap_lancedb import ingest

rows = ingest(
    "scene-0061.mcap",
    "./drives.lance",
    mode="overwrite",
    batch_size=512,
    topics=["/CAM_FRONT"],
    log_id="scene-0061",
    plugins=[],
)
```

## Append and Replace Semantics

Append workflows often re-run ingest for a single log. To avoid accidental
duplicates, `ingest(..., mode="append")` checks whether rows already exist for
the incoming `log_id`.

- If no rows exist, append proceeds.
- If rows exist and `replace=False`, ingest raises.
- If rows exist and `replace=True`, old rows for that `log_id` are deleted
  before appending.

## Topic Filtering

Topic filtering happens before rows are added to the batch buffer:

```python
source = McapSource("drive.mcap", topics=["/camera/front", "/imu"])
```

Use topic filters when you want a narrow camera-only table or a quick smoke run
over a large log.

## Decoder Routing

Routing happens in this order:

1. `DecoderRegistry` chooses a decoder from `(message_encoding, schema.encoding)`.
2. Exact schema-name builders route known messages.
3. Structural matchers route compatible schemas into built-in columns.
4. Plugin builders and plugin structural matchers may add or override routes.
5. Decoded-but-unrouted messages land in `custom` when `custom_fallback=True`.
6. Unknown or failed decodes land in `raw_payload`.

This makes ingest conservative: it should preserve every message even when
schema coverage is incomplete.

## Storage Options

For Python S3 workflows, pass storage options through to source reads and Lance
writes:

```python
ingest(
    "s3://raw/drive.mcap",
    "s3://lake/drives.lance",
    mode="append",
    storage_options={"region": "us-east-1"},
)
```

For local paths, no storage options are needed.
