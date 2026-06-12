"""PointCloud2 binary decoder — no Streamlit or lancedb dependency."""

from __future__ import annotations

import numpy as np

# sensor_msgs/PointField datatype byte → (numpy dtype string, byte width)
PC2_DTYPE: dict[int, tuple[str, int]] = {
    1: ("int8", 1), 2: ("uint8", 1), 3: ("int16", 2), 4: ("uint16", 2),
    5: ("int32", 4), 6: ("uint32", 4), 7: ("float32", 4), 8: ("float64", 8),
}
PC2_MAX_PTS = 20_000


def decode_pointcloud2(
    data_bytes: bytes,
    point_step: int,
    fields: list[dict],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None] | None:
    """Decode raw PointCloud2 bytes into (x, y, z, intensity) float32 arrays.

    Returns None if x or y fields are absent or the buffer is empty.
    Downsamples deterministically to `PC2_MAX_PTS` points when larger.
    """
    if not data_bytes or point_step <= 0:
        return None
    n_pts = len(data_bytes) // point_step
    if n_pts == 0:
        return None
    arr = np.frombuffer(data_bytes, dtype=np.uint8).reshape(n_pts, point_step)

    def _field(name: str) -> np.ndarray | None:
        for f in fields:
            if f.get("name") == name:
                dt, sz = PC2_DTYPE.get(int(f.get("datatype", 7)), ("float32", 4))
                off = int(f.get("offset", 0))
                if off + sz > point_step:
                    return None
                return np.frombuffer(
                    arr[:, off : off + sz].tobytes(), dtype=np.dtype(dt)
                ).astype(np.float32)
        return None

    x = _field("x")
    y = _field("y")
    z = _field("z")
    if x is None or y is None:
        return None
    z = z if z is not None else np.zeros(n_pts, dtype=np.float32)

    mask = np.isfinite(x) & np.isfinite(y) & np.isfinite(z)
    x, y, z = x[mask], y[mask], z[mask]
    intensity = _field("intensity")
    if intensity is not None:
        intensity = intensity[mask]

    if len(x) > PC2_MAX_PTS:
        rng = np.random.default_rng(0)
        idx = rng.choice(len(x), PC2_MAX_PTS, replace=False)
        x, y, z = x[idx], y[idx], z[idx]
        if intensity is not None:
            intensity = intensity[idx]

    return x, y, z, intensity
