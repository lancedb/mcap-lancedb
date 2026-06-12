# Contributing

Issues and PRs are welcome. `mcap-lancedb` stays focused on one job: turn MCAP / ROS bag files into Lance datasets that are easy to inspect, curate, and feed to training code.

## Dev setup

```bash
git clone https://github.com/lancedb/mcap-lancedb.git
cd mcap-lancedb
uv sync --extra dev
```

If you are working from the demo monorepo instead of the split repository:

```bash
cd packages/mcap-lancedb
uv sync --extra dev
```

## Run checks

```bash
uv run ruff check src tests
uv run pytest -q
uv run mkdocs build --strict
uv build
uv run twine check dist/*
```

For torch DataLoader changes, also install the torch extra and run the relevant benchmark locally:

```bash
uv sync --extra dev --extra torch
uv run mcap-lancedb benchmark --rows 600 --batch 16
```

## Repo layout

```text
src/mcap_lancedb/
  source.py              # rescannable MCAP -> Arrow RecordBatch stream
  ingest.py              # MCAP -> Lance dataset writer
  schema.py              # public wide-table schema
  decoders.py            # ROS1 / ROS2 / protobuf / JSON decoder dispatch
  messages/              # built-in sensor + Foxglove schema builders
  torch/                 # blob and inline-frame PyTorch readers
  benchmark.py           # train-loader throughput benchmark
  _cli.py                # mcap-lancedb CLI

examples/acme_plugin/    # entry-point builder plugin example
tests/                   # standalone package smoke tests
```

## Code style

- Keep public APIs documented with a short summary and the reason the API exists.
- Prefer narrow, typed helpers over broad framework abstractions.
- Keep optional dependencies lazy. Import ROS, protobuf, CLI, and torch-only modules only on the paths that need them.
- Add tests for new message builders, schema changes, and packaging assumptions.

## Release checklist

1. Update `version` in `pyproject.toml`.
2. Run `uv run ruff check src tests`.
3. Run `uv run pytest -q`.
4. Run `uv run mkdocs build --strict`.
5. Run `uv run scripts/release.sh --build-only`.
6. Tag after publish: `git tag vX.Y.Z && git push origin vX.Y.Z`.
