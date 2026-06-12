"""Flatten a decoded-but-unrouted message into the generic `custom` column.

Backlog 0009 Phase 3. When a message decodes but matches no typed column
(no exact-name builder, no structural matcher, no plug-in), its top-level
fields are flattened into the `custom` column — a
``list<element: struct<key: string, value: string>>`` — instead of being
dropped to ``raw_payload``. This keeps an unbounded variety of in-house
message types in a single fixed column, inspectable and queryable, rather
than as opaque bytes.

The projection is deliberately lossy and best-effort:
- only *top-level* fields (no deep recursion — keeps per-row size bounded),
- scalar values stringified verbatim,
- bytes rendered as ``<bytes:N>`` (never inlined — a payload-bearing
  message must not bloat the row),
- nested / complex values JSON-encoded (``default=str``) and length-capped.

A customer who needs a typed, lossless column ships a plug-in (Phase 2)
and re-ingests; ``custom`` is the "at least it's not opaque" tier.
"""

from __future__ import annotations

import json
from typing import Any

from mcap_lancedb.messages.matchers import field_names

#: Cap on a single stringified value, so one pathological field can't bloat
#: the row. Longer values are truncated with an ellipsis marker.
_MAX_VALUE_LEN = 512


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<bytes:{len(bytes(value))}>"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        s = str(value)
    else:
        try:
            s = json.dumps(value, default=str)
        except Exception:
            s = repr(value)
    if len(s) > _MAX_VALUE_LEN:
        s = s[: _MAX_VALUE_LEN - 3] + "..."
    return s


def _get(msg: Any, key: str) -> Any:
    if isinstance(msg, dict):
        return msg.get(key)
    return getattr(msg, key, None)


def flatten_custom(msg: Any) -> list[dict[str, str]]:
    """Top-level fields of a decoded message as ``[{key, value}, ...]``.

    Keys are sorted for stable, deterministic output (same message ->
    same row, regardless of field iteration order). Returns ``[]`` for a
    message with no introspectable fields rather than raising.
    """
    out: list[dict[str, str]] = []
    for key in sorted(field_names(msg)):
        out.append({"key": str(key), "value": _stringify(_get(msg, key))})
    return out


__all__ = ["flatten_custom"]
