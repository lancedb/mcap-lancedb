from __future__ import annotations

import ast
import io
from pathlib import Path

import lance
from mcap.reader import make_reader
from mcap_ros2.writer import Writer
from PIL import Image
from typer.testing import CliRunner

from mcap_lancedb import McapSource, build_schema, ingest
from mcap_lancedb._cli import app

COMPRESSED_IMAGE_DEF = """\
# CompressedImage
std_msgs/Header header
string format
uint8[] data

================================================================================
MSG: std_msgs/Header
builtin_interfaces/Time stamp
string frame_id

================================================================================
MSG: builtin_interfaces/Time
int32 sec
uint32 nanosec
"""


def _tiny_jpeg() -> bytes:
    img = Image.new("RGB", (8, 6), color=(40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def _write_tiny_mcap(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        writer = Writer(stream)
        image_schema = writer.register_msgdef(
            "sensor_msgs/CompressedImage",
            COMPRESSED_IMAGE_DEF,
        )
        writer.write_message(
            topic="/cam_front/compressed",
            schema=image_schema,
            message={
                "header": {
                    "stamp": {"sec": 1_700_000_000, "nanosec": 123},
                    "frame_id": "cam_front",
                },
                "format": "jpeg",
                "data": list(_tiny_jpeg()),
            },
            log_time=1_700_000_000_000_000_123,
            publish_time=1_700_000_000_000_000_123,
        )
        writer.finish()
    return path


def test_schema_public_contract() -> None:
    schema = build_schema()

    assert len(schema) == 35
    assert "compressed_image" in schema.names
    assert "compressed_image_data" in schema.names
    assert "custom" in schema.names


def test_source_reads_generated_ros2_mcap(tmp_path: Path) -> None:
    mcap_path = _write_tiny_mcap(tmp_path / "tiny.mcap")
    src = McapSource(mcap_path)
    batches = list(src.scan_as_stream())

    assert src.schema.equals(build_schema(), check_metadata=True)
    assert src.row_count() == _summary_message_count(mcap_path) == 1
    assert len(batches) == 1
    batch = batches[0]
    assert batch.num_rows == 1
    assert batch.column("topic").to_pylist() == ["/cam_front/compressed"]
    assert batch.column("compressed_image").null_count == 0
    assert batch.column("compressed_image_data").null_count == 0
    assert batch.column("raw_payload").null_count == 1
    assert batch.column("decode_error").null_count == 1


def test_ingest_writes_lance_dataset(tmp_path: Path) -> None:
    mcap_path = _write_tiny_mcap(tmp_path / "tiny.mcap")
    dest = tmp_path / "drives.lance"

    rows = ingest(mcap_path, str(dest), mode="overwrite", plugins=[])

    assert rows == 1
    ds = lance.dataset(str(dest))
    assert ds.count_rows() == 1
    table = ds.to_table(columns=["topic", "schema_name"])
    assert table.column("topic").to_pylist() == ["/cam_front/compressed"]
    assert table.column("schema_name").to_pylist() == ["sensor_msgs/CompressedImage"]


def test_cli_help_loads() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "mcap-lancedb" in result.stdout
    assert "ingest" in result.stdout


def test_package_has_no_demo_or_curate_imports() -> None:
    package_root = Path(__file__).resolve().parents[1] / "src" / "mcap_lancedb"
    offenders: list[str] = []

    for path in package_root.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(
                name == "mcap_lancedb_demo"
                or name.startswith("mcap_lancedb_demo.")
                or name == "curate_lancedb"
                or name.startswith("curate_lancedb.")
                for name in names
            ):
                offenders.append(f"{path.relative_to(package_root)} imports {names}")

    assert offenders == []


def _summary_message_count(path: Path) -> int:
    with path.open("rb") as stream:
        summary = make_reader(stream).get_summary()
    assert summary is not None and summary.statistics is not None
    return int(summary.statistics.message_count)
