# Training

`mcap-lancedb` supports two training-read patterns:

1. Read existing payload columns lazily.
2. Materialize an inline `train_frame` column and read through
   `lancedb.permutation.Permutation`.

The right choice depends on payload size, batch size, storage backend, and where
decode happens.

## Blob Payload Path

`WideTableDataset` plans eligible row offsets with metadata-only scans, then
fetches payload bytes in batches.

```python
import lancedb
from mcap_lancedb.torch import WideTableDataset, decode_jpeg

db = lancedb.connect("./lake")
table = db.open_table("drives")

dataset = WideTableDataset(
    table,
    columns=("compressed_image",),
    decode_fn=decode_jpeg,
    where="topic = '/CAM_FRONT'",
    fetch_batch_size=32,
)
```

Use this path when:

- you already have blob payload columns,
- you want metadata scans to stay cheap,
- you do not want to materialize a training-specific column yet.

## Inline Frame Path

`PermutationFrameDataset` reads a plain binary column such as `train_frame`.
Create that column with `materialize_train_frames()`:

```python
import lance
from mcap_lancedb.torch import materialize_train_frames

ds = lance.dataset("./lake/drives.lance")
report = materialize_train_frames(
    ds,
    src_blob_col="compressed_image_data",
    dst_col="train_frame",
    size=224,
)
print(report)
```

Then use the permutation-backed reader:

```python
import lancedb
from mcap_lancedb.torch import build_permutation_dataloader

db = lancedb.connect("./lake")
table = db.open_table("drives")

loader = build_permutation_dataloader(
    table,
    column="train_frame",
    batch_size=32,
    shuffle=True,
)
```

Use this path when:

- training repeatedly reads the same camera frames,
- fetch-path overhead dominates end-to-end time,
- you want map-style DataLoader behavior.

## Benchmark

Run synthetic data:

```bash
mcap-lancedb benchmark --rows 2000 --batch 32 --device auto
```

Run an existing lake:

```bash
mcap-lancedb benchmark --lake s3://bucket/lake --table drives --json report.json
```

The benchmark compares:

- blob-v2 per-row fetch,
- blob-v2 batched fetch,
- inline binary + `Permutation`.

Interpret benchmark results with care. CPU JPEG decode can dominate end-to-end
throughput, while GPU decode can expose storage fetch overhead again.

## Slice Integration

The torch helpers accept a structural `SliceSpec` protocol instead of importing
a curation package. Any object with the expected fields can describe:

- base table,
- version,
- where clause,
- columns,
- optional materialized URI.

This keeps `mcap-lancedb` independent while letting downstream curation systems
pin reproducible training slices.
