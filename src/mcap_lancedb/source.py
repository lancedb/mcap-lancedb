"""McapSource: a rescannable Arrow stream over an MCAP file.

Day 3 contract:
- Accepts a local path or an `s3://` URI.
- Exposes `.schema` from `build_schema()`.
- `.scan_as_stream()` yields `pa.RecordBatch` objects; calling it twice
  reopens the underlying MCAP and reproduces identical batches.
- Decodes known sensor schemas via the `DecoderRegistry` and routes each
  decoded message into the matching typed struct column
  (`image` / `compressed_image` / `pointcloud` / `imu` / `navsat`).
  Schemas without a registered builder fall through to `raw_payload` +
  `raw_encoding`. Exactly one payload column is non-null per row.

Day 4 extends this:
- The default builder set fuses sensor_msgs/* and foxglove.* builders so
  ROS2-flavored and foxglove-flavored MCAPs both populate the same wide
  table.
- Builders return `(StructArray, optional list[bytes|None])`. When a
  payload list is present, the bytes are written to the matching
  top-level large_binary column (`image_data` / `compressed_image_data`
  / `pointcloud_data`) per `schema.PAYLOAD_BLOB_COLUMNS`. This keeps
  blob bytes out of the metadata structs (which Lance silently drops
  on read in pylance 4.0.1) and on the Lance v2 blob sidecar path.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

import pyarrow as pa
import pyarrow.compute as pc
from mcap.reader import make_reader

from mcap_lancedb.custom import flatten_custom
from mcap_lancedb.decoders import DecoderRegistry
from mcap_lancedb.messages.foxglove import FOXGLOVE_BUILDERS
from mcap_lancedb.messages.matchers import (
    StructuralMatcher,
    default_structural_matchers,
)
from mcap_lancedb.messages.sensor import SENSOR_BUILDERS, StructBuilder
from mcap_lancedb.plugins import (
    BuilderPlugin,
    plugin_blob_map,
    plugin_builders,
    plugin_matchers,
    validate_plugins,
)
from mcap_lancedb.schema import (
    CUSTOM_COLUMN,
    PAYLOAD_BLOB_COLUMNS,
    TYPED_STRUCT_COLUMNS,
    build_schema,
)

DEFAULT_BATCH_SIZE = 1024


def default_builders() -> dict[str, tuple[str, StructBuilder]]:
    """Combined sensor_msgs + foxglove_msgs builder registry."""
    builders: dict[str, tuple[str, StructBuilder]] = {}
    builders.update(SENSOR_BUILDERS)
    builders.update(FOXGLOVE_BUILDERS)
    return builders


class McapSource:
    """Rescannable Arrow stream over an MCAP file."""

    def __init__(
        self,
        path: str | Path,
        *,
        log_id: str | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        storage_options: dict[str, str] | None = None,
        decoder_registry: DecoderRegistry | None = None,
        sensor_builders: dict[str, tuple[str, StructBuilder]] | None = None,
        structural_matchers: list[StructuralMatcher] | None = None,
        plugins: list[BuilderPlugin] | None = None,
        custom_fallback: bool = True,
        topics: list[str] | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError(f"batch_size must be positive, got {batch_size}")
        # Local paths get resolved to absolute so `source_uri` stays traceable
        # after `cd` / build-script reshuffles. `s3://...` and other URIs are
        # already absolute by construction and pass through untouched.
        raw_path = str(path)
        if raw_path.startswith("s3://") or "://" in raw_path:
            self._path = raw_path
        else:
            self._path = str(Path(raw_path).expanduser().resolve())
        self._batch_size = batch_size
        self._storage_options = dict(storage_options or {})
        self._log_id = log_id or _default_log_id(self._path)
        self._decoder_registry = decoder_registry or DecoderRegistry.default()

        # Customer plug-in builders (backlog 0009 Phase 2). Each may add a
        # new typed column (extends the schema), exact schema_name routing,
        # and/or a structural matcher. Validated against the built-in
        # columns; customer entries take precedence on schema_name overlap.
        self._plugins = list(plugins) if plugins is not None else []
        validate_plugins(self._plugins, TYPED_STRUCT_COLUMNS)

        self._schema = build_schema(self._plugins)

        self._builders = (
            dict(sensor_builders) if sensor_builders is not None else default_builders()
        )
        # Plugin exact-routing entries layered last so a customer can
        # override the built-in registry for a schema_name we also know.
        self._builders.update(plugin_builders(self._plugins))

        # Structural-typing fallback: consulted only when a row's
        # schema_name has no exact builder entry. Pass an empty list to
        # disable (exact-registry-only routing). Plugin matchers are
        # appended after the built-ins (built-ins keep priority).
        self._structural_matchers = (
            list(structural_matchers)
            if structural_matchers is not None
            else default_structural_matchers()
        )
        self._structural_matchers += plugin_matchers(self._plugins)

        # Effective typed-column list + blob map, widened by any plugin
        # that introduces a *new* column (plugins routing into an existing
        # built-in column add no new entry).
        base_typed = set(TYPED_STRUCT_COLUMNS)
        new_cols: list[str] = []
        for p in self._plugins:
            if p.column not in base_typed and p.column not in new_cols:
                new_cols.append(p.column)
        self._typed_columns = TYPED_STRUCT_COLUMNS + tuple(new_cols)
        self._blob_columns = {**PAYLOAD_BLOB_COLUMNS, **plugin_blob_map(self._plugins)}

        # Phase 3: route decoded-but-unrouted rows into the generic `custom`
        # column instead of raw_payload. Off -> those rows fall to
        # raw_payload (pre-Phase-3 behaviour). The column always exists in
        # the schema either way.
        self._custom_fallback = custom_fallback

        self._topics = list(topics) if topics is not None else None

    @property
    def path(self) -> str:
        return self._path

    @property
    def log_id(self) -> str:
        return self._log_id

    @property
    def schema(self) -> pa.Schema:
        return self._schema

    @property
    def batch_size(self) -> int:
        return self._batch_size

    def __iter__(self) -> Iterator[pa.RecordBatch]:
        return self.scan_as_stream()

    def scan_as_stream(self) -> Iterator[pa.RecordBatch]:
        """Yield Arrow RecordBatches matching :attr:`schema`.

        Reopens the MCAP on every call — safe to invoke multiple times.
        """
        with self._open_stream() as stream:
            reader = make_reader(stream)
            yield from self._batches(reader)

    def row_count(self) -> int:
        with self._open_stream() as stream:
            reader = make_reader(stream)
            summary = reader.get_summary()
        if summary is None or summary.statistics is None:
            return 0
        return int(summary.statistics.message_count)

    @contextmanager
    def _open_stream(self) -> Iterator[IO[bytes]]:
        if self._path.startswith("s3://"):
            yield from _open_s3(self._path, self._storage_options)
        else:
            with open(self._path, "rb") as f:
                yield f

    def _new_buffer(self) -> _BatchBuffer:
        return _BatchBuffer(
            self._log_id,
            self._path,
            self._decoder_registry,
            self._builders,
            self._structural_matchers,
            self._typed_columns,
            self._blob_columns,
            self._custom_fallback,
        )

    def _batches(self, reader: Any) -> Iterator[pa.RecordBatch]:
        buf = self._new_buffer()
        iter_kwargs: dict[str, Any] = {}
        if self._topics is not None:
            iter_kwargs["topics"] = self._topics
        for schema, channel, message in reader.iter_messages(**iter_kwargs):
            buf.append(schema, channel, message)
            if buf.size >= self._batch_size:
                yield buf.build(self._schema)
                buf = self._new_buffer()
        if buf.size:
            yield buf.build(self._schema)


class _BatchBuffer:
    """Column-oriented accumulator that emits a RecordBatch on demand.

    Per-row decode dispatch:
    1. `DecoderRegistry.decoder_for(message_encoding, schema)` returns a
       `bytes -> obj` decoder, or None.
    2. If decoded successfully and `schema.name` has a registered sensor
       builder, the row's typed column gets the decoded message;
       raw_payload + raw_encoding are null. If the typed column has a
       parallel payload-blob column (image_data / compressed_image_data
       / pointcloud_data), the message's payload bytes are extracted
       at build() time and routed there.
    3. Otherwise raw_payload gets the bytes and raw_encoding records
       the encoding so the row stays queryable.
    """

    __slots__ = (
        "_log_id",
        "_source_uri",
        "_registry",
        "_builders",
        "_matchers",
        "_row_builder",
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
        "_typed_buffers",
        "_typed_columns",
        "_blob_columns",
        "_custom_fallback",
        "custom",
    )

    def __init__(
        self,
        log_id: str,
        source_uri: str,
        registry: DecoderRegistry,
        builders: dict[str, tuple[str, StructBuilder]],
        matchers: list[StructuralMatcher] | None = None,
        typed_columns: tuple[str, ...] = TYPED_STRUCT_COLUMNS,
        blob_columns: dict[str, str] | None = None,
        custom_fallback: bool = True,
    ) -> None:
        self._log_id = log_id
        self._source_uri = source_uri
        self._registry = registry
        self._builders = builders
        self._matchers = matchers or []
        # Effective typed columns + column->blob map. Default to the
        # built-ins; McapSource widens both with plugin columns.
        self._typed_columns = typed_columns
        self._blob_columns = (
            dict(blob_columns) if blob_columns is not None else dict(PAYLOAD_BLOB_COLUMNS)
        )
        self._custom_fallback = custom_fallback
        # Per-row resolved builder fn (exact-registry or structural). Lets
        # build() group rows by the builder actually chosen at append-time
        # instead of re-deriving from schema_name — required because a
        # structurally-matched row's schema_name is, by definition, NOT in
        # the registry.
        self._row_builder: list[StructBuilder | None] = []
        self.log_time_ns: list[int] = []
        self.publish_time_ns: list[int] = []
        self.sequence: list[int] = []
        self.channel_id: list[int] = []
        self.schema_id: list[int] = []
        self.topic: list[str] = []
        self.schema_name: list[str] = []
        self.schema_fingerprint: list[str] = []
        self.raw_payload: list[bytes | None] = []
        self.raw_encoding: list[str | None] = []
        self.decode_error: list[str | None] = []
        self._typed_buffers: dict[str, list[Any]] = {col: [] for col in self._typed_columns}
        # Per-row decoded-but-unrouted message for the generic `custom`
        # column (None for rows that landed in a typed column or raw_payload).
        self.custom: list[Any] = []

    @property
    def size(self) -> int:
        return len(self.log_time_ns)

    def append(self, schema: Any, channel: Any, message: Any) -> None:
        schema_data = bytes(schema.data) if schema is not None else b""
        self.schema_name.append(schema.name if schema is not None else "")
        self.schema_fingerprint.append(
            hashlib.sha256(schema_data).hexdigest() if schema_data else ""
        )
        self.schema_id.append(int(schema.id) if schema is not None else 0)
        self.log_time_ns.append(int(message.log_time))
        self.publish_time_ns.append(int(message.publish_time))
        self.sequence.append(int(message.sequence))
        self.channel_id.append(int(channel.id))
        self.topic.append(channel.topic)

        decoded_col, builder_fn, decoded_msg, error_msg = self._decode(
            schema, channel, message
        )
        self._row_builder.append(builder_fn)
        for col in self._typed_columns:
            self._typed_buffers[col].append(decoded_msg if col == decoded_col else None)

        # Routing tiers (Phase 3 adds the third):
        #   typed column   -> decoded_col set
        #   custom column  -> decoded but unrouted, and custom_fallback on
        #   raw_payload    -> no decoder / decode failed / custom disabled
        if decoded_col is not None:
            self.custom.append(None)
            self.raw_payload.append(None)
            self.raw_encoding.append(None)
        elif decoded_msg is not None and self._custom_fallback:
            self.custom.append(decoded_msg)
            self.raw_payload.append(None)
            self.raw_encoding.append(None)
        else:
            self.custom.append(None)
            self.raw_payload.append(bytes(message.data))
            self.raw_encoding.append(channel.message_encoding)
        self.decode_error.append(error_msg)

    def _decode(
        self, schema: Any, channel: Any, message: Any
    ) -> tuple[str | None, StructBuilder | None, Any, str | None]:
        """Return `(typed_column_name, builder_fn, decoded_msg, decode_error)`.

        Routing order:
        1. Exact `schema_name` registry hit -> that column's builder.
        2. Otherwise (unknown schema_name) decode and walk the structural
           matchers; the first predicate that fires routes the row into
           its typed column (backlog 0009, Phase 1).
        3. No decoder / no match -> `raw_payload` upstream.

        `decode_error` is non-None only when a decoder we *committed to*
        via an exact registry match raised — that row drops to raw_payload
        (so it stays queryable) AND the error is recorded so a downstream
        `WHERE decode_error IS NOT NULL` query surfaces silent regressions.
        A decode failure on the structural-probe path (an unknown schema we
        were merely sniffing) is swallowed: it just means "not a type we
        handle", same as today's fall-through.
        """
        if schema is None:
            return None, None, None, None
        decoder = self._registry.decoder_for(channel.message_encoding, schema)
        if decoder is None:
            return None, None, None, None

        exact_entry = self._builders.get(schema.name)
        try:
            decoded = decoder(message.data)
        except Exception as exc:
            if exact_entry is not None:
                return None, None, None, f"{type(exc).__name__}: {exc}"
            return None, None, None, None

        if exact_entry is not None:
            column_name, builder_fn = exact_entry
            return column_name, builder_fn, decoded, None

        for column_name, builder_fn, predicate in self._matchers:
            try:
                if predicate(decoded):
                    return column_name, builder_fn, decoded, None
            except Exception:
                # A matcher predicate must not abort ingest — treat a
                # misbehaving predicate as "no match" and keep probing.
                continue
        return None, None, decoded, None

    def build(self, schema: pa.Schema) -> pa.RecordBatch:
        n = self.size
        log_ids = [self._log_id] * n
        source_uris = [self._source_uri] * n
        columns: dict[str, pa.Array] = {
            "log_id": pa.array(log_ids, type=pa.string()),
            "source_uri": pa.array(source_uris, type=pa.string()),
            "log_time_ns": pa.array(self.log_time_ns, type=pa.int64()),
            "publish_time_ns": pa.array(self.publish_time_ns, type=pa.int64()),
            "sequence": pa.array(self.sequence, type=pa.uint32()),
            "channel_id": pa.array(self.channel_id, type=pa.uint16()),
            "schema_id": pa.array(self.schema_id, type=pa.uint16()),
            "topic": pa.array(self.topic, type=pa.string()),
            "schema_name": pa.array(self.schema_name, type=pa.string()),
            "schema_fingerprint": pa.array(self.schema_fingerprint, type=pa.string()),
            "raw_payload": pa.array(self.raw_payload, type=pa.large_binary()),
            "raw_encoding": pa.array(self.raw_encoding, type=pa.string()),
            "decode_error": pa.array(self.decode_error, type=pa.string()),
        }

        # Phase 3 generic catch-all: flatten each decoded-but-unrouted
        # message's top-level fields into the `custom` list<kv> column.
        custom_type = schema.field(CUSTOM_COLUMN).type
        custom_rows = [
            flatten_custom(m) if m is not None else None for m in self.custom
        ]
        columns[CUSTOM_COLUMN] = pa.array(custom_rows, type=custom_type)

        # `payload_bytes_by_column` collects each typed column's parallel
        # blob bytes (image_data / compressed_image_data / pointcloud_data)
        # while we build the metadata struct arrays. Sensors without a
        # blob (imu / navsat) leave these untouched -> their parallel
        # blob columns are full-null.
        payload_bytes_by_column: dict[str, list[bytes | None]] = {
            blob_col: [None] * n for blob_col in self._blob_columns.values()
        }

        # Group schemas-per-column-by-builder. Multiple schemas (e.g.
        # `sensor_msgs/CompressedImage` and `foxglove.CompressedImage`)
        # may target the same column with DIFFERENT builders — we call
        # each builder once over the rows it owns and coalesce.
        for col in self._typed_columns:
            field_type = schema.field(col).type
            messages = self._typed_buffers[col]
            if not any(m is not None for m in messages):
                columns[col] = pa.nulls(n, type=field_type)
                continue

            # Group this column's non-null rows by the builder fn resolved
            # at append-time (exact-registry or structural). A column may be
            # fed by several builders (e.g. the foxglove + sensor_msgs
            # CompressedImage variants both target `compressed_image`); call
            # each once over the rows it owns, in first-seen order, and
            # coalesce. Grouping on the per-row builder rather than on
            # schema_name is what lets structurally-matched rows — whose
            # schema_name is absent from the registry — reach a builder.
            builders_used: list[StructBuilder] = []
            for i in range(n):
                if messages[i] is not None:
                    fn = self._row_builder[i]
                    if fn is not None and fn not in builders_used:
                        builders_used.append(fn)

            sub_arrays: list[pa.StructArray] = []
            sub_blob_lists: list[list[bytes | None]] = []
            for fn in builders_used:
                sub_msgs = [
                    messages[i]
                    if (messages[i] is not None and self._row_builder[i] is fn)
                    else None
                    for i in range(n)
                ]
                sa, blob_bytes = fn(sub_msgs, field_type)
                sub_arrays.append(sa)
                if blob_bytes is not None:
                    sub_blob_lists.append(blob_bytes)

            if not sub_arrays:
                columns[col] = pa.nulls(n, type=field_type)
                continue

            combined = _coalesce_struct_arrays(sub_arrays)
            columns[col] = combined

            blob_col = self._blob_columns.get(col)
            if blob_col and sub_blob_lists:
                merged: list[bytes | None] = [None] * n
                for bl in sub_blob_lists:
                    for i, b in enumerate(bl):
                        if b is not None and merged[i] is None:
                            merged[i] = b
                payload_bytes_by_column[blob_col] = merged

        for blob_col in self._blob_columns.values():
            columns[blob_col] = pa.array(
                payload_bytes_by_column[blob_col], type=pa.large_binary()
            )

        ordered = [columns[name] for name in schema.names]
        return pa.RecordBatch.from_arrays(ordered, schema=schema)


def _coalesce_struct_arrays(arrays: list[pa.StructArray]) -> pa.StructArray:
    """Merge N StructArrays of the same type — row i takes the first
    non-null value across the inputs (first-builder-wins).

    Replaces `pc.coalesce(...)` for the multi-builder-per-column path
    (e.g. both `foxglove.PoseInFrame` and the jsonschema `Pose` route
    into the `pose` column). `pc.coalesce` does not have a kernel for
    `extension<fixed_shape_tensor>` nested inside a struct, so we
    walk each field, round-trip extension children through their
    storage type for the merge, and reassemble.
    """
    if len(arrays) == 1:
        return arrays[0]

    struct_type = arrays[0].type
    n_fields = struct_type.num_fields

    # Outer struct mask: row is null iff every sub-array's row is null.
    # We need the *result* mask in the standard "True == null" form
    # that `StructArray.from_arrays(..., mask=...)` expects.
    valid_any = arrays[0].is_valid()
    for sa in arrays[1:]:
        valid_any = pc.or_(valid_any, sa.is_valid())
    outer_null_mask = pc.invert(valid_any)

    out_children: list[pa.Array] = []
    out_fields: list[pa.Field] = []
    for fi in range(n_fields):
        field = struct_type.field(fi)
        children = [a.field(fi) for a in arrays]
        if isinstance(field.type, pa.BaseExtensionType):
            # Round-trip extension children through their storage type
            # for the coalesce — `pc.coalesce` has no kernel for the
            # extension type itself but works on the storage.
            storages = [
                c.storage if isinstance(c, pa.ExtensionArray) else c
                for c in children
            ]
            merged = storages[0]
            for s in storages[1:]:
                merged = pc.coalesce(merged, s)
            out_children.append(pa.ExtensionArray.from_storage(field.type, merged))
        else:
            merged = children[0]
            for c in children[1:]:
                merged = pc.coalesce(merged, c)
            out_children.append(merged)
        out_fields.append(field)

    return pa.StructArray.from_arrays(
        out_children, fields=out_fields, mask=outer_null_mask
    )


def _default_log_id(path: str) -> str:
    """Derive a stable log_id from the MCAP path basename."""
    stem = Path(path).name
    if stem.lower().endswith(".mcap"):
        stem = stem[:-5]
    return stem or "unknown"


@contextmanager
def _open_s3(uri: str, storage_options: dict[str, str]) -> Iterator[IO[bytes]]:
    """Open an s3:// URI as a binary stream via pyarrow.fs.

    Imported lazily so the module loads without S3 creds in unit tests.
    """
    from pyarrow.fs import S3FileSystem

    fs_kwargs: dict[str, Any] = {}
    if "region" in storage_options:
        fs_kwargs["region"] = storage_options["region"]
    fs = S3FileSystem(**fs_kwargs)
    bucket_key = uri[len("s3://") :]
    f = fs.open_input_file(bucket_key)
    try:
        yield f
    finally:
        f.close()


__all__ = [
    "McapSource",
    "TYPED_STRUCT_COLUMNS",
    "PAYLOAD_BLOB_COLUMNS",
    "DEFAULT_BATCH_SIZE",
    "default_builders",
]
