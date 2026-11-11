from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from sunstone.config import REPO_ROOT, Settings
from sunstone.db import connection, initialize_database
from sunstone.focus import convert_to_focus, focus_converter_path
from sunstone.ingestion import ingest_cost, ingest_labor, ingest_usage
from sunstone.validation import infer_domain, validate_csv, validate_database


app = typer.Typer(no_args_is_help=True, help="Sunstone AI value-realization toolkit.")
db_app = typer.Typer(no_args_is_help=True, help="Database commands.")
ingest_app = typer.Typer(no_args_is_help=True, help="Ingest starter data domains.")
metrics_app = typer.Typer(no_args_is_help=True, help="Compute/report starter metrics.")
focus_app = typer.Typer(no_args_is_help=True, help="Orchestrate external FOCUS tooling.")
sample_app = typer.Typer(no_args_is_help=True, help="Load Sunstone sample data.")

app.add_typer(db_app, name="db")
app.add_typer(ingest_app, name="ingest")
app.add_typer(metrics_app, name="metrics")
app.add_typer(focus_app, name="focus")
app.add_typer(sample_app, name="sample")


def _fail(exc: Exception) -> None:
    typer.secho(f"ERROR: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


@db_app.command("init")
def db_init() -> None:
    """Create the Sunstone schema and apply SQL files."""
    try:
        applied = initialize_database()
        if applied:
            typer.echo("Applied: " + ", ".join(applied))
        else:
            typer.echo("Database is already initialized; no migrations applied.")
    except Exception as exc:  # pragma: no cover - requires external DB
        _fail(exc)


def _ingest(path: Path, domain: str) -> None:
    try:
        with connection() as conn:
            count = {"usage": ingest_usage, "cost": ingest_cost, "labor": ingest_labor}[domain](conn, path)
        typer.echo(f"Ingested {count} {domain} row(s) from {path}")
    except Exception as exc:  # pragma: no cover - requires external DB
        _fail(exc)


@ingest_app.command("usage")
def ingest_usage_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    _ingest(path, "usage")


@ingest_app.command("cost")
def ingest_cost_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    _ingest(path, "cost")


@ingest_app.command("labor")
def ingest_labor_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    _ingest(path, "labor")


@app.command("validate")
def validate_command(
    target: str = typer.Argument(..., help="CSV file path or one of: usage, cost, labor."),
    domain: Optional[str] = typer.Option(None, "--domain", "-d", help="Required when filename does not identify the domain."),
) -> None:
    path = Path(target)
    try:
        if path.exists():
            selected = (domain or infer_domain(path))
            if not selected:
                raise ValueError("Could not infer domain; pass --domain usage|cost|labor")
            report = validate_csv(path, selected)
        else:
            selected = (domain or target).lower()
            with connection() as conn:
                report = validate_database(conn, selected)
        for warning in report.warnings:
            typer.secho(f"WARNING: {warning}", fg=typer.colors.YELLOW)
        for error in report.errors:
            typer.secho(f"ERROR: {error}", fg=typer.colors.RED)
        typer.echo(f"Checked {report.rows_checked} item(s); status={'OK' if report.ok else 'FAILED'}")
        if not report.ok:
            raise typer.Exit(code=2)
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


@metrics_app.command("summarize")
def metrics_summarize(use_case: Optional[str] = typer.Option(None, "--use-case")) -> None:
    """Show a thin-slice operational and financial summary from PostgreSQL."""
    try:
        with connection() as conn:
            op_query = "SELECT * FROM sunstone.v_use_case_operational_summary"
            fin_query = "SELECT * FROM sunstone.v_use_case_financial_summary"
            params: tuple[str, ...] = ()
            if use_case:
                op_query += " WHERE use_case_id = %s"
                fin_query += " WHERE use_case_id = %s"
                params = (use_case,)
            operational = conn.execute(op_query, params).fetchall()
            financial = conn.execute(fin_query, params).fetchall()

        typer.echo("OPERATIONAL")
        if not operational:
            typer.echo("  No rows")
        for row in operational:
            typer.echo(
                f"  {row[0]} | invocations={row[2]} successful={row[3]} "
                f"tokens={row[4] + row[5]} capacity_hours={row[9] or 0}"
            )
        typer.echo("FINANCIAL (realized only; modeled claims excluded)")
        if not financial:
            typer.echo("  No rows")
        for row in financial:
            typer.echo(
                f"  {row[0]} {row[2]} | cost={row[3]} realized={row[4]} "
                f"residual_expected_loss={row[5]} risk_adjusted_net={row[6]}"
            )
    except Exception as exc:  # pragma: no cover - requires external DB
        _fail(exc)


@focus_app.command("tools")
def focus_tools() -> None:
    path = focus_converter_path()
    if path:
        typer.echo(f"focus-converter: {path}")
    else:
        typer.echo("focus-converter: not installed (install with `pip install -e '.[focus]'`)")
    typer.echo("FOCUS Validator: kept as an external CI/data-quality integration point; see README.")


@focus_app.command("convert")
def focus_convert(
    provider: str = typer.Argument(..., help="Provider understood by the official converter, e.g. aws, azure, gcp, oci."),
    data_path: Path = typer.Argument(..., exists=True),
    export_path: Path = typer.Argument(...),
    data_format: str = typer.Option("csv", "--data-format"),
    parquet_data_format: Optional[str] = typer.Option(None, "--parquet-data-format"),
) -> None:
    try:
        convert_to_focus(provider, data_path, export_path, data_format, parquet_data_format)
    except Exception as exc:  # pragma: no cover - external tool
        _fail(exc)


@sample_app.command("load")
def sample_load() -> None:
    """Load all three sample files after the database has been initialized."""
    try:
        sample_dir = REPO_ROOT / "data" / "sample"
        with connection() as conn:
            u = ingest_usage(conn, sample_dir / "ai_usage.csv")
            c = ingest_cost(conn, sample_dir / "focus_cost.csv")
            l = ingest_labor(conn, sample_dir / "labor.csv")
        typer.echo(f"Loaded sample data: usage={u}, cost={c}, labor={l}")
    except Exception as exc:  # pragma: no cover - requires external DB
        _fail(exc)


if __name__ == "__main__":
    app()
