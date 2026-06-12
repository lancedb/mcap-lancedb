# Agent Instructions for mcap-lancedb

This repository is intended to be friendly to coding agents as well as humans.
When changing code here, preserve the public package boundary: `mcap_lancedb`
must remain standalone and must not import demo-only packages.

## Start Here

1. Read `README.md` for the public product contract.
2. Read `docs/agent-guide.md` for a task-oriented map.
3. Inspect `tests/test_package_smoke.py` before changing ingest, schema, CLI, or packaging.

## Common Commands

```bash
uv sync --extra dev --extra docs
uv run ruff check src tests
uv run pytest -q
uv run mkdocs build --strict
uv run scripts/release.sh --build-only
```

## Invariants

- Do not import `mcap_lancedb_demo`, `curate_lancedb`, Streamlit, or other demo
  packages from `src/mcap_lancedb`.
- Keep optional dependencies lazy:
  - ROS1 / ROS2 / protobuf imports belong inside decoder paths.
  - Typer / Rich imports belong in `_cli.py`.
  - Torch / torchvision imports belong in `mcap_lancedb.torch` paths.
- Preserve universal columns in every row.
- Preserve unknown or failed decodes in `raw_payload`, `raw_encoding`, and
  `decode_error`; do not silently drop messages.
- Update `README.md` and `docs/` whenever the public schema, CLI options,
  extras, training APIs, or plugin contract changes.

## File Map

- `src/mcap_lancedb/schema.py` — schema contract and public column constants.
- `src/mcap_lancedb/source.py` — `McapSource`, routing, batching, S3 stream open.
- `src/mcap_lancedb/ingest.py` — one-shot writer and append/replace guard.
- `src/mcap_lancedb/decoders.py` — lazy decoder registry.
- `src/mcap_lancedb/messages/` — built-in builders and structural matchers.
- `src/mcap_lancedb/plugins.py` — plugin API and entry-point discovery.
- `src/mcap_lancedb/torch/` — training data readers.
- `examples/acme_plugin/` — reference plugin package.
- `docs/` — documentation for humans and agents.

## Review Checklist

- Does package import still work after installing only base dependencies?
- Are new dependencies declared in the narrowest optional extra?
- Did schema count or column names change? Update docs and tests.
- Did a new message type get routed? Add or update tests.
- Did CLI behavior change? Update README examples.
- Did release or CI behavior change? Update `CONTRIBUTING.md`.
