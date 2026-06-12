# Agent Guide

This page is written for coding agents and automation that need to modify or use
`mcap-lancedb` safely.

## First Read

1. `AGENTS.md` — operating rules and invariants.
2. `README.md` — public user contract.
3. `tests/test_package_smoke.py` — smallest end-to-end test.
4. The relevant source file from the map below.

## Source Map

| Task | Start Here |
|---|---|
| Change output columns | `src/mcap_lancedb/schema.py` |
| Change MCAP streaming or routing | `src/mcap_lancedb/source.py` |
| Change one-shot writes | `src/mcap_lancedb/ingest.py` |
| Add decoder support | `src/mcap_lancedb/decoders.py` |
| Add built-in message coverage | `src/mcap_lancedb/messages/` |
| Add proprietary extension support | `src/mcap_lancedb/plugins.py` and `examples/acme_plugin/` |
| Change CLI behavior | `src/mcap_lancedb/_cli.py` |
| Change training reads | `src/mcap_lancedb/torch/` |
| Change packaging | `pyproject.toml`, `.github/workflows/`, `scripts/release.sh` |

## Non-Negotiable Invariants

- `import mcap_lancedb` must work with base dependencies only.
- No imports from `mcap_lancedb_demo`, `curate_lancedb`, Streamlit, or monorepo
  packages from `src/mcap_lancedb`.
- Unknown messages must be preserved.
- Decoder failures must produce diagnostic rows rather than disappearing.
- Optional dependencies must remain optional and lazily imported.
- Schema docs must match `len(build_schema())` and public column names.

## Common Agent Workflows

### Add a Built-In Message Type

1. Add or update a struct type in `schema.py`.
2. Add a builder in `messages/`.
3. Add exact schema routing and, if useful, structural matching.
4. Add tests with a synthetic message or fixture.
5. Update `README.md` and `docs/schema.md`.
6. Run:

```bash
uv run ruff check src tests
uv run pytest -q
```

### Add a CLI Option

1. Add the Typer option in `_cli.py`.
2. Thread it to `ingest()` or benchmark code.
3. Add/update a smoke test if it changes behavior.
4. Update `README.md` and `docs/ingest.md`.

### Add a Dependency

1. Prefer an optional extra unless the base import path needs it.
2. Ensure base wheel import still passes:

```bash
uv build
uv venv /tmp/mcap-lancedb-import
uv pip install --python /tmp/mcap-lancedb-import/bin/python dist/*.whl
/tmp/mcap-lancedb-import/bin/python -c "import mcap_lancedb; print(len(mcap_lancedb.build_schema()))"
```

### Update Docs

Run:

```bash
uv sync --extra docs
uv run mkdocs build --strict
```

If docs mention code behavior, check the source and tests before editing.

## Good Handoff Summary

When handing off, include:

- files changed,
- commands run,
- test/build outcomes,
- any known skipped tests or missing external data,
- whether the package was split or pushed.
