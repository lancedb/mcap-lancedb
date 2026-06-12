"""Inline-binary + Permutation training path (backlog 0002).

The decision in `.miagent/backlog/0002-*` — backed by the spike in
`docs/research/lerobot-inline-binary-spike/` — is that training frames should
be stored as a plain ``pa.binary()`` column (the lerobot-lancedb layout) and
read through ``lancedb.permutation.Permutation``, NOT as Lance blob-v2 read via
``take_blobs``. Two reasons:

- **Enterprise.** blob-v2 has no remote read path (`RemoteTable.to_lance()` and
  `to_pandas(blob_mode=)` both raise; no `Table.take_blobs`). Inline binary
  comes back through ordinary scan/Permutation paths, which work remotely.
- **Simplicity.** Permutation's offset addressing + SQL filter pushdown replace
  the hand-rolled row-planning / predicate-remap / blob-size machinery in
  ``WideTableDataset``.

This module ships beside ``WideTableDataset`` (it does not replace it — blob-v2
stays for the UI mosaic / pointcloud columns where metadata-only scans must not
read payload bytes).

Two pieces:

- :func:`materialize_train_frames` — one-time local prep: read the blob-v2
  camera column, (optionally) downsize, and write an inline ``pa.binary()``
  ``train_frame`` column via ``Dataset.add_columns``. Uses ``take_blobs``, which
  is fine here because materialization runs locally against the built lake.
- :class:`PermutationFrameDataset` / :func:`build_permutation_dataloader` — the
  read path: a map-style dataset over the inline column. Being map-style (it has
  ``__len__`` + ``__getitems__``) it gets DataLoader shuffling via the sampler
  and batched fetch for free — no manual shuffle/worker-sharding. Like
  lerobot-lancedb it decodes the **whole minibatch in one call** via
  :func:`torchvision_batch_decoder` (NVJPEG on CUDA, libjpeg-turbo on CPU) —
  this batch GPU decode is where the inline layout's throughput win shows up.

``num_workers > 0`` needs lancedb >= 0.32 (Permutation fork-safety, #3335/#3339;
there is no 0.31.x release — those betas shipped in 0.32.0). The project pins
lancedb >= 0.33, so this is comfortably satisfied; the single-process path has
no version floor.
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcap_lancedb.schema import PAYLOAD_BLOB_COLUMNS
from mcap_lancedb.torch.dataset import SliceSpec
from mcap_lancedb.torch.stats import FetchStats

# Parallel struct child field used as a nullity probe (blob `is_valid` is
# unreliable on Lance v2; the struct child fields are safe — Day-4 finding).
_NULLITY_FIELD: dict[str, str] = {
    "compressed_image": "format",
    "image": "encoding",
}

# Reverse of PAYLOAD_BLOB_COLUMNS: blob payload column -> metadata struct column.
_META_FOR_BLOB: dict[str, str] = {v: k for k, v in PAYLOAD_BLOB_COLUMNS.items()}

_DEFAULT_INLINE_COLUMN = "train_frame"
_IMAGENET_MEAN = (0.485, 0.456, 0.406)
_IMAGENET_STD = (0.229, 0.224, 0.225)


def torchvision_batch_decoder(
    size: int = 224,
    *,
    device: str = "auto",
    normalize: bool = True,
) -> Callable[[list[bytes]], Any]:
    """Return a batch JPEG decoder: ``list[bytes] -> (N, 3, size, size)`` float32.

    Decodes the entire minibatch in one ``torchvision.io.decode_jpeg`` call —
    NVJPEG on CUDA, libjpeg-turbo on CPU — then resizes + ImageNet-normalizes on
    the same device. This mirrors lerobot-lancedb's decode path; on GPU it is
    where the inline-binary layout's throughput advantage materializes (decode
    collapses, batched fetch dominates).
    """
    import torch
    import torch.nn.functional as F
    from torchvision.io import decode_jpeg

    dev = ("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device
    mean = torch.tensor(_IMAGENET_MEAN, device=dev).view(3, 1, 1)
    std = torch.tensor(_IMAGENET_STD, device=dev).view(3, 1, 1)

    def _decode(blobs: list[bytes]) -> Any:
        if not blobs:
            return torch.empty((0, 3, size, size), device=dev)
        buffers = [torch.frombuffer(bytearray(b), dtype=torch.uint8) for b in blobs]
        decoded = decode_jpeg(buffers, device=dev)  # list of (3, H, W) uint8
        out = []
        for img in decoded:
            x = img.float().div_(255.0)
            x = F.interpolate(
                x.unsqueeze(0), size=(size, size), mode="bilinear", align_corners=False
            ).squeeze(0)
            if normalize:
                x = (x - mean) / std
            out.append(x)
        return torch.stack(out, dim=0)

    return _decode


@dataclass
class MaterializeReport:
    """Outcome of :func:`materialize_train_frames`."""

    source_column: str
    inline_column: str
    matched_rows: int
    total_rows: int
    inline_bytes: int
    resized_to: int | None
    elapsed_seconds: float

    @property
    def bytes_saved_vs_source(self) -> int | None:
        return None  # source size not tracked; resize ratio is the proxy


def _present_offsets(ds: Any, meta_col: str) -> list[int]:
    """Scan-order offsets where ``meta_col``'s nullity-probe child is non-null."""
    child = _NULLITY_FIELD[meta_col]
    arrow = ds.scanner(columns=[meta_col]).to_table()
    vals = arrow.column(meta_col).combine_chunks().field(child).to_pylist()
    return [i for i, v in enumerate(vals) if v is not None]


def _resize_jpeg(data: bytes, size: int, quality: int) -> bytes:
    from PIL import Image

    with io.BytesIO(data) as src:
        with Image.open(src) as im:
            rgb = im.convert("RGB").resize((size, size), Image.BILINEAR)
    out = io.BytesIO()
    rgb.save(out, format="JPEG", quality=quality)
    return out.getvalue()


def materialize_train_frames(
    ds: Any,
    *,
    src_blob_col: str = "compressed_image_data",
    dst_col: str = _DEFAULT_INLINE_COLUMN,
    size: int | None = None,
    jpeg_quality: int = 90,
    batch_size: int = 32,
) -> MaterializeReport:
    """Write an inline ``pa.binary()`` ``dst_col`` derived from ``src_blob_col``.

    ``ds`` is a ``lance.LanceDataset`` (e.g. ``lance.dataset(uri)``). The new
    column holds JPEG bytes at the rows where the source camera column is
    present, null elsewhere — aligned to dataset scan order so
    ``Dataset.add_columns`` writes them next to the right rows.

    ``size=None`` copies the source bytes verbatim (lossless, isolates the
    storage-layout change). ``size=224`` re-encodes to ``224x224`` JPEG — a
    smaller inline column for faster training reads.
    """
    import pyarrow as pa

    if src_blob_col not in _META_FOR_BLOB:
        raise ValueError(
            f"{src_blob_col!r} is not a known blob payload column; "
            f"expected one of {sorted(_META_FOR_BLOB)}"
        )
    meta_col = _META_FOR_BLOB[src_blob_col]
    total = ds.count_rows()
    offsets = _present_offsets(ds, meta_col)

    t0 = time.perf_counter()
    values: list[bytes | None] = [None] * total
    inline_bytes = 0
    for start in range(0, len(offsets), batch_size):
        chunk = offsets[start : start + batch_size]
        blob_files = ds.take_blobs(src_blob_col, indices=chunk)
        for off, bf in zip(chunk, blob_files, strict=True):
            raw = bf.read()
            frame = _resize_jpeg(raw, size, jpeg_quality) if size else raw
            values[off] = frame
            inline_bytes += len(frame)
    elapsed = time.perf_counter() - t0

    ds.add_columns(pa.table({dst_col: pa.array(values, type=pa.binary())}))

    return MaterializeReport(
        source_column=src_blob_col,
        inline_column=dst_col,
        matched_rows=len(offsets),
        total_rows=total,
        inline_bytes=inline_bytes,
        resized_to=size,
        elapsed_seconds=elapsed,
    )


class PermutationFrameDataset:
    """Map-style dataset over an inline ``pa.binary()`` column via Permutation.

    Map-style (``__len__`` + ``__getitems__``) so a plain
    ``torch.utils.data.DataLoader(shuffle=...)`` drives sampling and batched
    fetch — no manual shuffle or worker-sharding. ``__getitems__`` issues one
    ``Permutation.__getitems__`` per minibatch (offset-addressed) and decodes
    the whole minibatch in one call.

    Decoding goes through a single ``batch_decode_fn: list[bytes] -> batch``
    (a per-image decoder is just ``lambda blobs: [f(b) for b in blobs]``).
    Defaults to :func:`torchvision_batch_decoder` (batch GPU/CPU JPEG decode,
    lerobot-style). The return value is unbound to per-sample items to keep the
    map-style contract; a tensor ``(N, ...)`` or a list both work.
    """

    def __init__(
        self,
        tbl: Any,
        *,
        batch_decode_fn: Callable[[list[bytes]], Any] | None = None,
        column: str = _DEFAULT_INLINE_COLUMN,
        version: str | int | None = None,
        where: str | None = None,
        stats: FetchStats | None = None,
    ) -> None:
        from lancedb.permutation import Permutation, permutation_builder

        if version is not None:
            tbl.checkout(version)
        self.column = column
        self.batch_decode_fn = batch_decode_fn or torchvision_batch_decoder()
        self.stats = stats if stats is not None else FetchStats()

        predicate = f"{column} IS NOT NULL"
        if where and where.strip():
            predicate = f"({where.strip()}) AND {predicate}"

        perm_tbl = permutation_builder(tbl).filter(predicate).execute()
        self.perm = (
            Permutation.from_tables(tbl, perm_tbl)
            .select_columns([column])
            .with_format("arrow")
        )
        self._n = int(self.perm.num_rows)
        self.stats.eligible_rows = self._n
        self._t0: float | None = None
        # `total_blob_bytes` (the blob-v2 "% of payload fetched" headline) is
        # left 0: inline columns carry no cheap size metadata, and computing it
        # would re-read every frame — the opposite of the point. `bytes_fetched`
        # + `samples_per_sec` are the meaningful metrics for this path.

    def __len__(self) -> int:
        return self._n

    def __getitems__(self, indices: list[int]) -> list[Any]:
        if self._t0 is None:
            self._t0 = time.perf_counter()
        batch = self.perm.__getitems__(list(indices))
        raws = [cell.as_py() for cell in batch.column(self.column)]
        for raw in raws:
            self.stats.bytes_fetched += len(raw)
            self.stats.rows_seen += 1
        # One decode call for the whole minibatch (GPU NVJPEG when available).
        # Returned tensor is unbound to per-sample items to keep the map-style
        # contract; DataLoader's collate restacks them.
        decoded = list(self.batch_decode_fn(raws))
        self.stats.elapsed_s = time.perf_counter() - self._t0
        return decoded

    def __getitem__(self, index: int) -> Any:
        return self.__getitems__([index])[0]


def _stack_collate(samples: list[Any]) -> Any:
    import torch

    return torch.stack(samples, dim=0)


def build_permutation_dataloader(
    s3_uri: str | None,
    table: str,
    *,
    batch_decode_fn: Callable[[list[bytes]], Any] | None = None,
    column: str = _DEFAULT_INLINE_COLUMN,
    spec: SliceSpec | None = None,
    version: str | int | None = None,
    where: str | None = None,
    batch_size: int = 8,
    shuffle: bool = True,
    num_workers: int = 0,
    storage_options: dict[str, str] | None = None,
    tbl: Any | None = None,
) -> Any:
    """Return a ``DataLoader`` over an inline-binary frame column via Permutation.

    Connection conventions mirror ``build_dataloader``:

    - ``build_permutation_dataloader(s3_uri, table, ...)`` — open by URI.
    - ``build_permutation_dataloader(s3_uri, table, spec=<SliceSpec>)`` — drive
      version/filter from a resolved slice spec (the caller resolves the slice
      name; mcap-lancedb stays free of any curation dependency). The inline
      ``column`` is unaffected — slice ``columns`` apply to the blob-payload
      loader, not the single inline-frame column read here.
    - ``build_permutation_dataloader(None, table, tbl=<lancedb.Table>)`` — reuse
      an already-open table (tests / notebooks).

    ``num_workers > 0`` requires lancedb >= 0.32 (Permutation fork-safety; there
    is no 0.31.x release). The project pins >= 0.33, so this gate is a safety net
    for looser environments rather than something the demo hits.
    """
    from torch.utils.data import DataLoader

    if num_workers and num_workers > 0:
        import lancedb

        if tuple(int(p) for p in lancedb.__version__.split(".")[:2]) < (0, 32):
            raise RuntimeError(
                "num_workers > 0 needs lancedb >= 0.32 (Permutation fork-safety); "
                f"installed {lancedb.__version__}. Use num_workers=0."
            )

    if spec is not None:
        if tbl is not None:
            raise ValueError(
                "build_permutation_dataloader(spec=..., tbl=...) is unsupported; "
                "pass s3_uri so the slice can be resolved via lancedb.connect()"
            )
        if s3_uri is None:
            raise ValueError("build_permutation_dataloader(spec=...) requires s3_uri")
        import lancedb

        db = lancedb.connect(s3_uri, storage_options=storage_options or None)
        if spec.materialised_uri:
            mat_db = lancedb.connect(
                spec.materialised_uri, storage_options=storage_options or None
            )
            tbl = mat_db.open_table(spec.base_table)
            version = None
            where = None
        else:
            tbl = db.open_table(spec.base_table)
            version = spec.base_version
            where = spec.where_clause

    if tbl is None:
        if s3_uri is None:
            raise ValueError("build_permutation_dataloader requires either s3_uri or tbl")
        import lancedb

        db = lancedb.connect(s3_uri, storage_options=storage_options or None)
        tbl = db.open_table(table)

    ds = PermutationFrameDataset(
        tbl,
        batch_decode_fn=batch_decode_fn,
        column=column,
        version=version,
        where=where,
    )
    return DataLoader(
        ds,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        collate_fn=_stack_collate,
    )


__all__ = [
    "MaterializeReport",
    "PermutationFrameDataset",
    "build_permutation_dataloader",
    "materialize_train_frames",
    "torchvision_batch_decoder",
]
