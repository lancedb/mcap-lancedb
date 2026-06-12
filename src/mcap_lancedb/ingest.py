"""Top-level ingest() entry point: MCAP file -> LanceDB wide-table dataset."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import lance
import pyarrow as pa

from mcap_lancedb.plugins import BuilderPlugin, discover_plugins
from mcap_lancedb.source import McapSource


def ingest(
    mcap_path: str | Path,
    dest_uri: str,
    *,
    mode: str = "create",
    batch_size: int = 1024,
    topics: list[str] | None = None,
    log_id: str | None = None,
    storage_options: dict[str, str] | None = None,
    replace: bool = False,
    progress: bool = False,
    plugins: list[BuilderPlugin] | None = None,
    custom_fallback: bool = True,
) -> int:
    """Ingest an MCAP file into a LanceDB wide-table dataset.

    Parameters
    ----------
    mcap_path:
        Local path or ``s3://`` URI of the source MCAP.
    dest_uri:
        URI of the destination Lance dataset (local path or ``s3://``).
    mode:
        ``"create"`` | ``"overwrite"`` | ``"append"`` — passed through to
        ``lance.write_dataset``.
    batch_size:
        Arrow RecordBatch size. Lower values (64–256) reduce peak memory
        for image/LiDAR-heavy MCAPs; 1024 is fine for scalar-only topics.
    topics:
        Optional topic allowlist. ``None`` means "all topics".
    log_id:
        Identifier stamped on every row's ``log_id`` column. Defaults to
        the MCAP filename stem.
    storage_options:
        AWS / GCS credentials forwarded to ``lance.write_dataset`` and the
        S3 reader. Pass ``{"region": "us-east-1"}`` etc.
    replace:
        In ``append`` mode: if rows for ``log_id`` already exist in the
        destination table, delete them first before appending. Without this
        flag the call raises on a duplicate ``log_id``.
    progress:
        If True, print a simple per-batch progress line to stdout.
    plugins:
        Customer builder plug-ins that add typed columns (backlog 0009
        Phase 2). ``None`` (default) auto-discovers installed plug-ins via
        the ``mcap_lancedb.builders`` entry-point group — "drop in a plug-in
        and ingest just grows the column." Pass ``[]`` to disable
        discovery, or an explicit list to bypass entry points. (The
        lower-level :class:`McapSource` does *not* auto-discover — it takes
        plug-ins explicitly — so programmatic streaming stays deterministic.)
    custom_fallback:
        When True (default), a message that decodes but matches no typed
        column flattens its fields into the generic ``custom`` column
        instead of dropping to ``raw_payload`` (backlog 0009 Phase 3).
        Pass False for the pre-Phase-3 behaviour (unrouted -> raw_payload).

    Returns
    -------
    int
        Number of rows written.

    Examples
    --------
    >>> from mcap_lancedb import ingest
    >>> n = ingest("scene-0061.mcap", "s3://my-bucket/drives.lance", mode="append")
    >>> print(f"wrote {n:,} rows")
    """
    if plugins is None:
        plugins = discover_plugins()
    src_storage = storage_options or {}
    src = McapSource(
        mcap_path,
        batch_size=batch_size,
        storage_options=src_storage,
        log_id=log_id,
        topics=topics,
        plugins=plugins,
        custom_fallback=custom_fallback,
    )

    dest_uri = str(dest_uri)
    if mode == "append":
        _enforce_reingest_guard(dest_uri, src.log_id, storage_options, replace)

    t0 = time.perf_counter()

    def _batches():
        for batch in src.scan_as_stream():
            if progress:
                print(f"  batch: {batch.num_rows} rows", flush=True)
            yield batch

    reader = pa.RecordBatchReader.from_batches(src.schema, _batches())
    write_kwargs: dict[str, Any] = {"schema": src.schema, "mode": mode}
    if storage_options:
        write_kwargs["storage_options"] = storage_options
    lance.write_dataset(reader, dest_uri, **write_kwargs)

    elapsed = time.perf_counter() - t0
    ds = lance.dataset(dest_uri, storage_options=storage_options)
    written = ds.count_rows()
    if progress:
        rate = written / elapsed if elapsed > 0 else 0.0
        print(f"ingest ok — {written:,} rows in {elapsed:.1f}s ({rate:,.0f} msg/s)")
    return written


def _enforce_reingest_guard(
    dest_uri: str,
    new_log_id: str,
    storage_options: dict[str, str] | None,
    replace: bool,
) -> None:
    """Refuse (or delete) existing rows for ``new_log_id`` in append mode."""
    try:
        ds = lance.dataset(dest_uri, storage_options=storage_options or {})
    except Exception:
        return  # table doesn't exist yet — nothing to guard

    import pyarrow.compute as pc

    arrow = ds.to_table(columns=["log_id"], filter=pc.equal(pc.field("log_id"), new_log_id))
    existing = len(arrow)
    if existing == 0:
        return

    if not replace:
        raise RuntimeError(
            f"ingest refused — {existing:,} rows for log_id '{new_log_id}' already exist "
            f"in {dest_uri}. Pass replace=True to delete them first."
        )

    tbl = lance.dataset(dest_uri, storage_options=storage_options or {})
    tbl.delete(f"log_id = '{new_log_id}'")
