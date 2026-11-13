from __future__ import annotations

import traceback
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
    traceback.print_exc()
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



@metrics_app.command("explain")
def metrics_explain(
    use_case_id: str = typer.Argument(
        ...,
        help="Use-case identifier, e.g. UC-COMPLAINT-TRIAGE",
    ),
) -> None:
    """Explain metric calculations and record-level provenance."""

    from decimal import Decimal

    def dec(value: object) -> Decimal:
        return Decimal(str(value)) if value is not None else Decimal("0")

    def records(conn, sql: str, params: tuple) -> list[dict]:
        cursor = conn.execute(sql, params)
        columns = [column.name for column in cursor.description]
        return [
            dict(zip(columns, row))
            for row in cursor.fetchall()
        ]

    def provenance(rows: list[dict], id_field: str) -> None:
        if not rows:
            typer.echo("  No contributing records.")
            return

        for row in rows:
            typer.echo(
                f"  {row[id_field]} | "
                f"source={row['source_system']}/"
                f"{row['source_record_id']} | "
                f"evidence={row['evidence_class']} | "
                f"ingested={row['ingested_at']}"
            )
            if "ingestion_batch_id" in row:
                if row["ingestion_batch_id"] is None:
                    typer.echo("    Batch provenance unavailable for this record.")
                else:
                    typer.echo(
                        f"    batch={row['ingestion_batch_id']} | "
                        f"filename={row['source_filename']} | "
                        f"sha256={row['source_sha256']} | "
                        f"batch_ingested={row['batch_ingested_at']} | "
                        f"batch_record_count={row['record_count']} | "
                        f"transformation_version={row['transformation_version']}"
                    )

        if any(
            str(row["source_system"]).startswith("sample-")
            for row in rows
        ):
            typer.secho(
                "  WARNING: Synthetic sample records; "
                "not independently verified observations.",
                fg=typer.colors.YELLOW,
            )

    try:
        with connection() as conn:
            use_cases = records(
                conn,
                """
                SELECT use_case_id, name
                FROM sunstone.dim_use_case
                WHERE use_case_id = %s
                """,
                (use_case_id,),
            )

            if not use_cases:
                typer.secho(
                    f"Unknown use case: {use_case_id}",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=2)

            usage = records(
                conn,
                """
                SELECT f.usage_id, f.successful,
                       f.input_tokens, f.output_tokens,
                       f.source_system, f.source_record_id,
                       f.evidence_class, f.ingested_at,
                       f.ingestion_batch_id, b.source_filename, b.source_sha256,
                       b.ingested_at AS batch_ingested_at,
                       b.record_count, b.transformation_version
                FROM sunstone.fact_ai_usage f
                LEFT JOIN sunstone.ingestion_batch b
                    ON b.ingestion_batch_id = f.ingestion_batch_id
                WHERE f.use_case_id = %s
                ORDER BY f.occurred_at, f.usage_id
                """,
                (use_case_id,),
            )

            labor = records(
                conn,
                """
                SELECT f.labor_id, f.measurement_context,
                       f.minutes_spent, f.loaded_hourly_rate,
                       f.source_system, f.source_record_id,
                       f.evidence_class, f.ingested_at,
                       f.ingestion_batch_id, b.source_filename, b.source_sha256,
                       b.ingested_at AS batch_ingested_at,
                       b.record_count, b.transformation_version
                FROM sunstone.fact_labor f
                LEFT JOIN sunstone.ingestion_batch b
                    ON b.ingestion_batch_id = f.ingestion_batch_id
                WHERE f.use_case_id = %s
                ORDER BY f.occurred_at, f.labor_id
                """,
                (use_case_id,),
            )

            costs = records(
                conn,
                """
                SELECT f.cost_id, f.billing_currency,
                       f.effective_cost,
                       f.source_system, f.source_record_id,
                       f.evidence_class, f.ingested_at,
                       f.ingestion_batch_id, b.source_filename, b.source_sha256,
                       b.ingested_at AS batch_ingested_at,
                       b.record_count, b.transformation_version
                FROM sunstone.fact_cost f
                LEFT JOIN sunstone.ingestion_batch b
                    ON b.ingestion_batch_id = f.ingestion_batch_id
                WHERE f.use_case_id = %s
                ORDER BY f.charge_period_start, f.cost_id
                """,
                (use_case_id,),
            )

            realized = records(
                conn,
                """
                SELECT realization_id, currency, amount,
                       evidence_class, source_system,
                       source_record_id, ingested_at
                FROM sunstone.fact_financial_realization
                WHERE use_case_id = %s
                ORDER BY realization_id
                """,
                (use_case_id,),
            )

            risks = records(
                conn,
                """
                SELECT risk_id, currency,
                       residual_likelihood,
                       residual_impact_amount,
                       source_system, source_record_id,
                       evidence_class, ingested_at
                FROM sunstone.fact_risk
                WHERE use_case_id = %s
                ORDER BY risk_id
                """,
                (use_case_id,),
            )

            operational_summary = records(
                conn,
                """
                SELECT *
                FROM sunstone.v_use_case_operational_summary
                WHERE use_case_id = %s
                """,
                (use_case_id,),
            )

            financial_summary = records(
                conn,
                """
                SELECT *
                FROM sunstone.v_use_case_financial_summary
                WHERE use_case_id = %s
                ORDER BY currency
                """,
                (use_case_id,),
            )

        typer.echo(
            f"\nSUNSTONE METRIC PROVENANCE\n"
            f"Use case: {use_case_id} — {use_cases[0]['name']}"
        )

        # 1. Usage
        typer.echo("\n=== AI USAGE ===")
        typer.echo("Source: sunstone.fact_ai_usage")
        typer.echo("Formula: COUNT(*), COUNT(successful), SUM(tokens)")

        invocations = len(usage)
        successful = sum(1 for r in usage if r["successful"])
        tokens = sum(
            (r["input_tokens"] or 0)
            + (r["output_tokens"] or 0)
            for r in usage
        )

        typer.echo(
            f"Invocations={invocations}, "
            f"successful={successful}, tokens={tokens}"
        )
        provenance(usage, "usage_id")

        # 2. Labor capacity
        typer.echo("\n=== LABOR CAPACITY ===")
        typer.echo("Source: sunstone.fact_labor")
        typer.echo(
            "Formula: (SUM(BASELINE minutes) - "
            "SUM(AI_ASSISTED minutes)) / 60"
        )

        baseline = sum(
            (dec(r["minutes_spent"]) for r in labor
             if r["measurement_context"] == "BASELINE"),
            Decimal("0"),
        )
        assisted = sum(
            (dec(r["minutes_spent"]) for r in labor
             if r["measurement_context"] == "AI_ASSISTED"),
            Decimal("0"),
        )

        has_baseline = any(
            r["measurement_context"] == "BASELINE"
            for r in labor
        )
        has_assisted = any(
            r["measurement_context"] == "AI_ASSISTED"
            for r in labor
        )

        capacity = (
            (baseline - assisted) / Decimal("60")
            if has_baseline and has_assisted
            else None
        )

        typer.echo(
            f"Baseline={baseline} min, "
            f"AI-assisted={assisted} min, "
            f"capacity_hours={capacity if capacity is not None else 'N/A'}"
        )
        provenance(labor, "labor_id")

        if capacity is not None:
            typer.echo(
                "  Interpretation: capacity released, "
                "NOT financially realized savings."
            )

        # 3. Costs
        typer.echo("\n=== AI COST ===")
        typer.echo("Source: sunstone.fact_cost")
        typer.echo("Formula: SUM(effective_cost), grouped by currency")

        currencies = sorted({
            r["billing_currency"] for r in costs
        })

        for currency in currencies:
            currency_rows = [
                r for r in costs
                if r["billing_currency"] == currency
            ]
            total = sum(
                (dec(r["effective_cost"]) for r in currency_rows),
                Decimal("0"),
            )

            typer.echo(f"\n{currency} total={total}")

            for row in currency_rows:
                typer.echo(
                    f"  {row['cost_id']}: "
                    f"{row['effective_cost']} {currency}"
                )

            provenance(currency_rows, "cost_id")

        if not costs:
            typer.echo("No cost records; cost is unknown.")

        # 4. Financial realization
        typer.echo("\n=== FINANCIAL REALIZATION ===")
        typer.echo("Source: sunstone.fact_financial_realization")
        typer.echo(
            "Formula: SUM(amount) WHERE evidence_class='FINANCIAL'"
        )

        verified = [
            r for r in realized
            if r["evidence_class"] == "FINANCIAL"
        ]

        for currency in sorted({r["currency"] for r in verified}):
            amount = sum(
                (dec(r["amount"]) for r in verified
                 if r["currency"] == currency),
                Decimal("0"),
            )
            typer.echo(f"{currency} financially classified={amount}")

        provenance(verified, "realization_id")

        if not verified:
            typer.secho(
                "No FINANCIAL realization records. "
                "The summary reports 0, but this does not "
                "establish that actual realized value is zero.",
                fg=typer.colors.YELLOW,
            )

        # 5. Risk
        typer.echo("\n=== RESIDUAL EXPECTED LOSS ===")
        typer.echo("Source: sunstone.fact_risk")
        typer.echo(
            "Formula: SUM(residual_likelihood * "
            "residual_impact_amount), grouped by currency"
        )

        for currency in sorted({
            r["currency"] for r in risks
            if r["currency"] is not None
        }):
            currency_rows = [
                r for r in risks if r["currency"] == currency
            ]
            expected_loss = sum(
                (
                    dec(r["residual_likelihood"])
                    * dec(r["residual_impact_amount"])
                    for r in currency_rows
                ),
                Decimal("0"),
            )
            typer.echo(f"{currency} expected_loss={expected_loss}")
            provenance(currency_rows, "risk_id")

        if not risks:
            typer.secho(
                "No risk records. Reported expected loss of 0 "
                "means no recorded estimate, not proof of no risk.",
                fg=typer.colors.YELLOW,
            )

        # 6. Reconciliation with the existing views
        typer.echo("\n=== SUMMARY RECONCILIATION ===")

        if operational_summary:
            op = operational_summary[0]
            checks = {
                "invocations": (
                    invocations,
                    op["ai_invocations"],
                ),
                "successful": (
                    successful,
                    op["successful_invocations"],
                ),
                "tokens": (
                    tokens,
                    op["input_tokens"] + op["output_tokens"],
                ),
            }

            for metric, (detail, summary) in checks.items():
                status = "OK" if detail == summary else "MISMATCH"
                typer.echo(
                    f"  {metric}: detail={detail}, "
                    f"view={summary} [{status}]"
                )

            view_capacity = op["observed_capacity_hours_released"]
            if capacity is None:
                capacity_matches = view_capacity is None
            else:
                capacity_matches = (
                    view_capacity is not None
                    and abs(capacity - dec(view_capacity))
                    < Decimal("0.00000001")
                )

            typer.echo(
                "  capacity_hours: "
                f"[{'OK' if capacity_matches else 'MISMATCH'}]"
            )

        for fin in financial_summary:
            currency = fin["currency"]

            detail_cost = sum(
                (dec(r["effective_cost"]) for r in costs
                 if r["billing_currency"] == currency),
                Decimal("0"),
            )
            detail_realized = sum(
                (dec(r["amount"]) for r in verified
                 if r["currency"] == currency),
                Decimal("0"),
            )
            detail_risk = sum(
                (
                    dec(r["residual_likelihood"])
                    * dec(r["residual_impact_amount"])
                    for r in risks
                    if r["currency"] == currency
                ),
                Decimal("0"),
            )

            checks = {
                "cost": (
                    detail_cost,
                    fin["total_effective_cost"],
                ),
                "realized": (
                    detail_realized,
                    fin["financially_realized_value"],
                ),
                "expected_loss": (
                    detail_risk,
                    fin["residual_expected_loss"],
                ),
                "risk_adjusted_net": (
                    detail_realized - detail_cost - detail_risk,
                    fin["risk_adjusted_net_realized_value"],
                ),
            }

            typer.echo(f"\n  Currency: {currency}")
            for metric, (detail, summary) in checks.items():
                status = (
                    "OK" if detail == dec(summary) else "MISMATCH"
                )
                typer.echo(
                    f"  {metric}: detail={detail}, "
                    f"view={summary} [{status}]"
                )

        typer.echo("\n=== LINEAGE LIMITATIONS ===")
        typer.echo(
            "Cost, usage, and labor records link to their latest ingestion batch. "
            "Batch record counts cover the entire imported file, including other use cases. "
            "Earlier record versions and batch metadata for legacy records are not reconstructed."
        )
        typer.echo(
            "Financial realization and risk records retain source system and record IDs; "
            "batch provenance is not collected for those domains."
        )
        typer.echo(
            "Evidence class describes the record classification; "
            "it does not independently authenticate the source."
        )

    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


if __name__ == "__main__":
    app()
