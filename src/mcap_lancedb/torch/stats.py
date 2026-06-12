from __future__ import annotations

from dataclasses import dataclass


@dataclass
class FetchStats:
    """Live counters across a DataLoader iteration.

    Poll between batches to read samples/sec and the bytes-fetched headline
    that proves lazy blob fetch (the 6.63% fetch-ratio demo number).
    """

    rows_seen: int = 0
    bytes_fetched: int = 0
    batches_yielded: int = 0
    elapsed_s: float = 0.0
    total_blob_bytes: int = 0
    eligible_rows: int = 0

    def samples_per_sec(self) -> float:
        if self.elapsed_s <= 0:
            return 0.0
        return self.rows_seen / self.elapsed_s

    def fetch_ratio(self) -> float:
        if self.total_blob_bytes <= 0:
            return 0.0
        return self.bytes_fetched / self.total_blob_bytes


@dataclass
class TrainStepReport:
    """Outcome of a `run_steps(...)` invocation."""

    steps: int
    rows_seen: int
    bytes_fetched: int
    elapsed_s: float
    device: str
    total_blob_bytes: int = 0

    def samples_per_sec(self) -> float:
        if self.elapsed_s <= 0:
            return 0.0
        return self.rows_seen / self.elapsed_s

    def fetch_ratio(self) -> float:
        if self.total_blob_bytes <= 0:
            return 0.0
        return self.bytes_fetched / self.total_blob_bytes


__all__ = ["FetchStats", "TrainStepReport"]
