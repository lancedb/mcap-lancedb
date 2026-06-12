# Release

This package ships from the standalone `lancedb/mcap-lancedb` repository after
the monorepo subtree split.

## Local Checks

```bash
uv sync --extra dev --extra docs
uv run ruff check src tests
uv run pytest -q
uv run mkdocs build --strict
uv run scripts/release.sh --build-only
```

## Publish to TestPyPI

```bash
export TEST_PYPI_TOKEN=pypi-...
uv run scripts/release.sh --test
```

Verify:

```bash
pip install --index-url https://test.pypi.org/simple/ mcap-lancedb==0.1.0
python -c "import mcap_lancedb; print(len(mcap_lancedb.build_schema()))"
```

## Publish to PyPI

```bash
export PYPI_TOKEN=pypi-...
uv run scripts/release.sh
```

Tag after publish:

```bash
git tag v0.1.0
git push origin v0.1.0
```

## Split from the Monorepo

From the monorepo:

```bash
scripts/split_mcap_lancedb_repo.sh --force
git push git@github.com:lancedb/mcap-lancedb.git mcap-lancedb-split:main
```

The package-local `.github/`, docs, tests, and scripts become root-level files
in the split repository.
