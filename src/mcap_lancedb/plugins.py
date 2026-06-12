"""Plug-in builder registry — let a customer add typed columns without
forking the repo (backlog 0009, Phase 2, "path B option (i)").

Phase 1 (structural typing, decision 0013) made the *existing* 16 typed
columns cover unseen schema_names by shape. But it can't help when a
customer has a sensor we have no column for — e.g. a proprietary
`acme.SteeringSnapshot`. This module is the honest-extensibility surface:
a customer ships a small package that contributes a `BuilderPlugin`, and
ingest grows a new typed column for their type. No demo-repo edit.

A plugin contributes:
- ``column``       — the new typed-column name (added to the wide schema)
- ``arrow_type``   — the column's Arrow struct type
- ``builder``      — a ``StructBuilder`` turning decoded msgs -> StructArray
- ``schema_names`` — exact schema_names that route here (registry entries)
- ``blob_column``  — optional parallel ``large_binary`` payload column
- ``matcher``      — optional structural predicate (Phase-1 fallback)

Discovery is via ``importlib.metadata`` entry points under the
``mcap_lancedb.builders`` group::

    [project.entry-points."mcap_lancedb.builders"]
    acme = "acme_lance_plugin:builders"

The entry point resolves to a ``BuilderPlugin``, a list of them, or a
zero-arg callable returning either. ``McapSource`` takes the discovered
list explicitly (``plugins=...``) so programmatic use stays deterministic;
the ``demo ingest`` CLI does the discovery and passes the result in.

Customer entries take precedence over the built-in registry for any
overlapping ``schema_name`` (lets a customer override our routing for a
schema we also know).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import pyarrow as pa

from mcap_lancedb.messages.matchers import MatchPredicate, StructuralMatcher
from mcap_lancedb.messages.sensor import StructBuilder

#: Entry-point group customers register their builder loaders under.
ENTRY_POINT_GROUP = "mcap_lancedb.builders"


@dataclass(frozen=True)
class BuilderPlugin:
    """One customer-contributed typed column + its routing.

    ``column`` may name a *new* column (extends the wide schema) or an
    *existing* built-in column (just adds schema_name routing / a
    structural matcher into it — no schema growth). ``arrow_type`` is
    required either way but is only used to grow the schema when the
    column is new.
    """

    column: str
    arrow_type: pa.DataType
    builder: StructBuilder
    schema_names: tuple[str, ...] = ()
    blob_column: str | None = None
    matcher: MatchPredicate | None = None
    nullable: bool = True

    def __post_init__(self) -> None:
        if not self.column or not self.column.isidentifier():
            raise ValueError(
                f"BuilderPlugin.column must be a valid identifier, got {self.column!r}"
            )
        if not isinstance(self.arrow_type, pa.DataType):
            raise TypeError(
                f"BuilderPlugin.arrow_type must be a pyarrow DataType, got {type(self.arrow_type)}"
            )
        if not callable(self.builder):
            raise TypeError("BuilderPlugin.builder must be callable")


# A loader may be a plugin, an iterable of plugins, or a zero-arg callable
# returning either — `coerce_plugins` normalises all three.
PluginSource = (
    BuilderPlugin | Iterable["BuilderPlugin"] | Callable[[], Any]
)

# Reserved column names a plugin may not claim as a *new* column.
_RESERVED_COLUMNS = frozenset(
    {
        "log_id",
        "source_uri",
        "log_time_ns",
        "publish_time_ns",
        "sequence",
        "channel_id",
        "schema_id",
        "topic",
        "schema_name",
        "schema_fingerprint",
        "raw_payload",
        "raw_encoding",
        "decode_error",
    }
)


def coerce_plugins(source: PluginSource) -> list[BuilderPlugin]:
    """Normalise a plugin / iterable / callable into a list of plugins."""
    if callable(source) and not isinstance(source, BuilderPlugin):
        source = source()
    if isinstance(source, BuilderPlugin):
        return [source]
    plugins = list(source)
    for p in plugins:
        if not isinstance(p, BuilderPlugin):
            raise TypeError(f"expected BuilderPlugin, got {type(p)}")
    return plugins


def discover_plugins(group: str = ENTRY_POINT_GROUP) -> list[BuilderPlugin]:
    """Load all `BuilderPlugin`s registered under ``group`` via entry points.

    A failed entry point (import error, bad return) is skipped with no
    hard failure — one broken customer plugin must not block ingest of
    everything else. Returns plugins in entry-point order.
    """
    from importlib.metadata import entry_points

    out: list[BuilderPlugin] = []
    try:
        eps = entry_points(group=group)
    except TypeError:
        # Python <3.10 entry_points() takes no kwargs; filter manually.
        eps = entry_points().get(group, [])  # type: ignore[attr-defined]
    for ep in eps:
        try:
            out.extend(coerce_plugins(ep.load()))
        except Exception:
            # Skip a broken plugin rather than abort the whole ingest.
            continue
    return out


# --- extraction helpers (pure data; consumed by schema.py + source.py) ----


def validate_plugins(plugins: list[BuilderPlugin], base_columns: Iterable[str]) -> None:
    """Reject plugins that collide with reserved or each other's *new* columns.

    A plugin column that matches an existing built-in typed column is
    allowed (it routes into that column without growing the schema); a
    collision with a universal/raw column or with another plugin's new
    column is an error.
    """
    base = set(base_columns)
    seen: set[str] = set()
    for p in plugins:
        if p.column in _RESERVED_COLUMNS:
            raise ValueError(
                f"plugin column {p.column!r} collides with a reserved column"
            )
        if p.column in base:
            continue  # routes into an existing typed column — fine
        if p.column in seen:
            raise ValueError(
                f"two plugins define the same new column {p.column!r}"
            )
        seen.add(p.column)


def new_typed_fields(
    plugins: list[BuilderPlugin], base_columns: Iterable[str]
) -> list[pa.Field]:
    """Arrow fields for plugin columns that are NOT already in the schema."""
    base = set(base_columns)
    fields: list[pa.Field] = []
    emitted: set[str] = set()
    for p in plugins:
        if p.column in base or p.column in emitted:
            continue
        fields.append(pa.field(p.column, p.arrow_type, nullable=p.nullable))
        emitted.add(p.column)
    return fields


def new_blob_fields(
    plugins: list[BuilderPlugin], base_blob_columns: Iterable[str]
) -> list[str]:
    """Names of blob columns plugins introduce that aren't already present."""
    base = set(base_blob_columns)
    names: list[str] = []
    for p in plugins:
        if p.blob_column and p.blob_column not in base and p.blob_column not in names:
            names.append(p.blob_column)
    return names


def plugin_builders(
    plugins: list[BuilderPlugin],
) -> dict[str, tuple[str, StructBuilder]]:
    """``schema_name -> (column, builder)`` entries contributed by plugins.

    Later plugins win on a duplicate schema_name; the caller merges this
    over the built-in registry so customer entries take precedence.
    """
    out: dict[str, tuple[str, StructBuilder]] = {}
    for p in plugins:
        for name in p.schema_names:
            out[name] = (p.column, p.builder)
    return out


def plugin_matchers(plugins: list[BuilderPlugin]) -> list[StructuralMatcher]:
    """Structural matchers contributed by plugins (those with a ``matcher``)."""
    return [
        (p.column, p.builder, p.matcher)
        for p in plugins
        if p.matcher is not None
    ]


def plugin_blob_map(plugins: list[BuilderPlugin]) -> dict[str, str]:
    """``column -> blob_column`` for plugins that carry payload bytes."""
    return {p.column: p.blob_column for p in plugins if p.blob_column}


__all__ = [
    "BuilderPlugin",
    "ENTRY_POINT_GROUP",
    "coerce_plugins",
    "discover_plugins",
    "validate_plugins",
    "new_typed_fields",
    "new_blob_fields",
    "plugin_builders",
    "plugin_matchers",
    "plugin_blob_map",
]
