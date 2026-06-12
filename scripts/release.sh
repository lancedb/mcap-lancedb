#!/usr/bin/env bash
# Build and publish mcap-lancedb to PyPI, or TestPyPI with --test.
#
# Usage:
#   PYPI_TOKEN=pypi-... scripts/release.sh
#   TEST_PYPI_TOKEN=pypi-... scripts/release.sh --test
#   scripts/release.sh --build-only

set -euo pipefail

cd "$(dirname "$0")/.."

mode="publish"
repo_url=""
token_var="PYPI_TOKEN"

for arg in "$@"; do
    case "$arg" in
        --test)
            mode="test"
            repo_url="https://test.pypi.org/legacy/"
            token_var="TEST_PYPI_TOKEN"
            ;;
        --build-only)
            mode="build-only"
            ;;
        -h|--help)
            sed -n '2,11p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

name=$(python -c "import pathlib,tomllib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['name'])")
version=$(python -c "import pathlib,tomllib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['version'])")
echo "==> Releasing ${name} ${version} (mode=${mode})"

if [[ "$mode" != "build-only" ]] && [[ -n "$(git status --porcelain)" ]]; then
    echo "ERROR: working tree is dirty. Commit or stash before publishing." >&2
    git status --short >&2
    exit 1
fi

echo "==> Running lint"
python -m ruff check src tests

echo "==> Running tests"
python -m pytest -q

echo "==> Building docs"
python -m mkdocs build --strict

echo "==> Cleaning build artifacts"
rm -rf dist/ build/ *.egg-info src/*.egg-info

echo "==> Building sdist + wheel"
python -m build

echo "==> Checking package metadata"
python -m twine check dist/*

if [[ "$mode" == "build-only" ]]; then
    echo "==> build-only mode; skipping upload"
    ls -lh dist/
    exit 0
fi

if [[ -z "${!token_var:-}" ]]; then
    echo "ERROR: \$${token_var} is not set. Export it before publishing." >&2
    exit 1
fi

twine_args=(--non-interactive --username __token__)
if [[ -n "$repo_url" ]]; then
    twine_args+=(--repository-url "$repo_url")
fi

echo "==> Uploading to ${mode}"
TWINE_PASSWORD="${!token_var}" python -m twine upload "${twine_args[@]}" dist/*

echo "==> Upload complete"
if [[ "$mode" == "test" ]]; then
    echo "Verify: pip install --index-url https://test.pypi.org/simple/ ${name}==${version}"
else
    echo "Verify: pip install ${name}==${version}"
fi
echo "Tag: git tag v${version} && git push origin v${version}"
