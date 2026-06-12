"""PyTorch-compatible dataset over the MCAP wide table's blob columns.

``WideTableDataset`` is a standard ``torch.utils.data.IterableDataset``
subclass.  ``build_dataloader`` returns a plain ``torch.utils.data.DataLoader``
wrapping it — no custom DataLoader class, no monkey-patching.

The specialisation lives entirely in the dataset:

- ``__init__``: resolves an optional slice name to ``(version, where,
  columns)``, calls ``tbl.checkout(version)`` to pin the Lance manifest, then
  does a metadata-only Arrow scan to enumerate eligible row offsets.  No blob
  bytes are read at this stage.
- ``__iter__``: walks the row plan in ``fetch_batch_size`` windows, calls
  ``fetch_blobs`` once per blob column per window, passes each row's raw bytes
  to ``decode_fn``, and yields the result.

``decode_fn`` defaults to a JPEG→ImageNet-normalised float32 tensor, but any
``Callable[[bytes], Any]`` works — pointcloud decoders, depth maps, tokenisers,
identity (return raw bytes to a custom collate).  The only requirement is that
all samples returned by one dataset instance are collatable by the DataLoader's
``collate_fn``.

Public API::

    from mcap_lancedb.torch import build_dataloader, WideTableDataset

    # Default: JPEG → (3, 224, 224) float32 tensor, filtered + version-pinned
    # by a resolved slice spec (the caller resolves the slice name).
    loader = build_dataloader("s3://bucket/drives.lance", "drives",
                              spec=my_slice_spec)
    for batch in loader:
        loss = model(batch)

    # Custom decoder — raw bytes to your own format
    loader = build_dataloader("s3://bucket/drives.lance", "drives",
                              columns=("pointcloud",),
                              decode_fn=my_pointcloud_decoder)
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, Protocol, runtime_checkable

import numpy as np

from mcap_lancedb.blob import fetch_blobs
from mcap_lancedb.schema import PAYLOAD_BLOB_COLUMNS
from mcap_lancedb.torch.stats import FetchStats, TrainStepReport


@runtime_checkable
class SliceSpec(Protocol):
    """Structural contract for a saved training-set slice.

    ``build_dataloader``/``build_permutation_dataloader`` consume exactly
    these five attributes to resolve a slice to a version-pinned, filtered,
    column-projected loader. Any object carrying them satisfies the
    protocol — notably ``curate_lancedb.slices.SliceSpec`` (which has these
    plus curation bookkeeping). This is the dependency-inversion seam that
    lets mcap-lancedb accept slices **without importing curate-lancedb**: the
    caller (e.g. the demo, which keeps curate-lancedb) resolves a slice *name*
    to a spec object and passes it via ``spec=``.

    ``materialised_uri`` — when set, the loader opens ``base_table`` from
    that pre-materialised dataset and ignores ``base_version``/``where_clause``;
    otherwise it pins ``base_version`` and applies ``where_clause`` against
    the base table.
    """

    base_table: str
    base_version: int | None
    where_clause: str | None
    columns: Sequence[str]
    materialised_uri: str | None

_DEFAULT_COLUMNS: tuple[str, ...] = ("compressed_image",)
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

# Composite identity tuple used to map predicate-filter results back to
# scan-order offsets when `where=` is set.  Unique per row in the wide schema.
_IDENTITY_COLUMNS: tuple[str, ...] = (
    "log_id",
    "log_time_ns",
    "topic",
    "sequence",
)

# Parallel struct child field used as nullity probe.  blob `is_valid` is
# unreliable on Lance v2 (Day 4 finding); the struct child fields are safe.
_NULLITY_FIELD: dict[str, str] = {
    "compressed_image": "format",
    "image": "encoding",
}


class WideTableDataset:
    """Standard ``IterableDataset`` over any blob column in the MCAP wide table.

    This is a plain ``torch.utils.data.IterableDataset`` subclass.
    ``build_dataloader`` returns a plain ``torch.utils.data.DataLoader``
    wrapping it — standard ``num_workers``, ``pin_memory``, ``prefetch_factor``,
    and custom samplers all work unchanged.

    **Two phases:**

    1. *Init* — metadata-only Arrow scan enumerates row offsets where the
       requested column is non-null.  No blob bytes are read.
    2. *Iter* — walks the row plan in ``fetch_batch_size`` windows, fetching a
       whole window per ``fetch_blobs`` call (one call per blob column),
       passes each row's raw bytes to ``decode_fn``, yields the result.

    **``decode_fn``** — required; any ``Callable[[bytes], Any]``.  The dataset
    makes no assumption about what the bytes contain or what the model expects.
    Use ``decode_jpeg`` from this module for camera columns, or supply your own::

        from mcap_lancedb.torch import WideTableDataset, decode_jpeg

        # Camera column → ImageNet-normalised (3, H, W) float32 tensor
        ds = WideTableDataset(tbl, columns=("compressed_image",),
                              decode_fn=decode_jpeg)

        # Pointcloud column → whatever your model needs
        ds = WideTableDataset(tbl, columns=("pointcloud",),
                              decode_fn=my_pc_decoder)

        # Raw bytes — handle decode in collate_fn
        ds = WideTableDataset(tbl, columns=("compressed_image",),
                              decode_fn=lambda b: b)
    """

    def __init__(
        self,
        tbl: Any,
        *,
        decode_fn: Callable[[bytes], Any],
        columns: Iterable[str] = _DEFAULT_COLUMNS,
        version: str | int | None = None,
        where: str | None = None,
        shuffle: bool = False,
        seed: int = 42,
        max_rows: int | None = None,
        fetch_batch_size: int = 32,
        stats: FetchStats | None = None,
    ) -> None:
        try:
            from torch.utils.data import IterableDataset

            self.__class__ = type(
                "WideTableDataset",
                (self.__class__, IterableDataset),
                {},
            )
            IterableDataset.__init__(self)
        except ImportError:
            pass

        self.tbl = tbl
        self.columns: tuple[str, ...] = tuple(columns)
        bad_cols = [c for c in self.columns if c not in PAYLOAD_BLOB_COLUMNS]
        if bad_cols:
            raise ValueError(
                f"Unsupported columns {bad_cols}; expected any of "
                f"{sorted(PAYLOAD_BLOB_COLUMNS)}"
            )
        self.shuffle = bool(shuffle)
        self.seed = int(seed)
        self.fetch_batch_size = max(1, int(fetch_batch_size))
        self.decode_fn: Callable[[bytes], Any] = decode_fn
        self.where = where.strip() if where else None
        self.stats = stats if stats is not None else FetchStats()
        if version is not None:
            tbl.checkout(version)
        self.row_plan = self._plan_rows(max_rows)
        self.stats.eligible_rows = len(self.row_plan)
        self.stats.total_blob_bytes = sum(size for _, _, size in self.row_plan)

    def _plan_rows(self, max_rows: int | None) -> list[tuple[int, str, int]]:
        """Return ``[(offset, blob_column, blob_size_bytes), ...]`` in scan order."""
        ds = self.tbl.to_lance()
        present_meta = [c for c in self.columns if c in ds.schema.names]
        present_blob = [PAYLOAD_BLOB_COLUMNS[c] for c in present_meta]
        if not present_meta:
            return []
        scan_cols = list(present_meta) + list(present_blob)
        if self.where:
            scan_cols = list(scan_cols) + [
                c for c in _IDENTITY_COLUMNS if c not in scan_cols
            ]
        arrow = ds.scanner(columns=scan_cols).to_table()

        keep_offsets: set[int] | None = None
        if self.where:
            keep_offsets = self._evaluate_filter(ds, arrow)

        plan: list[tuple[int, str, int]] = []
        for col in present_meta:
            child = _NULLITY_FIELD[col]
            child_vals = arrow.column(col).combine_chunks().field(child).to_pylist()
            blob_col = PAYLOAD_BLOB_COLUMNS[col]
            blob_refs = arrow.column(blob_col).combine_chunks()
            sizes = self._extract_blob_sizes(blob_refs)
            for i, v in enumerate(child_vals):
                if v is None:
                    continue
                if keep_offsets is not None and i not in keep_offsets:
                    continue
                size = sizes[i] if sizes else 0
                if size <= 0:
                    continue
                plan.append((i, blob_col, size))
        plan.sort(key=lambda p: p[0])
        if max_rows is not None and max_rows > 0:
            plan = plan[:max_rows]
        return plan

    def _evaluate_filter(self, ds: Any, full_arrow: Any) -> set[int]:
        """Evaluate ``self.where`` via Lance's SQL parser; return matching offsets."""
        full_ids = list(
            zip(
                full_arrow.column("log_id").to_pylist(),
                full_arrow.column("log_time_ns").to_pylist(),
                full_arrow.column("topic").to_pylist(),
                full_arrow.column("sequence").to_pylist(),
                strict=True,
            )
        )
        id_to_offset = {ident: i for i, ident in enumerate(full_ids)}
        filtered = ds.scanner(
            columns=list(_IDENTITY_COLUMNS), filter=self.where
        ).to_table()
        filt_ids = list(
            zip(
                filtered.column("log_id").to_pylist(),
                filtered.column("log_time_ns").to_pylist(),
                filtered.column("topic").to_pylist(),
                filtered.column("sequence").to_pylist(),
                strict=True,
            )
        )
        return {id_to_offset[i] for i in filt_ids if i in id_to_offset}

    @staticmethod
    def _extract_blob_sizes(arr: Any) -> list[int]:
        import pyarrow as pa

        if pa.types.is_struct(arr.type):
            try:
                return arr.field("size").to_pylist()
            except (KeyError, AttributeError):
                return []
        if pa.types.is_binary(arr.type) or pa.types.is_large_binary(arr.type):
            return [len(b) if b is not None else 0 for b in arr.to_pylist()]
        return []

    def total_rows(self) -> int:
        return len(self.row_plan)

    def __len__(self) -> int:
        return len(self.row_plan)

    def __iter__(self) -> Iterator[Any]:
        import torch

        plan = list(self.row_plan)
        if self.shuffle:
            rng = np.random.default_rng(self.seed)
            rng.shuffle(plan)
        worker_info = torch.utils.data.get_worker_info()
        if worker_info is not None:
            plan = plan[worker_info.id :: worker_info.num_workers]
        t0 = time.perf_counter()
        bsz = self.fetch_batch_size
        for start in range(0, len(plan), bsz):
            window = plan[start : start + bsz]
            # One `fetch_blobs` call per blob column in the window instead of
            # one per row — amortizes the per-call `take_blobs` setup cost
            # (~10x fetch throughput vs per-row; see
            # docs/research/lerobot-inline-binary-spike/).
            offsets_by_col: dict[str, list[int]] = {}
            for offset, blob_col, _size in window:
                offsets_by_col.setdefault(blob_col, []).append(offset)
            fetched: dict[str, Iterator[bytes]] = {
                col: iter(fetch_blobs(self.tbl, col, offsets))
                for col, offsets in offsets_by_col.items()
            }
            for _offset, blob_col, _size in window:
                data = next(fetched[blob_col])
                self.stats.bytes_fetched += len(data)
                self.stats.rows_seen += 1
                self.stats.elapsed_s = time.perf_counter() - t0
                yield self.decode_fn(data)


def decode_jpeg(data: bytes, size: int = 224) -> Any:
    """Decode JPEG/PNG bytes → ImageNet-normalised ``(3, size, size)`` float32 tensor.

    A ready-made ``decode_fn`` for ``compressed_image`` / ``image`` columns.
    Pass ``functools.partial(decode_jpeg, size=320)`` to change the output size.
    """
    import torch

    with io.BytesIO(data) as buf:
        from PIL import Image

        with Image.open(buf) as im:
            rgb = im.convert("RGB").resize((size, size), Image.BILINEAR)
            arr = np.asarray(rgb, dtype=np.float32) / 255.0
    arr = (arr - _IMAGENET_MEAN) / _IMAGENET_STD
    arr = np.transpose(arr, (2, 0, 1))
    return torch.from_numpy(np.ascontiguousarray(arr))


def _stack_collate(samples: list[Any]) -> Any:
    import torch

    return torch.stack(samples, dim=0)


def build_dataloader(
    s3_uri: str | None,
    table: str,
    *,
    decode_fn: Callable[[bytes], Any],
    spec: SliceSpec | None = None,
    version: str | int | None = None,
    where: str | None = None,
    columns: Iterable[str] = _DEFAULT_COLUMNS,
    batch_size: int = 8,
    shuffle: bool = True,
    num_workers: int = 0,
    max_rows: int | None = None,
    fetch_batch_size: int = 32,
    storage_options: dict[str, str] | None = None,
    tbl: Any | None = None,
) -> Any:
    """Return a ``DataLoader`` over the wide table's blob columns.

    ``decode_fn`` — required; any ``Callable[[bytes], Any]`` passed through to
    ``WideTableDataset``.  Use ``decode_jpeg`` for camera columns, supply your
    own for anything else (pointclouds, depth maps, raw tokens, ...).

    Three calling conventions:

    - ``build_dataloader(s3_uri, table, spec=<SliceSpec>)`` — drive the loader
      from a resolved slice spec (any object satisfying :class:`SliceSpec`);
      it pins version, filter, and columns. mcap-lancedb does **not** resolve
      slice *names* — the caller looks the name up (e.g. via
      ``curate_lancedb.slices.get_slice``) and passes the resulting spec here,
      keeping mcap-lancedb free of any curation dependency.
    - ``build_dataloader(s3_uri, table, version=..., where=...)`` — open and
      filter directly.
    - ``build_dataloader(None, table, tbl=<lancedb.Table>)`` — reuse an
      already-open table (tests and notebooks).
    """
    from torch.utils.data import DataLoader

    if spec is not None:
        if tbl is not None:
            raise ValueError(
                "build_dataloader(spec=..., tbl=...) is unsupported; "
                "pass s3_uri so the slice can be resolved via lancedb.connect()"
            )
        if s3_uri is None:
            raise ValueError("build_dataloader(spec=...) requires s3_uri")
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
        columns = spec.columns

    if tbl is None:
        if s3_uri is None:
            raise ValueError("build_dataloader requires either s3_uri or tbl")
        import lancedb

        db = lancedb.connect(s3_uri, storage_options=storage_options or None)
        tbl = db.open_table(table)

    ds = WideTableDataset(
        tbl,
        decode_fn=decode_fn,
        columns=columns,
        version=version,
        where=where,
        shuffle=shuffle,
        max_rows=max_rows,
        fetch_batch_size=fetch_batch_size,
    )
    return DataLoader(
        ds,
        batch_size=batch_size,
        num_workers=num_workers,
        collate_fn=_stack_collate,
    )


def run_steps(
    loader: Any,
    *,
    steps: int = 10,
    device: str | None = None,
    model: Any = None,
) -> TrainStepReport:
    """Run ``steps`` forward passes; return a ``TrainStepReport``.

    Used by both ``mcap-lancedb ingest`` CLI and the Streamlit Train page.
    Inject ``model=`` in tests to skip the torchvision download.
    """
    import torch

    target_device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    if model is None:
        from torchvision.models import ResNet18_Weights, resnet18

        model = resnet18(weights=ResNet18_Weights.DEFAULT)
    model = model.to(target_device).eval()

    ds: WideTableDataset = loader.dataset
    stats = ds.stats

    t0 = time.perf_counter()
    seen = 0
    with torch.no_grad():
        for i, batch in enumerate(loader):
            if i >= steps:
                break
            batch = batch.to(target_device)
            _ = model(batch)
            stats.batches_yielded += 1
            seen += batch.shape[0]
    elapsed = time.perf_counter() - t0
    return TrainStepReport(
        steps=min(steps, stats.batches_yielded),
        rows_seen=seen,
        bytes_fetched=stats.bytes_fetched,
        elapsed_s=elapsed,
        device=target_device,
        total_blob_bytes=stats.total_blob_bytes,
    )


# Backwards-compatible alias
WideTableImageDataset = WideTableDataset

__all__ = [
    "SliceSpec",
    "WideTableDataset",
    "WideTableImageDataset",
    "decode_jpeg",
    "build_dataloader",
    "run_steps",
]
