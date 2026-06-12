"""CLI entry point for mcap-lancedb (requires [cli] extra)."""

from __future__ import annotations

try:
    import typer
    from rich.console import Console
except ImportError as e:
    raise ImportError(
        "mcap-lancedb CLI requires the [cli] extra: pip install 'mcap-lancedb[cli]'"
    ) from e

from mcap_lancedb.ingest import ingest as _ingest

app = typer.Typer(add_completion=False, help="mcap-lancedb: ingest MCAP files into LanceDB.")
console = Console()


@app.command("ingest")
def ingest_cmd(
    mcap_path: str = typer.Argument(..., help="Local path or s3:// URI of the source MCAP."),
    dest: str = typer.Argument(..., help="Destination Lance dataset URI (local or s3://)."),
    mode: str = typer.Option("create", "--mode", help="create | overwrite | append"),
    batch_size: int = typer.Option(1024, "--batch-size"),
    topics: str | None = typer.Option(None, "--topics", help="Comma-separated topic allowlist."),
    log_id: str | None = typer.Option(None, "--log-id"),
    replace: bool = typer.Option(False, "--replace"),
    no_plugins: bool = typer.Option(
        False,
        "--no-plugins",
        help="Skip discovery of customer builder plug-ins (mcap_lancedb.builders).",
    ),
) -> None:
    """Ingest an MCAP file into a LanceDB wide-table dataset."""
    topic_list = [t.strip() for t in topics.split(",") if t.strip()] if topics else None
    console.print(f"[bold]mcap-lancedb ingest[/bold] {mcap_path} -> {dest}")
    n = _ingest(
        mcap_path,
        dest,
        mode=mode,
        batch_size=batch_size,
        topics=topic_list,
        log_id=log_id,
        replace=replace,
        progress=True,
        plugins=[] if no_plugins else None,
    )
    console.print(f"[green]ok[/green] — {n:,} rows")


@app.command("benchmark")
def benchmark_cmd(
    rows: int = typer.Option(600, "--rows", help="Synthetic row count (ignored with --lake)."),
    img_w: int = typer.Option(320, "--img-w"),
    img_h: int = typer.Option(240, "--img-h"),
    batch: int = typer.Option(16, "--batch"),
    device: str = typer.Option("auto", "--device", help="auto | cpu | cuda"),
    decode_size: int = typer.Option(224, "--decode-size"),
    trials: int = typer.Option(3, "--trials"),
    lake: str | None = typer.Option(None, "--lake", help="Connect URI of a real lake (optional)."),
    table: str = typer.Option("drives", "--table"),
    json_out: str | None = typer.Option(None, "--json", help="Write the structured report here."),
) -> None:
    """Benchmark train-loader fetch paths (blob-v2 per-row / batched / inline+Permutation)."""
    import json as _json

    from mcap_lancedb.benchmark import format_report, run_benchmark

    report = run_benchmark(
        n_rows=rows, img_w=img_w, img_h=img_h, batch_size=batch, device=device,
        decode_size=decode_size, trials=trials, lake=lake, table=table,
    )
    console.print(format_report(report))
    if json_out:
        from pathlib import Path

        Path(json_out).write_text(_json.dumps(report.to_dict(), indent=2))
        console.print(f"[green]wrote[/green] {json_out}")
