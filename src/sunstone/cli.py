from __future__ import annotations

import logging
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer

from sunstone.config import (
    GCP_CONFIG_PATH,
    PROVIDER_CONFIG_PATH,
    REPO_ROOT,
    Settings,
    load_aws_data_export_settings,
    load_gcp_billing_export_settings,
)
from sunstone.db import connection, initialize_database
from sunstone.focus import convert_to_focus, focus_converter_path
from sunstone.focus_dataset import validate_focus_data
from sunstone.ingestion import ingest_cost, ingest_labor, ingest_usage
from sunstone.logging_setup import configure_logging
from sunstone.provenance import BILLING_PERIOD_PATTERN, ProvenanceRun, record_file_load
from sunstone.provider_billing import (
    billing_month_snapshot_key,
    billing_period_of_snapshot_key,
    destination_table,
    ingest_focus,
)
from sunstone.validation import infer_domain, validate_csv, validate_database

logger = logging.getLogger(__name__)

# Exit code for "the AWS export has no files to download yet", so a scheduler
# can tell it apart from success (0) and from an error (1).
NO_EXPORT_FILES_EXIT_CODE = 2


# DATA FLOW step 1 (both): the `sunstone` command starts here. pyproject.toml maps
# `sunstone = "sunstone.cli:app"`, and Typer dispatches `sunstone billing ...` to billing_app
# and `sunstone ingest ...` to ingest_app (see the add_typer calls below).
# Full walkthrough: docs/DATA_FLOW_WALKTHROUGH.md. List every step: grep -rn "DATA FLOW" src
app = typer.Typer(no_args_is_help=True, help="Sunstone AI value-realization toolkit.")
db_app = typer.Typer(no_args_is_help=True, help="Database commands.")
ingest_app = typer.Typer(no_args_is_help=True, help="Ingest starter data domains.")
metrics_app = typer.Typer(no_args_is_help=True, help="Compute/report starter metrics.")
focus_app = typer.Typer(no_args_is_help=True, help="Orchestrate external FOCUS tooling.")
sample_app = typer.Typer(no_args_is_help=True, help="Load Sunstone sample data.")
billing_app = typer.Typer(no_args_is_help=True, help="Provider billing exports and ingestion.")
usage_app = typer.Typer(
    no_args_is_help=True, help="Provider cost-and-usage, with optional operational telemetry."
)
pricing_app = typer.Typer(
    no_args_is_help=True, help="Dated public price catalogs, separate from reported charges."
)

app.add_typer(db_app, name="db")
app.add_typer(ingest_app, name="ingest")
app.add_typer(metrics_app, name="metrics")
app.add_typer(focus_app, name="focus")
app.add_typer(sample_app, name="sample")
app.add_typer(billing_app, name="billing")
app.add_typer(usage_app, name="usage")
app.add_typer(pricing_app, name="pricing")


@app.callback()
def configure_logging_for_command() -> None:
    """Runs before every command: log to the console and to logs/sunstone.log."""
    configure_logging(Settings.from_env().log_dir)


@pricing_app.command("sync-gcp")
def pricing_sync_gcp(
    period: str = typer.Option(
        ...,
        "--period",
        help="Usage month YYYY-MM; retrieves historical rates, not current prices retroactively.",
    ),
    currency: str = typer.Option("USD", "--currency"),
    source: Path | None = typer.Option(
        None,
        "--source",
        exists=True,
        dir_okay=False,
        help="Provider FOCUS CSV identifying the required services/SKUs.",
    ),
    max_pages: int = typer.Option(50, "--max-pages", min=1),
) -> None:
    """Retrieve observed SKU and configured model prices; retain evidence locally and in PostgreSQL."""
    import json

    from sunstone.pricing import requested_skus, retrieve, save_catalog, store_catalog

    try:
        config = json.loads(GCP_CONFIG_PATH.read_text())
        project = config["gcp_project"]
        catalog = retrieve(
            project,
            period,
            requested_skus(project, period, source),
            currency=currency,
            max_pages=max_pages,
        )
        path = save_catalog(catalog)
        initialize_database()
        with connection() as conn:
            count = store_catalog(conn, path)
        typer.echo(
            f"Stored {count} dated price versions; status={catalog['status']}; missing "
            f"SKU/windows={len(catalog['missing'])}"
        )
        typer.echo(f"Price evidence: {path}")
        typer.echo(
            "Basis: public list prices before credits/discounts. No estimates or charges were written to fact_cost."
        )
        for error in catalog["errors"]:
            typer.echo(f"ERROR: {error}")
        if catalog["missing"]:
            typer.echo(
                "SKUs absent from the public catalog: "
                + ", ".join(sorted({item["sku"] for item in catalog["missing"]}))
            )
        if catalog["status"] != "COMPLETE":
            raise typer.Exit(code=2)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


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
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1  # pragma: no cover - requires external DB
        _fail(exc)


def _ingest(path: Path, domain: str) -> None:
    try:
        with connection() as conn:
            count = {"usage": ingest_usage, "cost": ingest_cost, "labor": ingest_labor}[domain](
                conn, path
            )
        typer.echo(f"Ingested {count} {domain} row(s) from {path}")
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1  # pragma: no cover - requires external DB
        _fail(exc)


@ingest_app.command("usage")
def ingest_usage_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    _ingest(path, "usage")


@ingest_app.command("cost")
def ingest_cost_command(
    path: Path = typer.Argument(..., exists=True, dir_okay=False),
    focus_version: str | None = typer.Option(
        None,
        "--focus-version",
        help="Provider FOCUS version, 1.0–1.4. Omit only for legacy Sunstone CSVs.",
    ),
    source_system: str | None = typer.Option(None, "--source-system"),
    snapshot_key: str | None = typer.Option(
        None, "--snapshot-key", help="Stable name of a complete, nonoverlapping billing scope."
    ),
    use_case: str | None = typer.Option(None, "--use-case"),
    workload: str | None = typer.Option(None, "--workload"),
    metadata: Path | None = typer.Option(None, "--metadata", exists=True, dir_okay=False),
    allow_empty: bool = typer.Option(False, "--allow-empty"),
) -> None:
    # DATA FLOW step 8 (both): `sunstone ingest cost <csv> --focus-version ...` lands here.
    # The download commands print this command line; you run it yourself. With
    # --focus-version it goes to _ingest_focus, then provider_billing.ingest_focus.
    if focus_version:
        _ingest_focus(
            path,
            focus_version,
            source_system,
            snapshot_key,
            "cost_and_usage",
            use_case,
            workload,
            metadata,
            allow_empty,
        )
    elif any((source_system, snapshot_key, use_case, workload, metadata, allow_empty)):
        _fail(ValueError("Provider import options require --focus-version"))
    else:
        _ingest(path, "cost")


def _ingest_focus(
    path, version, source_system, snapshot_key, dataset, use_case, workload, metadata, allow_empty
):
    try:
        if not source_system or not snapshot_key:
            raise ValueError("Provider snapshots require --source-system and --snapshot-key")
        dataset_name = dataset.replace("-", "_")
        provenance_run = ProvenanceRun.start(Settings.from_env().provenance_events_path)
        # What the file_load provenance event records, whether the load succeeds or fails.
        load_event = {
            "source_path": path,
            "destination_table": destination_table(dataset_name),
            "source_system": source_system,
            "snapshot_key": snapshot_key,
            "dataset": dataset_name,
            "focus_version": version,
            "billing_period": billing_period_of_snapshot_key(snapshot_key),
        }
        started = time.monotonic()
        try:
            # DATA FLOW step 8 (both): open PostgreSQL with DATABASE_URL from .env (db.connection).
            with connection() as conn:
                count = ingest_focus(
                    conn,
                    path,
                    version=version,
                    source_system=source_system,
                    snapshot_key=snapshot_key,
                    dataset=dataset_name,
                    use_case_id=use_case,
                    workload_id=workload,
                    metadata_path=metadata,
                    allow_empty=allow_empty,
                )
        except Exception as err:
            record_file_load(
                provenance_run,
                **load_event,
                row_count=None,
                duration_seconds=time.monotonic() - started,
                error=err,
            )
            raise
        # DATA FLOW step 8 (both): the file_load event links these rows to the file's earlier
        # download or transformation event in data/provenance/events.jsonl.
        record_file_load(
            provenance_run,
            **load_event,
            row_count=count,
            duration_seconds=time.monotonic() - started,
        )
        typer.echo(
            f"Ingested {count} FOCUS {version} {dataset} row(s); replaced snapshot {snapshot_key!r}"
        )
        if dataset.replace("-", "_") == "cost_and_usage" and not use_case:
            typer.echo(
                "Charges without explicit Sunstone attribution are held under UC-UNALLOCATED."
            )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@ingest_app.command("focus")
def ingest_focus_command(
    path: Path = typer.Argument(..., exists=True, dir_okay=False),
    focus_version: str = typer.Option(..., "--focus-version"),
    source_system: str = typer.Option(..., "--source-system"),
    snapshot_key: str = typer.Option(..., "--snapshot-key"),
    dataset: str = typer.Option(
        "cost-and-usage",
        "--dataset",
        help="cost-and-usage, billing-period, contract-commitment, invoice-detail",
    ),
    use_case: str | None = typer.Option(None, "--use-case"),
    workload: str | None = typer.Option(None, "--workload"),
    metadata: Path | None = typer.Option(None, "--metadata", exists=True, dir_okay=False),
    allow_empty: bool = typer.Option(False, "--allow-empty"),
) -> None:
    """Import a complete provider FOCUS dataset without Sunstone-specific columns."""
    _ingest_focus(
        path,
        focus_version,
        source_system,
        snapshot_key,
        dataset,
        use_case,
        workload,
        metadata,
        allow_empty,
    )


@focus_app.command("validate")
def focus_validate(
    path: Path = typer.Argument(..., exists=True, dir_okay=False),
    focus_version: str = typer.Option(..., "--focus-version"),
    dataset: str = typer.Option("cost-and-usage", "--dataset"),
) -> None:
    """Check the full versioned ingestion schema; use the official Validator for conformance."""
    try:
        report = validate_focus_data(
            path.read_bytes(), focus_version, dataset.replace("-", "_"), str(path)
        )
        for warning in report.warnings:
            typer.echo(f"WARNING: {warning}")
        for error in report.errors:
            typer.echo(f"ERROR: {error}")
        typer.echo(
            f"Checked {report.rows_checked} row(s); ingestion schema={'OK' if report.ok else 'FAILED'}"
        )
        typer.echo(
            "Provider accounting and capability-dependent conformance require the official FOCUS Validator."
        )
        if not report.ok:
            raise typer.Exit(code=2)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


def _check_billing_period(value: str | None) -> str | None:
    if value is not None and not BILLING_PERIOD_PATTERN.fullmatch(value):
        raise typer.BadParameter(f"{value!r} is not a billing month in the form YYYY-MM")
    return value


def _check_billing_periods(values: list[str] | None) -> list[str] | None:
    for value in values or []:
        _check_billing_period(value)
    return values


def _powershell_quote(value: object) -> str:
    """Quote a value for a PowerShell command line: wrap it in single quotes, doubling any inside."""
    return "'" + str(value).replace("'", "''") + "'"


@billing_app.command("download-gcp-focus")
def download_gcp_focus_command(
    billing_period: str = typer.Option(
        ...,
        "--billing-period",
        callback=_check_billing_period,
        metavar="YYYY-MM",
        help="Invoice billing month.",
    ),
    table: str | None = typer.Option(
        None,
        "--table",
        help="Full project.dataset.gcp_billing_export_focus_ACCOUNT table ID. Default: table in config.toml.",
    ),
    project: str | None = typer.Option(
        None,
        "--query-project",
        help="Project billed for the query. Default: query_project in config.toml.",
    ),
    maximum_bytes_billed: int | None = typer.Option(
        None,
        "--maximum-bytes-billed",
        min=1,
        help="Refuse a query that would bill more bytes than this. Default: maximum_bytes_billed in config.toml.",
    ),
    sub_account: str | None = typer.Option(
        None, "--sub-account", help="Optional exact FOCUS SubAccountId filter."
    ),
    location: str = typer.Option(
        "US", "--location", help="BigQuery location of the billing export dataset."
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        help="New landing CSV; existing files are never overwritten. "
        "Default: data/raw/gcp/<billing period>/gcp-focus_<billing period>_<download time>.csv",
    ),
    # The backslash stops the help formatter from reading [gcp] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[gcp] section.",
    ),
) -> None:
    """Download one billing month of Google Cloud's FOCUS billing export from BigQuery.

    Runs a free BigQuery dry run first, logs the bytes the query would scan,
    and refuses if that is over the cap. Saves the rows unchanged as a CSV with
    a metadata file, then prints the command that loads them. Options left out
    come from the gcp settings in config.toml. Exit codes: 0 success, 1 error.
    """
    try:
        from sunstone.billing.gcp_focus import (
            download_gcp_focus_export,
            ingest_source_system,
            landing_path,
        )

        # DATA FLOW step 2 (GCP): `sunstone billing download-gcp-focus` lands here.
        # DATA FLOW step 3 (GCP): settings. Options left out come from the [gcp] section of
        # config.toml (BigQuery table, query project, byte cap); .env gives the data folders.
        # Steps 4 to 6 (authenticate, dry run and query, land) happen in download_gcp_focus_export.
        # There is no step 7 for Google Cloud: the landed CSV is loaded as it is.
        if table is None or project is None or maximum_bytes_billed is None:
            gcp_settings = load_gcp_billing_export_settings(config)
            table = table or gcp_settings.table
            project = project or gcp_settings.query_project
            maximum_bytes_billed = maximum_bytes_billed or gcp_settings.maximum_bytes_billed
        settings = Settings.from_env()
        output = output or landing_path(settings.raw_data_dir, billing_period, datetime.now(UTC))
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        csv_path, metadata_path = download_gcp_focus_export(
            table,
            billing_period,
            output,
            provenance_run=provenance_run,
            sub_account=sub_account,
            query_project=project,
            location=location,
            maximum_bytes_billed=maximum_bytes_billed,
        )
    except Exception as err:
        logger.exception("Downloading the Google Cloud FOCUS export failed.")
        raise typer.Exit(code=1) from err

    typer.echo(f"Saved provider charges: {csv_path}\nSaved export metadata: {metadata_path}")
    typer.echo("Load it with (PowerShell):")
    typer.echo(
        f"sunstone ingest cost {_powershell_quote(csv_path)}"
        " --focus-version 1.2"
        f" --source-system {_powershell_quote(ingest_source_system(table, sub_account))}"
        f" --snapshot-key {_powershell_quote(billing_month_snapshot_key(billing_period))}"
        f" --metadata {_powershell_quote(metadata_path)}"
    )


@billing_app.command("download-aws-focus")
def download_aws_focus_command(
    billing_periods: list[str] | None = typer.Option(
        None,
        "--billing-period",
        callback=_check_billing_periods,
        metavar="YYYY-MM",
        help="Only this billing month; repeat for several. Default: every billing period in the export.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Download billing periods again even if their S3 files have not changed.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only list what would be downloaded."),
    # The backslash stops the help formatter from reading [aws] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[aws] section.",
    ),
) -> None:
    """Download the AWS Data Exports FOCUS export from S3 and prepare it for loading.

    Saves each billing period's Parquet files unchanged under data/raw/aws/, and
    a CSV for `sunstone ingest cost` under data/prepared/aws/, then prints the
    command that loads it. Exit codes: 0 success, 1 error, 2 no export files
    found yet (Click also uses 2 for a mistyped command line).
    """
    try:
        from sunstone.billing import (
            aws_focus,
        )  # imported here because it needs the optional 'aws' extra
    except ImportError as err:
        logger.exception('AWS support is not installed. Run: pip install -e ".[aws]"')
        raise typer.Exit(code=1) from err
    try:
        # DATA FLOW step 2 (AWS): `sunstone billing download-aws-focus` lands here.
        # DATA FLOW step 3 (AWS): settings. The [aws] section of config.toml gives the bucket,
        # export name and AWS profile; .env gives the data folders. One ProvenanceRun (run_id)
        # ties together every event this command writes to data/provenance/events.jsonl.
        export_settings = load_aws_data_export_settings(config)
        settings = Settings.from_env()
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        # Steps 4 to 7 (authenticate, list, download, prepare) happen inside this call.
        result = aws_focus.download_aws_focus_export(
            aws_focus.s3_client_for_profile(export_settings.profile),
            export_settings,
            provenance_run,
            settings.raw_data_dir,
            settings.prepared_data_dir,
            billing_periods=set(billing_periods) if billing_periods else None,
            force=force,
            dry_run=dry_run,
        )
    except Exception as err:
        logger.exception("Downloading the AWS FOCUS export failed.")
        raise typer.Exit(code=1) from err

    for billing_period in result.unchanged_billing_periods:
        typer.echo(f"Unchanged since the last download: billing period {billing_period}")
    if dry_run:
        for billing_period in result.changed_billing_periods:
            typer.echo(f"Would download: billing period {billing_period}")
    for prepared in result.prepared_files:
        typer.echo(
            f"Prepared billing period {prepared.billing_period}: {prepared.csv_path} ({prepared.row_count:,} rows)"
        )
        typer.echo("Load it with (PowerShell):")
        typer.echo(
            f"sunstone ingest cost {_powershell_quote(prepared.csv_path)}"
            f" --focus-version {export_settings.focus_version}"
            f" --source-system {_powershell_quote(aws_focus.ingest_source_system(export_settings))}"
            f" --snapshot-key {_powershell_quote(billing_month_snapshot_key(prepared.billing_period))}"
            f" --metadata {_powershell_quote(prepared.metadata_path)}"
        )
    if not result.unchanged_billing_periods and not result.changed_billing_periods:
        typer.echo("No AWS FOCUS export files to download yet.")
        raise typer.Exit(code=NO_EXPORT_FILES_EXIT_CODE)


def _run_gcp_sync_command(domain: str, **kwargs) -> None:
    try:
        from sunstone.billing.gcp_audit import sync_billing_gcp, sync_usage_gcp

        reader = sync_billing_gcp if domain == "billing" else sync_usage_gcp
        report = reader(**kwargs, emit=typer.echo)
        for message in report["diagnoses"]:
            typer.echo(message)
        for error in report["errors"]:
            typer.secho(f"ERROR: {error}", fg=typer.colors.RED, err=True)
        if report["focus"].get("csv"):
            label = (
                "Provider billing CSV" if domain == "billing" else "Provider cost-and-usage CSV"
            )
            typer.echo(f"{label}: {report['focus']['csv']}")
        if report.get("application_usage", {}).get("csv"):
            typer.echo(f"Application telemetry CSV: {report['application_usage']['csv']}")
        if report.get("cloud_monitoring"):
            typer.echo(
                f"Cloud Monitoring telemetry: {report['cloud_monitoring']['status']}; "
                f"{report['cloud_monitoring']['path']}"
            )
        typer.echo(f"Database: provider cost rows ingested={report['database']['cost_ingested']}")
        if kwargs.get("telemetry"):
            typer.echo(
                f"Database: application telemetry rows ingested={report['database']['usage_ingested']}"
            )
        if report["status"] in {"ERROR", "PARTIAL"}:
            raise typer.Exit(code=3)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@billing_app.command("sync-gcp")
def sync_gcp_billing_command(
    config: Path = typer.Option(
        GCP_CONFIG_PATH,
        "--config",
        exists=True,
        dir_okay=False,
    ),
    billing_period: str | None = typer.Option(
        None, "--billing-period", help="UTC invoice month YYYY-MM; defaults to the current month."
    ),
    output_dir: Path = typer.Option(REPO_ROOT / "data/local/billing-audits", "--output-dir"),
    billing_project: str | None = typer.Option(None, "--billing-project"),
    focus_table: str | None = typer.Option(None, "--focus-table"),
    maximum_bytes_billed: int = typer.Option(
        1_000_000_000, "--maximum-bytes-billed", min=10485760
    ),
    ingest: bool = typer.Option(
        False, "--ingest", help="Apply migrations and ingest provider billing records only."
    ),
) -> None:
    """Audit and download provider billing records. Does not collect telemetry."""
    _run_gcp_sync_command(
        "billing",
        config_path=config,
        period=billing_period,
        output_root=output_dir,
        billing_project=billing_project,
        focus_table=focus_table,
        maximum_bytes_billed=maximum_bytes_billed,
        ingest=ingest,
    )


@usage_app.command("sync-gcp")
def sync_gcp_usage_command(
    config: Path = typer.Option(
        GCP_CONFIG_PATH,
        "--config",
        exists=True,
        dir_okay=False,
    ),
    period: str | None = typer.Option(
        None,
        "--period",
        help="Provider export month YYYY-MM; telemetry, if requested, uses the same UTC month.",
    ),
    telemetry: bool = typer.Option(
        False,
        "--telemetry",
        help="Also collect application evidence and Cloud Monitoring metrics.",
    ),
    usage_root: Path = typer.Option(
        REPO_ROOT / "data/local/gcp-workloads",
        "--usage-root",
        help="Local application evidence, read only with --telemetry.",
    ),
    output_dir: Path = typer.Option(REPO_ROOT / "data/local/usage-audits", "--output-dir"),
    billing_project: str | None = typer.Option(
        None, "--billing-project", help="Project hosting provider cost-and-usage exports."
    ),
    focus_table: str | None = typer.Option(None, "--focus-table"),
    maximum_bytes_billed: int = typer.Option(
        1_000_000_000, "--maximum-bytes-billed", min=10485760
    ),
    local_only: bool = typer.Option(
        False,
        "--local-only",
        help="With --telemetry, check saved application evidence without cloud or database access.",
    ),
    ingest: bool = typer.Option(
        False,
        "--ingest",
        help="Ingest provider costs; application telemetry is ingested only with --telemetry.",
    ),
) -> None:
    """Get provider cost-and-usage. Add --telemetry for operational telemetry."""
    _run_gcp_sync_command(
        "usage",
        config_path=config,
        period=period,
        telemetry=telemetry,
        usage_root=usage_root,
        output_root=output_dir,
        billing_project=billing_project,
        focus_table=focus_table,
        maximum_bytes_billed=maximum_bytes_billed,
        local_only=local_only,
        ingest=ingest,
    )


@ingest_app.command("labor")
def ingest_labor_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    _ingest(path, "labor")


@app.command("validate")
def validate_command(
    target: str = typer.Argument(..., help="CSV file path or one of: usage, cost, labor."),
    domain: str | None = typer.Option(
        None, "--domain", "-d", help="Required when filename does not identify the domain."
    ),
) -> None:
    path = Path(target)
    try:
        if path.exists():
            selected = domain or infer_domain(path)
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
        typer.echo(
            f"Checked {report.rows_checked} item(s); status={'OK' if report.ok else 'FAILED'}"
        )
        if not report.ok:
            raise typer.Exit(code=2)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@metrics_app.command("summarize")
def metrics_summarize(use_case: str | None = typer.Option(None, "--use-case")) -> None:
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
            db_conn: Any = conn
            operational = db_conn.execute(op_query, params).fetchall()
            financial = db_conn.execute(fin_query, params).fetchall()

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
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1  # pragma: no cover - requires external DB
        _fail(exc)


@focus_app.command("tools")
def focus_tools() -> None:
    path = focus_converter_path()
    if path:
        typer.echo(f"focus-converter: {path}")
    else:
        typer.echo("focus-converter: not installed (install with `pip install -e '.[focus]'`)")
    typer.echo(
        "FOCUS Validator: kept as an external CI/data-quality integration point; see README."
    )


@focus_app.command("convert")
def focus_convert(
    provider: str = typer.Argument(
        ..., help="Provider understood by the official converter, e.g. aws, azure, gcp, oci."
    ),
    data_path: Path = typer.Argument(..., exists=True),
    export_path: Path = typer.Argument(...),
    data_format: str = typer.Option("csv", "--data-format"),
    parquet_data_format: str | None = typer.Option(None, "--parquet-data-format"),
) -> None:
    try:
        convert_to_focus(provider, data_path, export_path, data_format, parquet_data_format)
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1  # pragma: no cover - external tool
        _fail(exc)


@sample_app.command("load")
def sample_load() -> None:
    """Load all three sample files after the database has been initialized."""
    try:
        sample_dir = REPO_ROOT / "data" / "sample"
        with connection() as conn:
            usage_rows = ingest_usage(conn, sample_dir / "ai_usage.csv")
            cost_rows = ingest_cost(conn, sample_dir / "focus_cost.csv")
            labor_rows = ingest_labor(conn, sample_dir / "labor.csv")
        typer.echo(f"Loaded sample data: usage={usage_rows}, cost={cost_rows}, labor={labor_rows}")
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1  # pragma: no cover - requires external DB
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
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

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
            if id_field == "cost_id" and "provider_name" in row:
                typer.echo(
                    f"    provider={row['provider_name']} | service={row['service_name']} | "
                    f"sku={row['sku_id']} | account={row['billing_account_id']} | "
                    f"invoice={row['invoice_id']} | category={row['charge_category']} | "
                    f"billed_cost={row['billed_cost']} | effective_cost={row['effective_cost']} "
                    f"{row['billing_currency']} | FOCUS={row['focus_version']}"
                )

        if any(str(row["source_system"]).startswith("sample-") for row in rows):
            typer.secho(
                "  WARNING: Synthetic sample records; not independently verified observations.",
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
                       f.effective_cost, f.billed_cost, f.provider_name, f.service_name,
                       f.sku_id, f.billing_account_id, f.invoice_id, f.charge_category, f.focus_version,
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
            f"\nSUNSTONE METRIC PROVENANCE\nUse case: {use_case_id} — {use_cases[0]['name']}"
        )

        # 1. Usage
        typer.echo("\n=== AI USAGE ===")
        typer.echo("Source: sunstone.fact_ai_usage")
        typer.echo("Formula: COUNT(*), COUNT(successful), SUM(tokens)")

        invocations = len(usage)
        successful = sum(1 for r in usage if r["successful"])
        tokens = sum((r["input_tokens"] or 0) + (r["output_tokens"] or 0) for r in usage)

        typer.echo(f"Invocations={invocations}, successful={successful}, tokens={tokens}")
        provenance(usage, "usage_id")

        # 2. Labor capacity
        typer.echo("\n=== LABOR CAPACITY ===")
        typer.echo("Source: sunstone.fact_labor")
        typer.echo("Formula: (SUM(BASELINE minutes) - SUM(AI_ASSISTED minutes)) / 60")

        baseline = sum(
            (dec(r["minutes_spent"]) for r in labor if r["measurement_context"] == "BASELINE"),
            Decimal("0"),
        )
        assisted = sum(
            (dec(r["minutes_spent"]) for r in labor if r["measurement_context"] == "AI_ASSISTED"),
            Decimal("0"),
        )

        has_baseline = any(r["measurement_context"] == "BASELINE" for r in labor)
        has_assisted = any(r["measurement_context"] == "AI_ASSISTED" for r in labor)

        capacity = (baseline - assisted) / Decimal("60") if has_baseline and has_assisted else None

        typer.echo(
            f"Baseline={baseline} min, "
            f"AI-assisted={assisted} min, "
            f"capacity_hours={capacity if capacity is not None else 'N/A'}"
        )
        provenance(labor, "labor_id")

        if capacity is not None:
            typer.echo("  Interpretation: capacity released, NOT financially realized savings.")

        # 3. Costs
        typer.echo("\n=== AI COST ===")
        typer.echo("Source: sunstone.fact_cost")
        typer.echo("Formula: SUM(effective_cost), grouped by currency")

        currencies = sorted({r["billing_currency"] for r in costs})

        for currency in currencies:
            currency_rows = [r for r in costs if r["billing_currency"] == currency]
            total = sum(
                (dec(r["effective_cost"]) for r in currency_rows),
                Decimal("0"),
            )

            typer.echo(f"\n{currency} total={total}")

            for row in currency_rows:
                typer.echo(f"  {row['cost_id']}: {row['effective_cost']} {currency}")

            provenance(currency_rows, "cost_id")

        if not costs:
            typer.echo("No cost records; cost is unknown.")

        # 4. Financial realization
        typer.echo("\n=== FINANCIAL REALIZATION ===")
        typer.echo("Source: sunstone.fact_financial_realization")
        typer.echo("Formula: SUM(amount) WHERE evidence_class='FINANCIAL'")

        verified = [r for r in realized if r["evidence_class"] == "FINANCIAL"]

        for currency in sorted({r["currency"] for r in verified}):
            amount = sum(
                (dec(r["amount"]) for r in verified if r["currency"] == currency),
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
            "Formula: SUM(residual_likelihood * residual_impact_amount), grouped by currency"
        )

        for currency in sorted({r["currency"] for r in risks if r["currency"] is not None}):
            currency_rows = [r for r in risks if r["currency"] == currency]
            expected_loss = sum(
                (
                    dec(r["residual_likelihood"]) * dec(r["residual_impact_amount"])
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
                typer.echo(f"  {metric}: detail={detail}, view={summary} [{status}]")

            view_capacity = op["observed_capacity_hours_released"]
            if capacity is None:
                capacity_matches = view_capacity is None
            else:
                capacity_matches = view_capacity is not None and abs(
                    capacity - dec(view_capacity)
                ) < Decimal("0.00000001")

            typer.echo(f"  capacity_hours: [{'OK' if capacity_matches else 'MISMATCH'}]")

        for fin in financial_summary:
            currency = fin["currency"]

            detail_cost = sum(
                (dec(r["effective_cost"]) for r in costs if r["billing_currency"] == currency),
                Decimal("0"),
            )
            detail_realized = sum(
                (dec(r["amount"]) for r in verified if r["currency"] == currency),
                Decimal("0"),
            )
            detail_risk = sum(
                (
                    dec(r["residual_likelihood"]) * dec(r["residual_impact_amount"])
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
                status = "OK" if detail == dec(summary) else "MISMATCH"
                typer.echo(f"  {metric}: detail={detail}, view={summary} [{status}]")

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
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


if __name__ == "__main__":
    app()
