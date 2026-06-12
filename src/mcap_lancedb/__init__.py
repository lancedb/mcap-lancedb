"""mcap-lancedb: ingest MCAP/ROS bag files into a LanceDB wide-table dataset.

Quick start::

    from mcap_lancedb import ingest, McapSource, build_schema

    # One-liner ingest
    n = ingest("scene-0061.mcap", "s3://my-bucket/drives.lance", mode="append")

    # Or stream batches yourself
    src = McapSource("scene-0061.mcap")
    for batch in src:
        process(batch)

    # Schema
    schema = build_schema()   # pa.Schema — 35 columns wide
"""

from mcap_lancedb.benchmark import (
    BenchmarkReport,
    build_synthetic_lake,
    format_report,
    run_benchmark,
)
from mcap_lancedb.blob import fetch_blobs
from mcap_lancedb.custom import flatten_custom
from mcap_lancedb.decoders import DecoderRegistry
from mcap_lancedb.ingest import ingest
from mcap_lancedb.messages.matchers import (
    DEFAULT_STRUCTURAL_MATCHERS,
    default_structural_matchers,
)
from mcap_lancedb.plugins import (
    ENTRY_POINT_GROUP,
    BuilderPlugin,
    discover_plugins,
)
from mcap_lancedb.schema import (
    CUSTOM_COLUMN,
    PAYLOAD_BLOB_COLUMNS,
    TYPED_STRUCT_COLUMNS,
    UNIVERSAL_COLUMNS,
    build_schema,
)
from mcap_lancedb.source import McapSource, default_builders

__all__ = [
    "ingest",
    "McapSource",
    "build_schema",
    "DecoderRegistry",
    "fetch_blobs",
    "default_builders",
    "DEFAULT_STRUCTURAL_MATCHERS",
    "default_structural_matchers",
    "BuilderPlugin",
    "discover_plugins",
    "ENTRY_POINT_GROUP",
    "CUSTOM_COLUMN",
    "flatten_custom",
    "PAYLOAD_BLOB_COLUMNS",
    "TYPED_STRUCT_COLUMNS",
    "UNIVERSAL_COLUMNS",
    "run_benchmark",
    "build_synthetic_lake",
    "format_report",
    "BenchmarkReport",
]
