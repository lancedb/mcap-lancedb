"""Packaged train-loader benchmark (backlog 0015).

Promotes the one-off spike in ``docs/research/lerobot-inline-binary-spike/`` into
a parameterized, importable benchmark — analogous to lerobot-lancedb's
``benchmark.py`` — so users (and we) can measure train-loader throughput on their
own data and hardware, especially the GPU NVJPEG path the dev mac can't exercise.

It builds (or opens) one wide-schema Lance table whose camera frames are stored
*twice* — once as Lance blob-v2 (``compressed_image_data``, the demo/UI layout)
and once as plain ``pa.binary()`` (``train_frame``, the lerobot-lancedb training
layout) — with byte-identical JPEGs, then times three read paths over a shuffled
full pass:

- **A — blob-v2 per-row**: ``fetch_blobs(tbl, col, [off])`` one row at a time
  (the naive ``WideTableDataset`` semantics).
- **C — blob-v2 batched**: one ``fetch_blobs(tbl, col, offsets)`` per minibatch.
- **B — inline + Permutation**: ``Permutation`` over the inline ``pa.binary()``
  column, one ``__getitems__(offsets)`` per minibatch (the lerobot path that
  :class:`mcap_lancedb.torch.PermutationFrameDataset` ships).

Decode is the *same* function on both sides for a given device, so the measured
gap is the fetch path, not the decoder. Each loader is timed twice: ``FETCH-ONLY``
(decode excluded) and ``END-TO-END`` (decode included).

The qualitative findings it reproduces (from the spike): batching the existing
blob-v2 column buys ~10x on the fetch path; switching that batched fetch to
inline buys a further ~1.2x; end-to-end on CPU the win shrinks to ~1.6x because
PIL decode dominates — a floor, not the GPU number (NVJPEG collapses decode, after
which the fetch edge re-dominates).

Run::

    mcap-lancedb benchmark                       # synthetic, auto device
    mcap-lancedb benchmark --rows 2000 --batch 32
    mcap-lancedb benchmark --lake s3://bucket/lake.lance --table drives
    python -m mcap_lancedb.benchmark            # same, module entry
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import numpy as np
import pyarrow as pa

from mcap_lancedb.schema import build_schema

# Columns the synthetic fixture populates with non-null content. Everything else
# in the wide schema is null-filled programmatically so the fixture survives
# schema growth (Day-7 went 19 -> 35 columns; hardcoding a column list rots).
_INLINE_COLUMN = "train_frame"
_BLOB_COLUMN = "compressed_image_data"
_META_COLUMN = "compressed_image"


# --------------------------------------------------------------------------- #
# Fixture
# --------------------------------------------------------------------------- #
def _make_jpeg(rng: np.random.Generator, w: int, h: int, quality: int) -> bytes:
    from PIL import Image

    arr = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def build_synthetic_lake(
    db_dir: str | Path,
    *,
    n_rows: int,
    img_w: int,
    img_h: int,
    jpeg_quality: int = 85,
    table_name: str = "drives",
) -> tuple[str, int]:
    """Write a wide-schema Lance table carrying ``n_rows`` synthetic camera frames.

    Writes ``<db_dir>/<table_name>.lance`` so the directory works as a
    ``lancedb.connect(db_dir).open_table(table_name)`` target. Frames are stored
    twice — as blob-v2 ``compressed_image_data`` and inline ``train_frame``
    (``pa.binary()``) — with byte-identical content, so the only variable between
    the loaders is the fetch path. Every other schema column is null-filled.
    Returns ``(connect_uri, total_jpeg_bytes)`` where ``connect_uri`` is
    ``db_dir``.
    """
    import lance

    schema = build_schema()
    rng = np.random.default_rng(0)
    jpegs = [_make_jpeg(rng, img_w, img_h, jpeg_quality) for _ in range(n_rows)]
    total_bytes = sum(len(j) for j in jpegs)

    # Null-fill every base column, then override the handful we exercise.
    arrays: dict[str, pa.Array] = {
        f.name: pa.nulls(n_rows, type=f.type) for f in schema
    }
    arrays["log_id"] = pa.array([f"drive_{i % 2:02d}" for i in range(n_rows)], pa.string())
    arrays["source_uri"] = pa.array(["mock://benchmark.mcap"] * n_rows, pa.string())
    arrays["log_time_ns"] = pa.array(list(range(n_rows)), pa.int64())
    arrays["publish_time_ns"] = pa.array(list(range(n_rows)), pa.int64())
    arrays["sequence"] = pa.array(list(range(n_rows)), pa.uint32())
    arrays["channel_id"] = pa.array([1] * n_rows, pa.uint16())
    arrays["schema_id"] = pa.array([1] * n_rows, pa.uint16())
    arrays["topic"] = pa.array(["/CAM_FRONT/image_rect_compressed"] * n_rows, pa.string())
    arrays["schema_name"] = pa.array(["foxglove.CompressedImage"] * n_rows, pa.string())
    arrays["schema_fingerprint"] = pa.array(["fp"] * n_rows, pa.string())
    meta_type = next(f.type for f in schema if f.name == _META_COLUMN)
    arrays[_META_COLUMN] = pa.StructArray.from_arrays(
        [pa.array(["jpeg"] * n_rows, pa.string()),
         pa.array(["cam_front"] * n_rows, pa.string())],
        fields=list(meta_type),
    )
    arrays[_BLOB_COLUMN] = pa.array(jpegs, type=pa.large_binary())

    # Inline column is not part of the base schema (it's added by
    # materialize_train_frames in production); append it here for the benchmark.
    out_schema = pa.schema(list(schema) + [pa.field(_INLINE_COLUMN, pa.binary())])
    cols = [f.name for f in schema]
    table = pa.table(
        [arrays[c] for c in cols] + [pa.array(jpegs, type=pa.binary())],
        schema=out_schema,
    )
    db_path = Path(db_dir)
    db_path.mkdir(parents=True, exist_ok=True)
    lance.write_dataset(table, str(db_path / f"{table_name}.lance"))
    return str(db_path), total_bytes


# --------------------------------------------------------------------------- #
# Decode
# --------------------------------------------------------------------------- #
def resolve_device(device: str) -> str:
    """Resolve ``"auto"`` to ``"cuda"`` when available, else ``"cpu"``."""
    if device != "auto":
        return device
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


def _make_batch_decoder(device: str, size: int) -> Callable[[list[bytes]], Any]:
    """Return a ``list[bytes] -> decoded`` function for the resolved device.

    CPU uses per-image PIL (``mcap_lancedb.torch.decode_jpeg``); CUDA uses the
    batched NVJPEG path (``torchvision_batch_decoder``) — the same decoders the
    production loaders use, so the benchmark measures the real cost.
    """
    if device == "cpu":
        from mcap_lancedb.torch import decode_jpeg

        return lambda blobs: [decode_jpeg(b, size=size) for b in blobs]

    from mcap_lancedb.torch import torchvision_batch_decoder

    return torchvision_batch_decoder(size=size, device=device)


# --------------------------------------------------------------------------- #
# Loaders (faithful to the spike; use production fetch seams)
# --------------------------------------------------------------------------- #
def _shuffled_offsets(n: int) -> list[int]:
    return [int(i) for i in np.random.default_rng(1).permutation(n)]


def _loader_blobv2_perrow(
    tbl: Any, order: list[int], batch: int, decode: Callable | None
) -> tuple[int, int, float]:
    from mcap_lancedb.blob import fetch_blobs

    t0 = time.perf_counter()
    rows = nbytes = 0
    for off in order:
        raw = fetch_blobs(tbl, _BLOB_COLUMN, [off])[0]
        nbytes += len(raw)
        if decode is not None:
            decode([raw])
        rows += 1
    return rows, nbytes, time.perf_counter() - t0


def _loader_blobv2_batched(
    tbl: Any, order: list[int], batch: int, decode: Callable | None
) -> tuple[int, int, float]:
    from mcap_lancedb.blob import fetch_blobs

    t0 = time.perf_counter()
    rows = nbytes = 0
    for start in range(0, len(order), batch):
        offsets = order[start : start + batch]
        raws = fetch_blobs(tbl, _BLOB_COLUMN, offsets)
        for raw in raws:
            nbytes += len(raw)
            rows += 1
        if decode is not None:
            decode(raws)
    return rows, nbytes, time.perf_counter() - t0


def _loader_inline_permutation(
    tbl: Any, order: list[int], batch: int, decode: Callable | None
) -> tuple[int, int, float]:
    from lancedb.permutation import Permutation, permutation_builder

    perm_tbl = permutation_builder(tbl).filter(f"{_INLINE_COLUMN} IS NOT NULL").execute()
    perm = (
        Permutation.from_tables(tbl, perm_tbl)
        .select_columns([_INLINE_COLUMN])
        .with_format("arrow")
    )
    t0 = time.perf_counter()
    rows = nbytes = 0
    for start in range(0, len(order), batch):
        offsets = order[start : start + batch]
        out = perm.__getitems__(offsets)
        raws = [cell.as_py() for cell in out.column(_INLINE_COLUMN)]
        for raw in raws:
            nbytes += len(raw)
            rows += 1
        if decode is not None:
            decode(raws)
    return rows, nbytes, time.perf_counter() - t0


_LOADERS: dict[str, tuple[str, Callable]] = {
    "blobv2_perrow": ("A blob-v2 per-row", _loader_blobv2_perrow),
    "blobv2_batched": ("C blob-v2 batched", _loader_blobv2_batched),
    "inline_permutation": ("B inline + Permutation", _loader_inline_permutation),
}


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
@dataclass
class LoaderResult:
    """One layout's measurement on one mode (fetch-only or end-to-end)."""

    key: str
    label: str
    decode: bool
    rows: int
    bytes_fetched: int
    elapsed_seconds: float

    @property
    def rows_per_second(self) -> float:
        return self.rows / self.elapsed_seconds if self.elapsed_seconds else 0.0

    @property
    def megabytes_per_second(self) -> float:
        return self.bytes_fetched / 1e6 / self.elapsed_seconds if self.elapsed_seconds else 0.0


@dataclass
class BenchmarkReport:
    """Structured benchmark output — JSON-serializable, README-table ready."""

    lancedb_version: str
    device: str
    n_rows: int
    img_w: int
    img_h: int
    batch_size: int
    total_bytes: int
    source: str
    results: list[LoaderResult] = field(default_factory=list)

    def _by(self, key: str, decode: bool) -> LoaderResult | None:
        for r in self.results:
            if r.key == key and r.decode == decode:
                return r
        return None

    def effects(self, *, decode: bool) -> dict[str, float | None]:
        """Spike's headline ratios for one mode: A->C, C->B, A->B (rows/s)."""
        a = self._by("blobv2_perrow", decode)
        c = self._by("blobv2_batched", decode)
        b = self._by("inline_permutation", decode)

        def ratio(x: LoaderResult | None, y: LoaderResult | None) -> float | None:
            if not x or not y or not x.rows_per_second:
                return None
            return y.rows_per_second / x.rows_per_second

        return {
            "batching_A_to_C": ratio(a, c),
            "inline_C_to_B": ratio(c, b),
            "combined_A_to_B": ratio(a, b),
        }

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "lancedb_version": self.lancedb_version,
            "device": self.device,
            "n_rows": self.n_rows,
            "img_w": self.img_w,
            "img_h": self.img_h,
            "batch_size": self.batch_size,
            "total_bytes": self.total_bytes,
            "source": self.source,
            "results": [
                {
                    **asdict(r),
                    "rows_per_second": r.rows_per_second,
                    "megabytes_per_second": r.megabytes_per_second,
                }
                for r in self.results
            ],
            "effects": {
                "fetch_only": self.effects(decode=False),
                "end_to_end": self.effects(decode=True),
            },
        }
        return out


def format_report(report: BenchmarkReport) -> str:
    """Render a human-readable text report (CLI / README paste)."""
    lines: list[str] = []
    lines.append(
        f"lancedb {report.lancedb_version}  |  device={report.device}  |  "
        f"{report.n_rows} rows  {report.img_w}x{report.img_h} JPEG  |  "
        f"total {report.total_bytes / 1e6:.1f} MB  batch {report.batch_size}  "
        f"|  source={report.source}"
    )
    for decode, title in ((False, "FETCH-ONLY (decode excluded)"),
                          (True, "END-TO-END (decode included)")):
        mode_results = [r for r in report.results if r.decode == decode]
        if not mode_results:
            continue
        lines.append(f"\n{title}")
        for r in mode_results:
            lines.append(
                f"  {r.label:<26} {r.elapsed_seconds * 1e3:8.1f}ms  "
                f"{r.rows_per_second:8.1f} rows/s  {r.megabytes_per_second:7.1f} MB/s"
            )
        eff = report.effects(decode=decode)

        def fmt(v: float | None) -> str:
            return f"{v:.2f}x" if v is not None else "n/a"

        lines.append(
            f"    batching (A->C): {fmt(eff['batching_A_to_C'])}   "
            f"inline (C->B): {fmt(eff['inline_C_to_B'])}   "
            f"combined (A->B): {fmt(eff['combined_A_to_B'])}"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def _best(fn: Callable, tbl: Any, order: list[int], batch: int,
          decode: Callable | None, trials: int) -> tuple[int, int, float]:
    fn(tbl, order, batch, decode)  # warm
    runs = [fn(tbl, order, batch, decode) for _ in range(trials)]
    return min(runs, key=lambda r: r[2])  # fastest wall-clock


def run_benchmark(
    *,
    n_rows: int = 600,
    img_w: int = 320,
    img_h: int = 240,
    batch_size: int = 16,
    device: str = "auto",
    decode_size: int = 224,
    trials: int = 3,
    lake: str | None = None,
    table: str = "drives",
    storage_options: dict[str, str] | None = None,
    layouts: Sequence[str] | None = None,
    modes: Sequence[str] = ("fetch", "decode"),
) -> BenchmarkReport:
    """Run the train-loader benchmark and return a structured report.

    With ``lake=None`` (default) a deterministic synthetic table is built in a
    temp dir. Pass ``lake=<uri>`` + ``table`` to benchmark a real lake; the
    inline layout is skipped (with a note) unless the table already carries the
    ``train_frame`` column (created by
    :func:`mcap_lancedb.torch.materialize_train_frames`).
    """
    import lancedb

    resolved = resolve_device(device)
    if device == "cuda" and resolved != "cuda":  # pragma: no cover - env-dependent
        raise RuntimeError("device='cuda' requested but torch.cuda is unavailable")

    if lake is None:
        tmp = Path(mkdtemp(prefix="mcap-lancedb-bench-"))
        uri, total_bytes = build_synthetic_lake(
            tmp, n_rows=n_rows, img_w=img_w, img_h=img_h, table_name=table,
        )
        db = lancedb.connect(uri)
        source = "synthetic"
    else:
        db = lancedb.connect(lake, storage_options=storage_options or None)
        uri = lake
        source = lake

    tbl = db.open_table(table)
    n = tbl.count_rows()

    have_inline = _INLINE_COLUMN in tbl.schema.names
    requested = list(layouts) if layouts else list(_LOADERS)
    if not have_inline and "inline_permutation" in requested:
        requested.remove("inline_permutation")

    # On a real lake, derive total_bytes / dims from the blob column itself.
    if lake is not None:
        from mcap_lancedb.blob import fetch_blobs

        sample = fetch_blobs(tbl, _BLOB_COLUMN, list(range(min(n, 64))))
        avg = sum(len(s) for s in sample) / len(sample) if sample else 0
        total_bytes = int(avg * n)
        img_w = img_h = 0  # unknown / heterogeneous on a real lake

    order = _shuffled_offsets(n)
    want_decode = []
    if "fetch" in modes:
        want_decode.append(False)
    if "decode" in modes:
        want_decode.append(True)

    report = BenchmarkReport(
        lancedb_version=lancedb.__version__,
        device=resolved,
        n_rows=n,
        img_w=img_w,
        img_h=img_h,
        batch_size=batch_size,
        total_bytes=total_bytes,
        source=source,
    )
    for decode_on in want_decode:
        decoder = _make_batch_decoder(resolved, decode_size) if decode_on else None
        for key in requested:
            label, fn = _LOADERS[key]
            rows, nbytes, elapsed = _best(fn, tbl, order, batch_size, decoder, trials)
            report.results.append(
                LoaderResult(
                    key=key, label=label, decode=decode_on,
                    rows=rows, bytes_fetched=nbytes, elapsed_seconds=elapsed,
                )
            )
    return report


def main(argv: list[str] | None = None) -> None:  # pragma: no cover - thin CLI shim
    import argparse

    p = argparse.ArgumentParser(description="mcap-lancedb train-loader benchmark")
    p.add_argument("--rows", type=int, default=600)
    p.add_argument("--img-w", type=int, default=320)
    p.add_argument("--img-h", type=int, default=240)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--device", default="auto", help="auto | cpu | cuda")
    p.add_argument("--decode-size", type=int, default=224)
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--lake", default=None, help="connect URI of a real lake (optional)")
    p.add_argument("--table", default="drives")
    p.add_argument("--json", default=None, help="write the structured report to this path")
    args = p.parse_args(argv)

    report = run_benchmark(
        n_rows=args.rows, img_w=args.img_w, img_h=args.img_h, batch_size=args.batch,
        device=args.device, decode_size=args.decode_size, trials=args.trials,
        lake=args.lake, table=args.table,
    )
    print(format_report(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2))
        print(f"\nwrote {args.json}")


if __name__ == "__main__":  # pragma: no cover
    main()


__all__ = [
    "BenchmarkReport",
    "LoaderResult",
    "build_synthetic_lake",
    "format_report",
    "resolve_device",
    "run_benchmark",
]
