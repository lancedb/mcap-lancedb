"""Blob-column fetch helpers for LanceDB tables.

`fetch_blobs` is the single seam for materializing `large_binary` / BlobType
bytes from a LanceDB wide table.  Both the PyTorch DataLoader path
(`mcap_lancedb.torch`) and the Streamlit UI use this helper, which drops down to
the underlying `lance.LanceDataset` because `lancedb.Table` does not yet expose
`take_blobs`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def _coerce_to_lance_dataset(handle: Any) -> Any:
    """Return a `lance.LanceDataset` from a lancedb.Table or a bare dataset."""
    if hasattr(handle, "to_lance"):
        return handle.to_lance()
    return handle


def fetch_blobs(handle: Any, column: str, indices: Iterable[int]) -> list[bytes]:
    """Read blob bytes for `indices` (row positions) from `column`.

    Accepts either a `lancedb.Table` or a `lance.LanceDataset`. Indices are
    0-based row positions in scan order.  Returns a list of `bytes`, one per
    requested index, in input order. Duplicate and unsorted scattered indices
    are handled natively by `take_blobs` (Lance >= 7.0).
    """
    ds = _coerce_to_lance_dataset(handle)
    idx_list = [int(i) for i in indices]
    if not idx_list:
        return []
    blob_files = ds.take_blobs(column, indices=idx_list)
    return [b.read() for b in blob_files]


__all__ = ["fetch_blobs"]
