from __future__ import annotations

import json
import logging
import os
import time
import traceback
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import typer

from sunstone import billing_status
from sunstone.config import (
    GCP_CONFIG_PATH,
    LOCAL_DATA_DIR,
    PROVIDER_CONFIG_PATH,
    REPO_ROOT,
    Settings,
    load_aws_data_export_settings,
    load_aws_usage_settings,
    load_contract_evaluation_settings,
    load_gcp_billing_export_settings,
    load_openai_settings,
    load_refresh_settings,
)
from sunstone.db import connection, initialize_database
from sunstone.focus import convert_to_focus, focus_converter_path
from sunstone.focus_dataset import validate_focus_data
from sunstone.ingestion import ingest_cost, ingest_labor, ingest_usage
from sunstone.logging_setup import configure_logging, human_size, mcp_server_log_format
from sunstone.provenance import BILLING_PERIOD_PATTERN, ProvenanceRun, record_file_load
from sunstone.provider_billing import (
    billing_month_snapshot_key,
    billing_period_of_snapshot_key,
    destination_table,
    ingest_focus,
    metadata_path_for,
)
from sunstone.validation import infer_domain, validate_csv, validate_database

logger = logging.getLogger(__name__)

# Exit code for "there is nothing to download for this billing month yet", so a
# scheduler can tell it apart from success (0) and from an error (1).
NOTHING_TO_DOWNLOAD_EXIT_CODE = 2
# Exit code for "`sunstone billing check` found something that needs attention".
NEEDS_ATTENTION_EXIT_CODE = 3


# Command names follow `sunstone <data area> <action> <provider> [--options]`: each word is a
# level of the command tree with its own --help, and options carry the variations.
#
# DATA FLOW step 1 (both): the `sunstone` command starts here. pyproject.toml maps
# `sunstone = "sunstone.cli:app"`, and Typer dispatches `sunstone billing download aws` to
# billing_app, then billing_download_app, then its "aws" command (see the add_typer calls below).
# Full walkthrough: docs/DATA_FLOW_WALKTHROUGH.md. List every step: grep -rn "DATA FLOW" src
app = typer.Typer(no_args_is_help=True, help="Sunstone AI value-realization toolkit.")
db_app = typer.Typer(no_args_is_help=True, help="Database commands.")
ingest_app = typer.Typer(
    no_args_is_help=True,
    help="Load Sunstone-format CSV files (usage, cost, labor). "
    "Provider FOCUS files use `sunstone billing load`.",
)
metrics_app = typer.Typer(no_args_is_help=True, help="Compute/report starter metrics.")
focus_app = typer.Typer(no_args_is_help=True, help="Orchestrate external FOCUS tooling.")
sample_app = typer.Typer(no_args_is_help=True, help="Load Sunstone sample data.")
billing_app = typer.Typer(
    no_args_is_help=True,
    help="Provider billing data: download FOCUS exports and load them into PostgreSQL.",
)
billing_download_app = typer.Typer(
    no_args_is_help=True,
    help="Download one billing month of a provider's FOCUS export into data/raw/.",
)
billing_sync_app = typer.Typer(
    no_args_is_help=True,
    help="Audit and download a provider's billing data in one step, optionally loading it.",
)
usage_app = typer.Typer(
    no_args_is_help=True, help="Provider cost-and-usage, with optional operational telemetry."
)
usage_download_app = typer.Typer(
    no_args_is_help=True,
    help="Download one billing month of a provider's own usage metrics, such as AI tokens.",
)
usage_sync_app = typer.Typer(
    no_args_is_help=True, help="Get a provider's cost-and-usage for one month."
)
pricing_app = typer.Typer(
    no_args_is_help=True, help="Dated public price catalogs, separate from reported charges."
)
pricing_sync_app = typer.Typer(
    no_args_is_help=True, help="Retrieve a provider's public prices for one month."
)

app.add_typer(db_app, name="db")
app.add_typer(ingest_app, name="ingest")
app.add_typer(metrics_app, name="metrics")
app.add_typer(focus_app, name="focus")
app.add_typer(sample_app, name="sample")
app.add_typer(billing_app, name="billing")
billing_app.add_typer(billing_download_app, name="download")
billing_app.add_typer(billing_sync_app, name="sync")
app.add_typer(usage_app, name="usage")
usage_app.add_typer(usage_download_app, name="download")
usage_app.add_typer(usage_sync_app, name="sync")
app.add_typer(pricing_app, name="pricing")
pricing_app.add_typer(pricing_sync_app, name="sync")
provenance_app = typer.Typer(
    no_args_is_help=True,
    help="The provenance log: where every piece of data came from and what was done to it.",
)
app.add_typer(provenance_app, name="provenance")
example_app = typer.Typer(
    no_args_is_help=True,
    help="The example company: generate its operational data and load it into PostgreSQL.",
)
app.add_typer(example_app, name="example")
allocation_app = typer.Typer(
    no_args_is_help=True,
    help="Cost allocation: which division, project and use case each charge belongs to.",
)
app.add_typer(allocation_app, name="allocation")
mcp_app = typer.Typer(
    no_args_is_help=True,
    help="Serve Sunstone's data to AI assistants over MCP (Model Context Protocol).",
)
app.add_typer(mcp_app, name="mcp")
finding_app = typer.Typer(
    no_args_is_help=True,
    help="Ask an AI model a question about Sunstone's data, and accept only an answer that "
    "obeys the finding ontology.",
)
app.add_typer(finding_app, name="finding")
contract_app = typer.Typer(
    no_args_is_help=True,
    help="Vendor contracts: extract their commercial facts with the Claude API, constrained by "
    "the contract ontology.",
)
app.add_typer(contract_app, name="contract")


@app.callback()
def configure_logging_for_command() -> None:
    """Runs before every command: log to the console and to logs/sunstone.log."""
    configure_logging(Settings.from_env().log_dir)


def _check_billing_period(value: str | None) -> str | None:
    """Refuse a --billing-period that is not a month in the form YYYY-MM."""
    if value is not None and not BILLING_PERIOD_PATTERN.fullmatch(value):
        raise typer.BadParameter(f"{value!r} is not a billing month in the form YYYY-MM")
    return value


@pricing_sync_app.command("gcp")
def pricing_sync_gcp(
    billing_period: str = typer.Option(
        ...,
        "--billing-period",
        callback=_check_billing_period,
        metavar="YYYY-MM",
        help="The billing month whose SKUs to price; retrieves that month's historical rates, "
        "not current prices.",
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
            billing_period,
            requested_skus(project, billing_period, source),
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


@example_app.command("advance")
def example_advance_command(
    through: str | None = typer.Option(
        None,
        "--through",
        help="Simulate the weeks that ended by this date, YYYY-MM-DD. Default: today.",
    ),
) -> None:
    """Bring the example company up to the last complete week, then load it.

    The first run chooses the company's seed and simulates its whole history; later runs add
    only the weeks that have ended since, leaving earlier weeks unchanged. Each week is
    written to data/raw/synthetic/weeks/<week>/ with provenance, the weeks are assembled into
    the company's tables, and those are loaded into PostgreSQL with the provenance log.
    """
    try:
        import pandas as pd

        from sunstone.company_simulation.advance import advance_company
        from sunstone.provenance import load_provenance_events

        settings = Settings.from_env()
        now = (
            pd.Timestamp(through) + pd.Timedelta(days=1)
            if through
            else pd.Timestamp.now(tz=UTC).tz_localize(None)
        )
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        result = advance_company(
            settings.raw_data_dir, settings.prepared_data_dir, provenance_run, now
        )
        if result.company_directory is None:
            typer.echo(f"The example company is up to date (seed {result.company_seed}).")
            return
        typer.echo(
            f"Added {len(result.weeks_added)} weeks (seed {result.company_seed}); assembled into "
            f"{result.company_directory}."
        )
        _load_example_company(settings, result.company_directory, provenance_run)
        with connection(settings) as conn:
            in_file, added = load_provenance_events(conn, settings.provenance_events_path)
        typer.echo(f"Loaded {added:,} new provenance events ({in_file:,} in the file).")
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@example_app.command("load")
def example_load_command() -> None:
    """Load the latest assembled example company into PostgreSQL, replacing earlier loads.

    The operations load in one transaction, with an ingestion batch and a file_load
    provenance event per file, linked to the event that assembled it. The cloud bill is then
    written as one FOCUS 1.2 file per month under data/prepared/ and loaded into fact_cost
    the way `sunstone billing load` loads a provider's bill.
    """
    try:
        from sunstone.company_simulation.advance import latest_company_directory

        settings = Settings.from_env()
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        _load_example_company(
            settings, latest_company_directory(settings.prepared_data_dir), provenance_run
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


def _load_example_company(
    settings: Settings, company_directory: Path, provenance_run: ProvenanceRun
) -> None:
    from sunstone.example_company import load_example_company, load_focus_bill, prepare_focus_bill

    with connection(settings) as conn:
        loaded_files = load_example_company(conn, company_directory, provenance_run)
        focus_paths = prepare_focus_bill(
            company_directory, settings.prepared_data_dir, provenance_run
        )
        charge_count = load_focus_bill(conn, focus_paths, provenance_run)
    for loaded_file in loaded_files:
        typer.echo(
            f"  {loaded_file.file_name} -> sunstone.{loaded_file.destination_table} "
            f"({loaded_file.row_count:,} rows)"
        )
    typer.echo(
        f"  billing_charges.csv -> {len(focus_paths)} monthly FOCUS 1.2 files -> "
        f"sunstone.fact_cost ({charge_count:,} rows)"
    )
    typer.echo(f"Loaded the example company from {company_directory}.")


@example_app.command("load-teams")
def example_load_teams_command() -> None:
    """Load only the example company's divisions, projects and use cases into PostgreSQL.

    For an install with real bills whose allocation rules name the example company's teams.
    Nothing else of the example company is loaded: no people, operations or charges, and no
    realization rates. The teams are written to data/prepared/example_teams/ first, then
    loaded with an ingestion batch and a file_load provenance event per file. Repeatable.
    """
    try:
        from sunstone.example_company import load_example_teams, write_example_teams

        settings = Settings.from_env()
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        teams_directory = write_example_teams(settings.prepared_data_dir, provenance_run)
        with connection(settings) as conn:
            loaded_files = load_example_teams(conn, teams_directory, provenance_run)
        for loaded_file in loaded_files:
            typer.echo(
                f"  {loaded_file.file_name} -> sunstone.{loaded_file.destination_table} "
                f"({loaded_file.row_count:,} rows)"
            )
        typer.echo(f"Loaded the example company's teams from {teams_directory}.")
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@allocation_app.command("load-rules")
def allocation_load_rules_command() -> None:
    """Load the install's allocation_rules.toml into sunstone.allocation_rule.

    Repeatable: the table always ends up holding exactly the file's rules. Run it after
    editing the file; the view sunstone.v_cost_allocated uses the new rules at once.
    """
    try:
        from sunstone.cost_allocation import ALLOCATION_RULES_PATH, load_allocation_rules

        with connection() as conn:
            use_case_count, rule_count = load_allocation_rules(conn)
        typer.echo(
            f"Loaded {rule_count} allocation rules and {use_case_count} use cases from "
            f"{ALLOCATION_RULES_PATH}."
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@allocation_app.command("coverage")
def allocation_coverage_command(
    first_month: str = typer.Option(..., "--from", help="First billing month, YYYY-MM."),
    last_month: str = typer.Option(..., "--to", help="Last billing month, YYYY-MM, included."),
) -> None:
    """Show how much spend is allocated by tag, by rule, or left Untagged, per provider.

    Shown twice: on billed cost (as invoiced, after credits) and on usage cost before
    credits (effective cost of Usage charges), because credits can cancel billed cost.
    """
    try:
        from sunstone.cost_allocation import read_allocated_charges
        from sunstone.metrics import (
            COST_BASIS_BILLED,
            COST_BASIS_USAGE_BEFORE_CREDITS,
            allocation_coverage,
        )

        for month in (first_month, last_month):
            if not BILLING_PERIOD_PATTERN.fullmatch(month):
                raise ValueError(f"A billing month must be YYYY-MM, not {month!r}")
        range_start = datetime.strptime(first_month, "%Y-%m").date()
        last_month_start = datetime.strptime(last_month, "%Y-%m").date()
        # The range runs up to, not including, the first day after the last month.
        if last_month_start.month == 12:
            range_end = last_month_start.replace(year=last_month_start.year + 1, month=1)
        else:
            range_end = last_month_start.replace(month=last_month_start.month + 1)
        with connection() as conn:
            rows = read_allocated_charges(conn, range_start, range_end)
        currency = rows[0]["billing_currency"] if rows else "no charges"
        for cost_basis in (COST_BASIS_BILLED, COST_BASIS_USAGE_BEFORE_CREDITS):
            typer.echo(
                f"\nAllocation coverage, {cost_basis.lower()} ({currency}), billing periods "
                f"{first_month} to {last_month}:"
            )
            for coverage in allocation_coverage(rows, cost_basis):
                parts = [f"  {coverage['Provider']}: total {coverage['Total']:,.2f}"]
                for label in ("Allocated by tag", "Allocated by rule", "Untagged"):
                    share = coverage[f"{label} share"]
                    share_text = f"{share:.1%}" if share is not None else "n/a"
                    parts.append(f"{label.lower()} {coverage[label]:,.2f} ({share_text})")
                parts.append(f"shared platform {coverage['Shared platform (part of rule)']:,.2f}")
                typer.echo("; ".join(parts))
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@mcp_app.command("serve")
def mcp_serve_command() -> None:
    """Run the MCP server over standard input and output, for an AI app such as Claude.

    The app starts this command itself; docs/MCP_SERVER.md shows how to set that up. Standard
    output carries the MCP messages, so nothing else is printed there: logs go to standard
    error and logs/sunstone.log. Needs the optional "mcp" dependencies (docs/MCP_SERVER.md).
    """
    try:
        from sunstone.mcp_server import serve

        serve()
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@mcp_app.command("calls")
def mcp_calls_command(
    call: str | None = typer.Argument(
        None,
        help="One call to show: its request ID from the list, or a result ID (or part of one) "
        "copied from a Sunstone source line in Claude.",
    ),
    last: int = typer.Option(20, "--last", min=1, help="How many recent calls to list."),
) -> None:
    """List the HTTP MCP server's recent calls, or show one call's log lines.

    Reads logs/sunstone_mcp_http.log, or logs/sunstone_mcp_http.clef when [logging] format in
    src/sunstone/config/mcp_server.toml is "json" (and the rotated copies). With no CALL, lists the most
    recent calls, oldest first: when each started (UTC), its request ID, the tool or prompt,
    how it ended and its inputs. With CALL, shows that call's log lines in order.
    """
    from sunstone.mcp_call_history import (
        CallNotFoundError,
        find_calls,
        format_call,
        format_call_list,
        mcp_calls,
        read_log_lines,
    )

    try:
        calls = mcp_calls(read_log_lines(Settings.from_env().log_dir, mcp_server_log_format()))
        if call is None:
            typer.echo(format_call_list(calls[-last:]) if calls else "No calls are logged yet.")
            return
        found = find_calls(calls, call)
    except (FileNotFoundError, CallNotFoundError) as err:
        typer.echo(str(err), err=True)
        raise typer.Exit(1) from err
    if len(found) > 1:
        typer.echo(f"{len(found)} calls fit '{call}'. Show one by its request ID:")
        typer.echo(format_call_list(found))
        return
    typer.echo(format_call(found[0]))


# How long Ctrl+C waits for open connections before the HTTP MCP server stops anyway. Claude
# keeps its connection open, so without a limit uvicorn's graceful shutdown waits forever.
SHUTDOWN_WAIT_SECONDS = 3


@mcp_app.command("serve-http")
def mcp_serve_http_command(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="The address to listen on. 0.0.0.0 listens on every one."
    ),
    port: int = typer.Option(8000, "--port", help="The port to listen on."),
    reload: bool = typer.Option(
        False,
        "--reload",
        help="For development: restart the server whenever a .py or .toml file in "
        "src/sunstone changes.",
    ),
) -> None:
    """Run the FastMCP server over Streamable HTTP at http://HOST:PORT/mcp.

    It answers AI spend and value questions from PostgreSQL (DATABASE_URL), with every
    session read-only. Logs go to the console and logs/sunstone_mcp_http.log, each line marked
    with the request ID of the call that caused it. Needs the optional "mcp" dependencies.
    With [tracing] endpoint set in mcp_server.toml it also sends OpenTelemetry traces there,
    which needs the optional "tracing" dependencies. README.md shows how to connect Claude.
    """
    try:
        import uvicorn

        from sunstone import tracing
        from sunstone.adapters import mcp_http_server

        # Read and check the settings first, so a bad one stops here rather than in every
        # worker that --reload starts.
        settings = mcp_http_server.serve_http_settings()
        address = f"http://{host}:{port}{mcp_http_server.MCP_PATH}"
        typer.echo(f"Sunstone MCP server: {address} (log: {settings.log_file})")
        if settings.tracing_endpoint:
            typer.echo(f"Traces: {tracing.traces_url(settings.tracing_endpoint)}")
        if reload:
            typer.echo(f"Reloads when files in {mcp_http_server.SOURCE_DIRECTORY} change.")
        typer.echo(
            f"Press Ctrl+C to stop. It waits up to {SHUTDOWN_WAIT_SECONDS} seconds for "
            "connected clients such as Claude, then stops."
        )
        options = {
            "host": host,
            "port": port,
            "log_config": None,
            "timeout_graceful_shutdown": SHUTDOWN_WAIT_SECONDS,
        }
        if reload:
            # uvicorn imports the factory in each worker it starts, which sets up its own
            # logging and tracing (app_for_serve_http).
            uvicorn.run(
                mcp_http_server.APP_FACTORY,
                factory=True,
                reload=True,
                reload_dirs=[str(mcp_http_server.SOURCE_DIRECTORY)],
                reload_includes=["*.py", "*.toml"],
                **options,
            )
        else:
            uvicorn.run(mcp_http_server.app_for_serve_http(), **options)
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@finding_app.command("ask")
def finding_ask_command(
    request_file: Path = typer.Argument(
        ..., help="A finding request (.toml): the question and the queries that answer it."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Also save the finding as JSON to this file."
    ),
    model: str | None = typer.Option(
        None, "--model", help="The Claude model to ask. Default: structured_answers.DEFAULT_MODEL."
    ),
) -> None:
    """Answer a finding request: run its queries as the read-only role, ask the Claude API,
    and print the finding as JSON once it obeys src/sunstone/finding_ontology.py.

    Example: sunstone finding ask docs/examples/finding_request_cheaper_model.toml
    Needs the optional "ai" dependencies, ANTHROPIC_API_KEY, and SUNSTONE_MCP_DATABASE_URL (the
    read-only role in docs/MCP_SERVER.md).
    """
    try:
        from sunstone.finding_client import ask_for_finding, load_finding_request
        from sunstone.structured_answers import DEFAULT_MODEL

        request = load_finding_request(request_file)
        finding = ask_for_finding(request, Settings.from_env(), model=model or DEFAULT_MODEL)
        finding_json = finding.model_dump_json(indent=2)
        typer.echo(finding_json)
        if output:
            output.write_text(finding_json + "\n", encoding="utf-8")
            logger.info(
                "Saved the finding from the Claude API to %s (%s).",
                output,
                human_size(len(finding_json.encode("utf-8"))),
            )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@contract_app.command("extract")
def contract_extract_command(
    contract_files: list[Path] = typer.Argument(
        ...,
        help="The contract packet: one file per document (.pdf, .md or .txt), such as an "
        "order form and a price list.",
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Also save the extraction as JSON to this file."
    ),
    model: str | None = typer.Option(
        None, "--model", help="The Claude model to ask. Default: structured_answers.DEFAULT_MODEL."
    ),
) -> None:
    """Extract a contract packet's contract period, billing terms and price per service, and
    print them as JSON once they obey src/sunstone/contract_ontology.py and every quote is in
    the documents.

    Example: sunstone contract extract evals/contract_extraction/CASE-001-seat-pricing/order_form.md
    Needs the optional "ai" dependencies (and "pdf" for PDF files) and ANTHROPIC_API_KEY;
    docs/CONTRACT_EXTRACTION.md shows how to install them.
    """
    try:
        from sunstone.contract_extraction import extract_contract
        from sunstone.structured_answers import DEFAULT_MODEL

        Settings.from_env()  # reads .env, where ANTHROPIC_API_KEY can be kept
        record = extract_contract(contract_files, model=model or DEFAULT_MODEL)
        record_json = record.model_dump_json(indent=2)
        typer.echo(record_json)
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(record_json + "\n", encoding="utf-8")
            logger.info(
                "Saved the contract extraction from the Claude API to %s (%s).",
                output,
                human_size(len(record_json.encode("utf-8"))),
            )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


class EvaluatedModel(StrEnum):
    CLAUDE = "claude"
    QWEN = "qwen"


@contract_app.command("evaluate")
def contract_evaluate_command(
    cases_folder: Path = typer.Argument(
        ..., help="The folder of reviewed cases, such as evals/contract_extraction."
    ),
    model: EvaluatedModel = typer.Option(..., "--model", help="Which model to measure."),
    repetitions: int | None = typer.Option(
        None, "--repetitions", min=1, help="Times to extract each case. Default: config.toml's."
    ),
    case_ids: list[str] = typer.Option(
        [], "--case", help="Run only this case, such as CASE-001. Repeat for more."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Check the cases and show the calls and cost; call no model."
    ),
    no_judge: bool = typer.Option(
        False,
        "--no-judge",
        help="Do not ask the judge model what differently worded names and units mean: count "
        "them only when worded as in the reviewed answer, or as decided in case.toml. Such a run "
        "is not stored in PostgreSQL.",
    ),
    no_load: bool = typer.Option(
        False, "--no-load", help="Keep the results in files only; do not store them in PostgreSQL."
    ),
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        help="Settings file with the \\[contract_evaluation] section.",
    ),
) -> None:
    """Extract the reviewed contract cases with a model and score every field.

    Example: sunstone contract evaluate evals/contract_extraction --model qwen --dry-run
    Costs are calculated from tokens and the price table in config.toml, never billed amounts.
    A name or unit worded unlike the reviewed answer is decided by the judge model in
    config.toml; its decisions are saved in each case's folder and reused.
    The results are stored in this install's PostgreSQL database; see `sunstone contract
    eval-report`.
    """
    try:
        from sunstone.contract_evaluation.evaluate_command import evaluate_contract_extraction

        # Also reads .env, where ANTHROPIC_API_KEY can be kept.
        events_path = Settings.from_env().provenance_events_path
        evaluate_contract_extraction(
            cases_folder,
            model_name=model.value,
            settings=load_contract_evaluation_settings(config),
            repetitions=repetitions,
            case_ids=case_ids,
            dry_run=dry_run,
            use_judge=not no_judge,
            load=not no_load,
            events_path=events_path,
            show=typer.echo,
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@contract_app.command("eval-load")
def contract_eval_load_command(
    cases_folder: Path = typer.Argument(
        ..., help="The folder of reviewed cases, such as evals/contract_extraction."
    ),
    run_folders: list[Path] = typer.Argument(
        None,
        help="The folder of each run to store, such as "
        "data/local/evals/contract_extraction/20261221T045144Z-95c0d0e2. None: only score the "
        "stored answers again.",
    ),
    outside_trend: str | None = typer.Option(
        None,
        "--outside-trend",
        help="Why these runs do not belong in the accuracy trend. They are stored and shown with "
        "this reason. Also works for runs stored before.",
    ),
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        help="Settings file with the \\[contract_evaluation] section, for the judge model.",
    ),
) -> None:
    """Store saved evaluation runs in PostgreSQL, and score every stored answer again with
    today's reviewed answers and rulings. The model that was measured is not called.

    Run it with no run folder after changing a ruling in a case.toml. Loading a run twice changes
    nothing.
    """
    try:
        from sunstone.contract_evaluation.evaluate_command import load_saved_runs

        load_saved_runs(
            cases_folder,
            run_folders or [],
            settings=load_contract_evaluation_settings(config),
            outside_trend_because=outside_trend,
            events_path=Settings.from_env().provenance_events_path,
            show=typer.echo,
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@contract_app.command("eval-report")
def contract_eval_report_command(
    run_id: str | None = typer.Option(None, "--run", help="Show this run only."),
    markdown: bool = typer.Option(False, "--markdown", help="Print Markdown instead of text."),
) -> None:
    """Show how accurately each model reads contracts: the latest run of each model side by side,
    and one line per run. Every figure comes from PostgreSQL."""
    try:
        from sunstone.contract_evaluation.evaluate_command import stored_accuracy_report

        typer.echo(stored_accuracy_report(run_id, markdown=markdown))
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


@provenance_app.command("load")
def provenance_load_command() -> None:
    """Load data/provenance/events.jsonl into sunstone.provenance_events.

    Repeatable: only events not loaded before are added, so run it after any
    download, generation or load. The dashboard reads the table to trace a
    figure back to its file and how that file was made.
    """
    try:
        from sunstone.provenance import load_provenance_events

        events_path = Settings.from_env().provenance_events_path
        with connection() as conn:
            in_file, added = load_provenance_events(conn, events_path)
        typer.echo(
            f"Loaded {events_path}: {in_file:,} events in the file, {added:,} new in "
            "sunstone.provenance_events."
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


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
    """Load a Sunstone-format AI usage CSV, such as data/sample/ai_usage.csv."""
    _ingest(path, "usage")


@ingest_app.command("cost")
def ingest_cost_command(path: Path = typer.Argument(..., exists=True, dir_okay=False)) -> None:
    """Load a Sunstone-format cost CSV, such as data/sample/focus_cost.csv.

    Provider FOCUS exports from `sunstone billing download` are loaded with
    `sunstone billing load` instead.
    """
    _ingest(path, "cost")


def _load_focus_file(
    path: Path,
    version: str,
    source_system: str,
    snapshot_key: str,
    dataset: str,
    use_case: str | None,
    workload: str | None,
    metadata: Path | None,
    allow_empty: bool,
) -> None:
    """Load one provider FOCUS file into PostgreSQL and record its file_load provenance event."""
    try:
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


def _values_from_metadata(
    path: Path,
    metadata: Path | None,
    focus_version: str | None,
    source_system: str | None,
    snapshot_key: str | None,
) -> tuple[Path | None, str, str, str]:
    """Fill in the load options left out, from the CSV's metadata file.

    The metadata file is the one given with --metadata, or else the one saved
    beside the CSV by `sunstone billing download`. Options given on the command
    line win; `ingest_focus` then refuses any that contradict the metadata file.
    Returns the metadata file (or None) and the FOCUS version, source system and
    snapshot key to load with.
    """
    if metadata is None and metadata_path_for(path).exists():
        metadata = metadata_path_for(path)
    recorded = json.loads(metadata.read_text(encoding="utf-8-sig")) if metadata else {}
    focus_version = focus_version or recorded.get("FocusVersion")
    source_system = source_system or recorded.get("SourceSystem")
    snapshot_key = snapshot_key or recorded.get("SnapshotKey")
    missing = [
        option
        for option, value in (
            ("--focus-version", focus_version),
            ("--source-system", source_system),
            ("--snapshot-key", snapshot_key),
        )
        if not value
    ]
    if missing:
        where = f"its metadata file {metadata}" if metadata else "no metadata file beside it"
        raise typer.BadParameter(
            f"{path.name} has {where} recording them, so pass " + ", ".join(missing) + "."
        )
    return metadata, focus_version, source_system, snapshot_key


@billing_app.command("load")
def billing_load_command(
    path: Path = typer.Argument(..., exists=True, dir_okay=False, help="The FOCUS CSV to load."),
    focus_version: str | None = typer.Option(
        None,
        "--focus-version",
        help="FOCUS version of the file, 1.0 to 1.4. Default: from the metadata file.",
    ),
    source_system: str | None = typer.Option(
        None,
        "--source-system",
        help="Where the file came from, such as aws-focus:<bucket>/<export>. "
        "Default: from the metadata file.",
    ),
    snapshot_key: str | None = typer.Option(
        None,
        "--snapshot-key",
        help="Name of the complete scope this file replaces, such as billing-month:2026-11. "
        "Default: from the metadata file.",
    ),
    dataset: str = typer.Option(
        "cost-and-usage",
        "--dataset",
        help="cost-and-usage, billing-period, contract-commitment, invoice-detail",
    ),
    use_case: str | None = typer.Option(None, "--use-case"),
    workload: str | None = typer.Option(None, "--workload"),
    metadata: Path | None = typer.Option(
        None,
        "--metadata",
        exists=True,
        dir_okay=False,
        help="The file's metadata; its checksum and row count are checked. "
        "Default: <csv>.metadata.json beside the CSV, if there is one.",
    ),
    allow_empty: bool = typer.Option(
        False, "--allow-empty", help="Allow an empty file, which clears this scope's charges."
    ),
) -> None:
    """Load one provider FOCUS file into PostgreSQL, replacing that scope's earlier rows.

    The same command for every provider. For a file from `sunstone billing
    download`, the file name is enough: its metadata file records the FOCUS
    version, source system and snapshot key. Files from elsewhere need those
    options. Loading the same billing month twice never duplicates charges.
    """
    # DATA FLOW step 8 (both): `sunstone billing load <csv>` lands here. Options left out are
    # read from the metadata file, then _load_focus_file calls provider_billing.ingest_focus.
    metadata, focus_version, source_system, snapshot_key = _values_from_metadata(
        path, metadata, focus_version, source_system, snapshot_key
    )
    _load_focus_file(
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


@billing_app.command("check")
def billing_check_command(
    billing_period: str | None = typer.Option(
        None,
        "--billing-period",
        callback=_check_billing_period,
        metavar="YYYY-MM",
        help="Only this billing month. Default: every month loaded.",
    ),
    provider: str | None = typer.Option(
        None,
        "--provider",
        metavar="aws|gcp",
        help="Only this provider. Default: every provider loaded.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Skip listing the AWS export in S3, which finds exports not yet downloaded.",
    ),
    # The backslash stops the help formatter from reading [aws] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[aws] section, for the S3 listing.",
    ),
) -> None:
    """Check that each loaded billing month is current, complete and invoiced.

    For each provider and billing month in PostgreSQL: its status (Open,
    Awaiting invoice or Invoiced), how recent its charges are, whether the
    loaded file is the newest download, whether rows and BilledCost still match
    that file, and for AWS whether S3 holds a newer export. Prints BilledCost
    per currency to compare with the provider's billing console. Reads only.

    Exit codes: 0 everything consistent, 1 error, 3 something needs attention.
    """
    if provider is not None and provider not in billing_status.PROVIDER_LABELS:
        raise typer.BadParameter(f"{provider!r} is not a provider; use aws or gcp.")
    started = time.monotonic()
    logger.info("Checking that the loaded billing months are current and complete.")
    try:
        settings = Settings.from_env()
        now = datetime.now(UTC)
        with connection() as conn:
            loaded_months = [
                month
                for month in billing_status.read_loaded_months(conn)
                if (billing_period is None or month.billing_period == billing_period)
                and (provider is None or month.provider == provider)
            ]
        # List S3 when AWS is set up or asked about, so months delivered but never loaded
        # show up too. Without an [aws] section and AWS months, there is nothing to list.
        has_aws_months = any(month.provider == "aws" for month in loaded_months)
        lists_s3 = (
            not offline
            and provider in (None, "aws")
            and (
                provider == "aws"
                or has_aws_months
                or billing_status.aws_export_is_configured(config)
            )
        )
        aws_export = billing_status.list_aws_export(config, settings) if lists_s3 else None
        statuses = [
            billing_status.check_loaded_month(month, settings, now, aws_export)
            for month in loaded_months
        ]
        if aws_export is not None:
            statuses += [
                status
                for status in billing_status.months_only_in_s3(aws_export, loaded_months)
                if billing_period is None or status.billing_period == billing_period
            ]
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)

    statuses.sort(key=lambda status: (status.billing_period, status.provider))
    _echo_billing_statuses(statuses, offline=offline)
    attention_count = sum(1 for status in statuses if status.needs_attention)
    logger.info(
        "Checked %d billing month(s) in %.1f seconds; %d need attention.",
        len(statuses),
        time.monotonic() - started,
        attention_count,
    )
    if attention_count:
        raise typer.Exit(code=NEEDS_ATTENTION_EXIT_CODE)


def _echo_billing_statuses(statuses: list[billing_status.MonthStatus], *, offline: bool) -> None:
    """Print one block per provider and billing month, then a one-line summary."""
    if not statuses:
        typer.echo("No provider billing months are loaded in PostgreSQL yet.")
        return
    for status in statuses:
        label = billing_status.PROVIDER_LABELS.get(status.provider, status.provider)
        provisional = (
            " (provisional)" if status.status in billing_status.PROVISIONAL_STATUSES else ""
        )
        data_through = (
            f" | data through {status.data_through:%Y-%m-%d %H:%M} UTC"
            if status.data_through
            else ""
        )
        typer.echo(
            f"\n{label} | billing period {status.billing_period} | "
            f"{status.status}{provisional}{data_through}"
        )
        if status.loaded_at is not None:
            typer.echo(
                f"  Loaded {status.loaded_at:%Y-%m-%d %H:%M} UTC from {status.loaded_file_name}"
            )
        if status.billed_cost_by_currency:
            typer.echo(
                "  BilledCost: "
                + billing_status.format_amounts(status.billed_cost_by_currency)
                + f" (compare with the {label} billing console)"
            )
        for finding in status.findings:
            typer.echo(f"  {finding.level:<9}  {finding.message}")
    attention_count = sum(1 for status in statuses if status.needs_attention)
    typer.echo(f"\nChecked {len(statuses)} billing month(s); {attention_count} need attention.")
    if offline:
        typer.echo(
            "S3 was not listed (--offline), so AWS exports not yet downloaded are not shown."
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


def _powershell_quote(value: object) -> str:
    """Quote a value for a PowerShell command line: wrap it in single quotes, doubling any inside."""
    return "'" + str(value).replace("'", "''") + "'"


# --- sunstone billing download <provider> ----------------------------------------------------
# Both providers share these options and messages, so the two commands look and act the same;
# only the source (and the source's own settings) differ.

BILLING_PERIOD_OPTION = typer.Option(
    None,
    "--billing-period",
    callback=_check_billing_period,
    metavar="YYYY-MM",
    help="The billing month to download. Default: the current month (UTC).",
)
DRY_RUN_OPTION = typer.Option(
    False, "--dry-run", help="Only check what would be downloaded; save nothing."
)
FORCE_OPTION = typer.Option(
    False,
    "--force",
    help="Save the month again even if it is unchanged since the last download.",
)
LOAD_OPTION = typer.Option(
    True,
    "--load/--no-load",
    help="Load the month into PostgreSQL after saving it (the default), as `sunstone billing "
    "load` does; an unchanged month loads its most recent file again. --no-load only saves "
    "the files, to inspect them first.",
)


def current_billing_period() -> str:
    """The current billing month in UTC, as YYYY-MM: the default for downloads."""
    return datetime.now(UTC).strftime("%Y-%m")


def _echo_unchanged(billing_period: str) -> None:
    typer.echo(
        f"Billing period {billing_period} is unchanged since the last download; nothing was "
        "saved. Use --force to save it again."
    )


def _echo_saved(billing_period: str, csv_path: Path, row_count: int) -> None:
    typer.echo(f"Saved billing period {billing_period}: {csv_path} ({row_count:,} rows)")


def _load_or_show_load_command(
    billing_period: str, csv_path: Path, focus_version: str, source_system: str, *, load: bool
) -> None:
    """Load the month's file into PostgreSQL; with --no-load, print the command that does.

    The printed command only needs the file name, because the file's metadata
    records the rest. Loading here passes the values explicitly, so it also
    works for files saved before the metadata recorded them.
    """
    load_command = f"sunstone billing load {_powershell_quote(csv_path)}"
    if not load:
        typer.echo("Not loaded (--no-load). Load it with (PowerShell):")
        typer.echo(load_command)
        return
    # DATA FLOW step 8 (both): by default the download command loads the file itself.
    try:
        _load_focus_file(
            csv_path,
            focus_version,
            source_system,
            billing_month_snapshot_key(billing_period),
            "cost-and-usage",
            None,
            None,
            metadata_path_for(csv_path),
            False,
        )
    except typer.Exit:
        # The download itself succeeded; say so, and how to load it once the cause is fixed.
        typer.echo(f"The download is saved but was not loaded. Load it later with: {load_command}")
        raise


def _load_unchanged_month(
    billing_period: str, latest_file: Path | None, focus_version: str, source_system: str
) -> None:
    """For an unchanged month, load the month's most recent file again (unless --no-load).

    Loading is repeatable: the month's rows are replaced, never added to.
    """
    if latest_file is None:
        typer.echo(
            f"No saved file for billing period {billing_period} to load. Run the download "
            "again with --force to save one."
        )
        raise typer.Exit(code=1)
    typer.echo(f"Loading the most recent file again: {latest_file}")
    _load_or_show_load_command(
        billing_period, latest_file, focus_version, source_system, load=True
    )


@billing_download_app.command("aws")
def download_aws_command(
    billing_period: str | None = BILLING_PERIOD_OPTION,
    dry_run: bool = DRY_RUN_OPTION,
    force: bool = FORCE_OPTION,
    load: bool = LOAD_OPTION,
    # The backslash stops the help formatter from reading [aws] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[aws] section (bucket, export name, AWS profile).",
    ),
) -> None:
    """Download one billing month of the AWS Data Exports FOCUS export from S3.

    Saves the month's Parquet files unchanged under data/raw/aws/, joins them
    into one CSV under data/prepared/aws/, and loads it into PostgreSQL
    (--no-load only saves the files). A month whose S3
    files have not changed since the last download is skipped without
    downloading anything.

    Exit codes: 0 success or unchanged, 1 error, 2 nothing to download yet.
    """
    billing_period = billing_period or current_billing_period()
    try:
        from sunstone.billing import (
            aws_focus,
        )  # imported here because it needs the optional 'aws' extra
    except ImportError as err:
        logger.exception('AWS support is not installed. Run: pip install -e ".[aws]"')
        raise typer.Exit(code=1) from err
    try:
        # DATA FLOW step 2 (AWS): `sunstone billing download aws` lands here.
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
            billing_periods={billing_period},
            force=force,
            dry_run=dry_run,
        )
    except Exception as err:
        logger.exception("Downloading the AWS FOCUS export failed.")
        raise typer.Exit(code=1) from err

    source_system = aws_focus.ingest_source_system(export_settings)
    if billing_period in result.unchanged_billing_periods:
        _echo_unchanged(billing_period)
        if load:
            _load_unchanged_month(
                billing_period,
                aws_focus.find_latest_prepared_file(settings.prepared_data_dir, billing_period),
                export_settings.focus_version,
                source_system,
            )
        return
    if dry_run and billing_period in result.changed_billing_periods:
        typer.echo(f"Dry run: would download billing period {billing_period} from S3.")
        return
    for prepared in result.prepared_files:
        _echo_saved(prepared.billing_period, prepared.csv_path, prepared.row_count)
        _load_or_show_load_command(
            prepared.billing_period,
            prepared.csv_path,
            export_settings.focus_version,
            source_system,
            load=load,
        )
    if not result.prepared_files:
        typer.echo(f"No AWS FOCUS export files for billing period {billing_period} yet.")
        raise typer.Exit(code=NOTHING_TO_DOWNLOAD_EXIT_CODE)


@billing_download_app.command("gcp")
def download_gcp_command(
    billing_period: str | None = BILLING_PERIOD_OPTION,
    dry_run: bool = DRY_RUN_OPTION,
    force: bool = FORCE_OPTION,
    load: bool = LOAD_OPTION,
    # The backslash stops the help formatter from reading [gcp] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[gcp] section (BigQuery table, query project, byte cap).",
    ),
    table: str | None = typer.Option(
        None,
        "--table",
        help="Full project.dataset.gcp_billing_export_focus_ACCOUNT table ID. Default: table in config.toml.",
    ),
    query_project: str | None = typer.Option(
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
        None,
        "--sub-account",
        help="Only this FOCUS SubAccountId (Google Cloud project). Default: sub_account in "
        "config.toml, else every project.",
    ),
    location: str = typer.Option(
        "US", "--location", help="BigQuery location of the billing export dataset."
    ),
) -> None:
    """Download one billing month of Google Cloud's FOCUS billing export from BigQuery.

    Runs a free BigQuery dry run first, logs the bytes the query would scan,
    and refuses if that is over the cap. Saves the rows unchanged as a CSV
    with a metadata file under data/raw/gcp/, and loads it into PostgreSQL
    (--no-load only saves the files). A month whose rows
    match the last download is not saved again; BigQuery has no free way to
    tell, so the query still runs.

    Exit codes: 0 success or unchanged, 1 error, 2 nothing to download yet.
    """
    billing_period = billing_period or current_billing_period()
    try:
        from sunstone.billing import gcp_focus

        # DATA FLOW step 2 (GCP): `sunstone billing download gcp` lands here.
        # DATA FLOW step 3 (GCP): settings. Options left out come from the [gcp] section of
        # config.toml (BigQuery table, query project, byte cap); .env gives the data folders.
        # Steps 4 to 6 (authenticate, dry run and query, land) happen in download_gcp_focus_export.
        # There is no step 7 for Google Cloud: the landed CSV is loaded as it is.
        if None in (table, query_project, maximum_bytes_billed, sub_account):
            gcp_settings = load_gcp_billing_export_settings(config)
            table = table or gcp_settings.table
            query_project = query_project or gcp_settings.query_project
            maximum_bytes_billed = maximum_bytes_billed or gcp_settings.maximum_bytes_billed
            sub_account = sub_account or gcp_settings.sub_account
        settings = Settings.from_env()
        provenance_run = ProvenanceRun.start(settings.provenance_events_path)
        query_options = {
            "provenance_run": provenance_run,
            "sub_account": sub_account,
            "query_project": query_project,
            "location": location,
            "maximum_bytes_billed": maximum_bytes_billed,
        }
        if dry_run:
            estimated_bytes = gcp_focus.estimate_gcp_focus_download(
                table, billing_period, **query_options
            )
        else:
            previous_download = gcp_focus.find_latest_download(
                settings.raw_data_dir, billing_period
            )
            landed = gcp_focus.download_gcp_focus_export(
                table,
                billing_period,
                gcp_focus.landing_path(settings.raw_data_dir, billing_period, datetime.now(UTC)),
                previous_download=None if force else previous_download,
                **query_options,
            )
    except Exception as err:
        logger.exception("Downloading the Google Cloud FOCUS export failed.")
        raise typer.Exit(code=1) from err

    if dry_run:
        typer.echo(
            f"Dry run: would download billing period {billing_period} from BigQuery, "
            f"scanning {human_size(estimated_bytes)}."
        )
        return
    source_system = gcp_focus.ingest_source_system(table, sub_account)
    if landed is None:
        _echo_unchanged(billing_period)
        if load:
            _load_unchanged_month(
                billing_period, previous_download, gcp_focus.GCP_FOCUS_VERSION, source_system
            )
        return
    csv_path, metadata_path = landed
    row_count = json.loads(metadata_path.read_text(encoding="utf-8"))["RecordCount"]
    if row_count == 0:
        typer.echo(
            f"No Google Cloud FOCUS charges for billing period {billing_period} yet. "
            f"The empty result was saved as evidence: {csv_path}"
        )
        raise typer.Exit(code=NOTHING_TO_DOWNLOAD_EXIT_CODE)
    _echo_saved(billing_period, csv_path, row_count)
    _load_or_show_load_command(
        billing_period, csv_path, gcp_focus.GCP_FOCUS_VERSION, source_system, load=load
    )


@billing_app.command("refresh")
def billing_refresh_command(
    every_hours: float | None = typer.Option(
        None,
        "--every-hours",
        min=0.25,
        help="Refresh again each time this many hours have passed, until stopped (as dekit "
        "runs it). Left out, refresh once and exit.",
    ),
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[refresh] providers.",
    ),
) -> None:
    """Download and load the months providers may still change, from each listed provider.

    The providers are listed in the [refresh] section of config.toml. Downloads the current
    month (UTC), and last month too until the 10th, with `sunstone billing download
    <provider>`, one after another; a failure is logged and the rest still run. A month
    that has not changed is not saved again.

    Exit codes (once): 0 every download succeeded or had nothing new, 1 any failed.
    """
    from datetime import timedelta

    from sunstone.billing import refresh

    try:
        providers = load_refresh_settings(config).providers
    except Exception as err:
        logger.exception("Reading the [refresh] settings failed.")
        raise typer.Exit(code=1) from err
    if every_hours is None:
        results = refresh.refresh_once(providers, datetime.now(UTC))
        raise typer.Exit(code=0 if refresh.all_succeeded(results) else 1)
    refresh.refresh_every(providers, timedelta(hours=every_hours))


# The environment variable holding each AI provider's Admin key, read from the install's .env.
ADMIN_KEY_VARIABLES = {"anthropic": "ANTHROPIC_ADMIN_KEY", "openai": "OPENAI_ADMIN_KEY"}


def _admin_key(provider: str) -> str:
    variable = ADMIN_KEY_VARIABLES[provider]
    key = os.environ.get(variable, "").strip()
    if not key:
        raise ValueError(f"Set {variable} in this install's .env to an Admin key for {provider}.")
    return key


def _finish_ai_vendor_download(
    download: Any, display_name: str, billing_period: str, *, load: bool
) -> None:
    """Report what an Anthropic or OpenAI download saved, then load its costs and usage."""
    from sunstone.billing.vendor_api import FOCUS_VERSION, UnchangedMonth

    if isinstance(download, UnchangedMonth):
        typer.echo(
            f"{display_name} billing period {billing_period} is unchanged since "
            f"{download.previous_raw_path}; nothing saved or loaded (--force saves it again)."
        )
        return
    if download is None:
        typer.echo(
            f"No whole day of billing period {billing_period} has passed yet; nothing to "
            f"download from {display_name}."
        )
        raise typer.Exit(code=NOTHING_TO_DOWNLOAD_EXIT_CODE)
    typer.echo(
        f"Saved {display_name} billing period {billing_period}: {download.raw_path} "
        f"({download.usage_row_count:,} usage rows)"
    )
    _echo_saved(billing_period, download.focus_csv_path, download.charge_count)
    source_system = json.loads(download.focus_metadata_path.read_text(encoding="utf-8"))[
        "SourceSystem"
    ]
    if download.charge_count:
        _load_or_show_load_command(
            billing_period, download.focus_csv_path, FOCUS_VERSION, source_system, load=load
        )
    else:
        typer.echo(f"No {display_name} costs for billing period {billing_period}; none loaded.")
    if load and download.usage_row_count:
        _load_usage_metrics_file(download.raw_path, download.raw_metadata_path, billing_period)


@billing_download_app.command("anthropic")
def download_anthropic_command(
    billing_period: str | None = BILLING_PERIOD_OPTION,
    force: bool = FORCE_OPTION,
    load: bool = typer.Option(
        True,
        "--load/--no-load",
        help="Load the costs into sunstone.fact_cost and the token counts into "
        "sunstone.provider_usage_metric (the default). --no-load only saves the files.",
    ),
) -> None:
    """Download one billing month of Anthropic cost and token usage, converted to FOCUS.

    Reads Anthropic's Usage and Cost Analytics API with the Admin key in ANTHROPIC_ADMIN_KEY
    (an Admin key needs a Claude Console organization). Saves the answers under
    data/raw/anthropic/, converts the costs into FOCUS 1.2 rows beside them, and loads both,
    replacing the month's earlier load. Cost is after discounts and before credits, so it may
    not match an invoice. Claude Pro and Max subscriptions are not included. The current
    month runs to the start of today.

    Exit codes: 0 success, 1 error, 2 nothing to download yet.
    """
    billing_period = billing_period or current_billing_period()
    try:
        from sunstone.billing import anthropic_costs

        settings = Settings.from_env()
        download = anthropic_costs.download_month(
            anthropic_costs.api_client(_admin_key("anthropic")),
            ProvenanceRun.start(settings.provenance_events_path),
            settings.raw_data_dir,
            billing_period,
            datetime.now(UTC),
            force=force,
        )
    except Exception as err:
        logger.exception("Downloading Anthropic cost and usage failed.")
        raise typer.Exit(code=1) from err
    _finish_ai_vendor_download(download, "Anthropic", billing_period, load=load)


@billing_download_app.command("openai")
def download_openai_command(
    billing_period: str | None = BILLING_PERIOD_OPTION,
    force: bool = FORCE_OPTION,
    load: bool = typer.Option(
        True,
        "--load/--no-load",
        help="Load the costs into sunstone.fact_cost and the token counts into "
        "sunstone.provider_usage_metric (the default). --no-load only saves the files.",
    ),
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[openai] organization_id.",
    ),
) -> None:
    """Download one billing month of OpenAI cost and token usage, converted to FOCUS.

    Reads OpenAI's Costs and Completions usage APIs with the Admin key in OPENAI_ADMIN_KEY.
    The organization ID comes from the [openai] section of config.toml. Saves the answers
    under data/raw/openai/, converts the costs into FOCUS 1.2 rows beside them, and loads
    both, replacing the month's earlier load. Credits and prepaid balances are not in the
    API, so cost may not match an invoice. The current month runs to the start of today.

    Exit codes: 0 success, 1 error, 2 nothing to download yet.
    """
    billing_period = billing_period or current_billing_period()
    try:
        from sunstone.billing import openai_costs

        organization_id = load_openai_settings(config).organization_id
        settings = Settings.from_env()
        download = openai_costs.download_month(
            openai_costs.api_client(_admin_key("openai")),
            ProvenanceRun.start(settings.provenance_events_path),
            settings.raw_data_dir,
            billing_period,
            datetime.now(UTC),
            organization_id=organization_id,
            force=force,
        )
    except Exception as err:
        logger.exception("Downloading OpenAI cost and usage failed.")
        raise typer.Exit(code=1) from err
    _finish_ai_vendor_download(download, "OpenAI", billing_period, load=load)


@usage_download_app.command("aws")
def usage_download_aws_command(
    billing_period: str | None = BILLING_PERIOD_OPTION,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Only list the Bedrock models with metrics; read and save nothing.",
    ),
    load: bool = typer.Option(
        True,
        "--load/--no-load",
        help="Load the month into sunstone.provider_usage_metric after saving it (the "
        "default). --no-load only saves the file, to inspect it first.",
    ),
    # The backslashes stop the help formatter from reading [aws] as a style tag and hiding it.
    config: Path = typer.Option(
        PROVIDER_CONFIG_PATH,
        "--config",
        dir_okay=False,
        help="Settings file with the \\[aws] profile and the \\[aws_usage] regions.",
    ),
) -> None:
    """Download one billing month of Amazon Bedrock usage metrics from CloudWatch.

    Reads hourly invocations and input and output token counts for every
    Bedrock model with metrics in the regions listed in the aws_usage section
    of config.toml, and saves
    CloudWatch's answers unchanged under data/raw/aws-cloudwatch/. Then it
    loads them into sunstone.provider_usage_metric, replacing the month's
    earlier rows. This is AWS's measured usage, available within minutes; the
    bill for the same usage arrives a day or two later.

    Exit codes: 0 success, 1 error, 2 no Bedrock metrics found.
    """
    billing_period = billing_period or current_billing_period()
    try:
        from sunstone.usage import aws_bedrock_metrics  # needs the optional 'aws' extra

        # DATA FLOW (usage, AWS): the AWS profile comes from [aws], the regions from
        # [aws_usage]; download_bedrock_usage lists the models, reads their hourly metrics
        # from CloudWatch and saves the answers under data/raw/aws-cloudwatch/.
        profile = load_aws_data_export_settings(config).profile
        regions = load_aws_usage_settings(config).regions
        settings = Settings.from_env()
        download = aws_bedrock_metrics.download_bedrock_usage(
            aws_bedrock_metrics.cloudwatch_clients(profile, regions),
            ProvenanceRun.start(settings.provenance_events_path),
            settings.raw_data_dir,
            billing_period,
            datetime.now(UTC),
            dry_run=dry_run,
        )
    except Exception as err:
        logger.exception("Downloading Amazon Bedrock usage metrics failed.")
        raise typer.Exit(code=1) from err

    if not download.queries:
        typer.echo(
            f"No Amazon Bedrock usage metrics in {', '.join(regions)} for billing period "
            f"{billing_period}."
        )
        raise typer.Exit(code=NOTHING_TO_DOWNLOAD_EXIT_CODE)
    if dry_run:
        typer.echo(
            f"Dry run: would read {len(download.queries)} metric(s) for billing period "
            f"{billing_period}, for these models:"
        )
        for region_id, model_id in sorted({(q.region_id, q.model_id) for q in download.queries}):
            typer.echo(f"  {region_id}  {model_id}")
        return
    typer.echo(
        f"Saved billing period {billing_period}: {download.json_path} "
        f"({download.data_point_count:,} hourly data points)"
    )
    if load:
        _load_usage_metrics_file(download.json_path, download.metadata_path, billing_period)
    else:
        typer.echo("Not loaded (--no-load). Run the download again without --no-load to load it.")


def _load_usage_metrics_file(path: Path, metadata_path: Path, billing_period: str) -> None:
    """Load one usage-metrics download into PostgreSQL and record its file_load event."""
    from sunstone import provider_usage

    try:
        source_system = json.loads(metadata_path.read_text(encoding="utf-8"))["SourceSystem"]
        provenance_run = ProvenanceRun.start(Settings.from_env().provenance_events_path)
        load_event = {
            "source_path": path,
            "destination_table": provider_usage.DESTINATION_TABLE,
            "source_system": source_system,
            "snapshot_key": billing_month_snapshot_key(billing_period),
            "dataset": provider_usage.DOMAIN,
            "focus_version": None,
            "billing_period": billing_period,
        }
        started = time.monotonic()
        try:
            with connection() as conn:
                count = provider_usage.ingest_provider_usage_metrics(conn, path, metadata_path)
        except Exception as err:
            record_file_load(
                provenance_run,
                **load_event,
                row_count=None,
                duration_seconds=time.monotonic() - started,
                error=err,
            )
            raise
        record_file_load(
            provenance_run,
            **load_event,
            row_count=count,
            duration_seconds=time.monotonic() - started,
        )
        typer.echo(
            f"Loaded {count:,} {provider_usage.row_period(source_system)} usage rows into "
            f"{provider_usage.DESTINATION_TABLE}, "
            f"replacing billing period {billing_period}'s earlier rows."
        )
    except Exception as exc:  # noqa: BLE001 - _fail() prints the traceback and exits 1
        _fail(exc)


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


@billing_sync_app.command("gcp")
def sync_gcp_billing_command(
    config: Path = typer.Option(
        GCP_CONFIG_PATH,
        "--config",
        exists=True,
        dir_okay=False,
    ),
    billing_period: str | None = typer.Option(
        None,
        "--billing-period",
        callback=_check_billing_period,
        metavar="YYYY-MM",
        help="The invoice billing month. Default: the current month (UTC).",
    ),
    output_dir: Path = typer.Option(LOCAL_DATA_DIR / "billing-audits", "--output-dir"),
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


@usage_sync_app.command("gcp")
def sync_gcp_usage_command(
    config: Path = typer.Option(
        GCP_CONFIG_PATH,
        "--config",
        exists=True,
        dir_okay=False,
    ),
    billing_period: str | None = typer.Option(
        None,
        "--billing-period",
        callback=_check_billing_period,
        metavar="YYYY-MM",
        help="The billing month of the provider export. Default: the current month (UTC). "
        "Telemetry, if requested, covers the same UTC calendar month.",
    ),
    telemetry: bool = typer.Option(
        False,
        "--telemetry",
        help="Also collect application evidence and Cloud Monitoring metrics.",
    ),
    usage_root: Path = typer.Option(
        LOCAL_DATA_DIR / "gcp-workloads",
        "--usage-root",
        help="Local application evidence, read only with --telemetry.",
    ),
    output_dir: Path = typer.Option(LOCAL_DATA_DIR / "usage-audits", "--output-dir"),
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
        period=billing_period,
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
    """Load a Sunstone-format labor CSV, such as data/sample/labor.csv."""
    _ingest(path, "labor")


@app.command("validate")
def validate_command(
    target: str = typer.Argument(..., help="CSV file path or one of: usage, cost, labor."),
    domain: str | None = typer.Option(
        None, "--domain", "-d", help="Required when filename does not identify the domain."
    ),
) -> None:
    """Check a Sunstone-format CSV file, or the rows already in PostgreSQL for a domain."""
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
    """Show whether the FinOps Foundation's focus-converter is installed, and where."""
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
    """Convert a provider's native billing export to FOCUS with the official focus-converter."""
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
