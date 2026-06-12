# mcap-lancedb

`mcap-lancedb` converts MCAP / ROS bag files into Lance datasets. The package is
small on purpose: it gives robotics data teams a predictable bridge from log
files to queryable, versionable, training-friendly tables.

## Why This Exists

Robotics and AV teams often keep raw drive logs as MCAP or rosbag files while
maintaining separate systems for:

- metadata extraction,
- frame and point-cloud payload storage,
- curation filters,
- embedding search,
- training shards.

That split makes simple questions expensive: "find every camera frame from this
scene family," "rebuild the exact training slice," or "compare train-reader
throughput for this storage layout."

`mcap-lancedb` writes one Lance dataset with:

- universal row metadata,
- typed decoded sensor structs,
- payload blob columns,
- raw fallback bytes,
- extension hooks for proprietary message types.

## Core Workflow

```mermaid
flowchart LR
  A[MCAP / ROS bag] --> B[McapSource]
  B --> C[Arrow RecordBatches]
  C --> D[Lance dataset]
  D --> E[LanceDB queries]
  D --> F[PyTorch readers]
```

If your Markdown renderer does not support Mermaid, read the flow as:

1. MCAP files are scanned by `McapSource`.
2. Decoders and builders route messages into the wide schema.
3. `ingest()` writes Arrow batches to a Lance dataset.
4. Downstream tools query metadata and fetch payload bytes only when needed.

## Documentation Map

- [Quickstart](quickstart.md): install, ingest, inspect, and query in minutes.
- [Ingest](ingest.md): CLI and Python ingest semantics.
- [Schema](schema.md): the 35-column public contract.
- [Training](training.md): blob and inline-frame read paths.
- [Plugins](plugins.md): add proprietary message types.
- [Agent Guide](agent-guide.md): instructions for coding agents and automation.
- [Release](release.md): publish and repo-maintenance checklist.

## Stability Promise

The package preserves data first. If a message is unknown or a decoder fails,
the row is still written with raw bytes and diagnostic context. Typed coverage
will grow over time, but data loss should not be the default behavior.
