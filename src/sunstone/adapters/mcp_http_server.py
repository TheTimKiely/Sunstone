"""Sunstone's MCP server over Streamable HTTP, at /mcp: a thin FastMCP adapter.

Each tool passes its inputs to a service in sunstone.services and returns the service's
result envelope as it is. The services hold the rules; this module holds only the MCP
surface: tool names, input schemas, descriptions, resources, the prompt and error handling.

Every tool is read-only. Errors in what the caller asked for (InputNotUnderstoodError) reach the
client with their own message, which says what was wrong and gives an example. Any other
error is logged here with its full traceback, and the client gets a short message saying
where to look. FastMCP's mask_error_details stays off, as the build brief asks during
development.

Run it with `sunstone mcp serve-http` (with --reload while developing), or serve create_app()
with any ASGI server. app_for_serve_http() is what serve-http serves: the app with its logging
and tracing set up.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, ParamSpec, TypeVar

from fastmcp import FastMCP
from fastmcp.exceptions import FastMCPError, PromptError, ToolError
from fastmcp.prompts import PromptResult
from fastmcp.resources import ResourceResult
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import sunstone
from sunstone import tracing
from sunstone.config import INSTALL_ROOT, title_for_install
from sunstone.data_access.sunstone_data import SunstoneData
from sunstone.local_time import configured_zone
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    ClefFormatter,
    configure_logging_for_mcp_server,
    human_size,
    log_call_fields,
    log_request_id,
    mcp_server_keeps_results,
    mcp_server_log_format,
)
from sunstone.mcp_call_results import MCP_HTTP_RESULTS_FILE_NAME, CallResultsFile
from sunstone.metric_core.holdout_comparison import PieceOfWorkMeasure
from sunstone.metric_core.metric_catalog import MetricDefinition
from sunstone.metric_core.results import CostBasis, SunstoneResult
from sunstone.metric_core.spend import Granularity, SpendScope
from sunstone.services import (
    data_trust,
    fixed_answers,
    getting_started,
    reference_documents,
    spend,
    value,
)
from sunstone.services.everyday_names import NameChoice
from sunstone.services.getting_started import SERVER_INSTRUCTIONS, GettingStarted
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.periods import PERIOD_EXAMPLES
from sunstone.tracing import label_current_step

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider

logger = logging.getLogger(__name__)

SERVER_NAME = "Sunstone"
MCP_PATH = "/mcp"
LOG_FILE_HINT = f"logs/{MCP_HTTP_LOG_FILE_NAME} on the Sunstone server"
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)

# "model" is listed so the reason it is not available reaches the user; the service refuses it.
SpendGroupBy = Literal["provider", "service", "model", "division", "project", "use_case"]

PERIOD_HELP = (
    f"Plain words or dates. Examples: {PERIOD_EXAMPLES}. Empty means the default. "
    "Words count from today's local date; charges belong to the UTC day they are billed for."
)
# Every tool takes the user's question. The tools never pass it on: CallLog logs it, so the
# calls made for one question can be found together, and the answer never depends on it.
QuestionInput = Annotated[
    str | None,
    Field(
        description="The user's question, word for word. Pass the same text on every call "
        "made to answer it. It only groups the calls in Sunstone's log; it does not change "
        "the answer."
    ),
]
QUESTION_ID_LENGTH = 8
NO_CLIENT_NAME = "an unnamed client"
WORD_MAPPINGS = (
    '"ROI", "is it worth it" and "payback" are value creation questions (quantify_value). '
    '"Are the savings real" and "did it hit the budget" are value capture questions '
    "(compare_value_created_to_captured). A team is a division. If a word could mean two "
    "things, ask the user one short question. After answering, offer the result's next_steps."
)

Params = ParamSpec("Params")
ResultT = TypeVar("ResultT")


def answered_or_explained(
    service: Callable[Params, ResultT],
    error_type: type[FastMCPError] = ToolError,
) -> Callable[Params, ResultT]:
    """Calls a service and turns its errors into error_type (ToolError for tools, PromptError
    for prompts): an InputNotUnderstoodError keeps its message; anything else is logged with
    its traceback and reported briefly."""

    @functools.wraps(service)
    def call(*args: Params.args, **kwargs: Params.kwargs) -> ResultT:
        try:
            return service(*args, **kwargs)
        except InputNotUnderstoodError as err:
            raise error_type(str(err)) from err
        except Exception as err:
            logger.exception("Sunstone %s failed.", service.__name__)
            raise error_type(
                f"Sunstone could not answer because of an unexpected {type(err).__name__}. "
                f"The full error is in {LOG_FILE_HINT}. Try again, or call "
                "check_data_freshness to see whether the data is reachable."
            ) from err

    return call


class CallLog(Middleware):
    """Logs a start line and an end line for every tool call, prompt and resource read, and
    gives the call a new request ID that every log line it causes carries (logging_setup).
    One search for the ID then shows the call's lines in order, even when calls overlap.

    The line after the start line says where the call came from: its MCP session, the
    client's name and version, and the question it serves (CallOrigin).

    Given a results file, it also keeps what each call that succeeds returned, as the client
    receives it (mcp_call_results); the log then says where it went and its size, never what
    it holds."""

    def __init__(self, results: CallResultsFile | None = None) -> None:
        super().__init__()
        self.results = results

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        message = context.message
        return await logged_call(
            "Tool",
            message.name,
            message.arguments,
            call_next(context),
            origin_of(context),
            self.results,
        )

    async def on_get_prompt(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        message = context.message
        return await logged_call(
            "Prompt",
            message.name,
            message.arguments,
            call_next(context),
            origin_of(context),
            self.results,
        )

    async def on_read_resource(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        return await logged_call(
            "Resource",
            str(context.message.uri),
            None,
            call_next(context),
            origin_of(context),
            self.results,
        )


@dataclass(frozen=True)
class CallOrigin:
    """Where a call came from: its MCP session and the client's name and version, each None
    when the connection does not give it.

    With the protocol version Claude Code uses (2025-11-25) the session lasts as long as the
    connection. On 2026-07-28 connections every request is a session of its own."""

    session_id: str | None = None
    client: str | None = None


def origin_of(context: MiddlewareContext[Any]) -> CallOrigin:
    """The session and client of the request in context, as far as FastMCP knows them."""
    fastmcp_context = context.fastmcp_context
    if fastmcp_context is None:
        return CallOrigin()
    try:
        session_id = fastmcp_context.session_id
    except RuntimeError:  # no session yet, as FastMCP raises before the handshake
        session_id = None
    try:
        client_params = fastmcp_context.session.client_params
    except RuntimeError:
        client_params = None
    client_info = client_params.client_info if client_params is not None else None
    client = f"{client_info.name} {client_info.version}" if client_info is not None else None
    return CallOrigin(session_id=session_id or None, client=client)


def question_id_for(question: str) -> str:
    """The question's ID: the first 8 hex characters of SHA-256 over its words, with runs of
    spaces and line breaks made one space.

    The words alone decide it, not the session: on newer MCP connections every request is a
    session of its own, so the calls for one question would otherwise each get a new ID. A
    search for the ID finds every call made for those words."""
    words = " ".join(question.split())
    return hashlib.sha256(words.encode("utf-8")).hexdigest()[:QUESTION_ID_LENGTH]


def _question_in(arguments: Mapping[str, Any] | None) -> str | None:
    """The call's question argument, its words separated by single spaces; None if absent."""
    question = (arguments or {}).get("question")
    if not isinstance(question, str) or not question.strip():
        return None
    return " ".join(question.split())


async def logged_call(
    kind: str,
    name: str,
    arguments: Mapping[str, Any] | None,
    call: Awaitable[Any],
    origin: CallOrigin | None = None,
    results: CallResultsFile | None = None,
) -> Any:
    """Awaits call under a new request ID, logging when it starts, where it came from (the
    session, client and question) and how it ended. With a results file, what a call that
    succeeds returned goes there (keep_result)."""
    request_id = secrets.token_hex(4)
    origin = origin or CallOrigin()
    question = _question_in(arguments)
    question_id = question_id_for(question) if question else None
    with (
        log_request_id(request_id),
        log_call_fields(QuestionId=question_id, SessionId=origin.session_id),
    ):
        # On FastMCP's span for this request, so a trace leads to the log, and back.
        label_current_step("sunstone.request_id", request_id)
        if question is not None and question_id is not None:
            label_current_step("sunstone.question_id", question_id)
            label_current_step("sunstone.question", question)
        if origin.client is not None:
            label_current_step("sunstone.client", origin.client)
        inputs = ", ".join(
            f"{key}={value!r}" for key, value in (arguments or {}).items() if key != "question"
        )
        logger.info("%s %s started%s", kind, name, f": {inputs}" if inputs else ".")
        logger.info(
            "Asked in session %s by %s, %s",
            origin.session_id or "(none)",
            origin.client or NO_CLIENT_NAME,
            f"for question {question_id}: {question}" if question else "with no question given.",
        )
        started = time.perf_counter()
        try:
            result = await call
        except Exception as err:
            logger.warning(
                "%s %s failed after %.2f seconds: %s: %s",
                kind,
                name,
                time.perf_counter() - started,
                type(err).__name__,
                err,
            )
            raise
        seconds = time.perf_counter() - started
        if results is not None:
            keep_result(results, request_id, kind, name, result)
        logger.info("%s %s finished in %.2f seconds.", kind, name, seconds)
        return result


def keep_result(
    results: CallResultsFile, request_id: str, kind: str, name: str, result: Any
) -> None:
    """Adds what the call returned to the results file, as the client receives it, and logs
    where it went and its size. name is the resource's URI for a resource read."""
    returned = as_sent_to_client(result, name)
    if returned is None:
        logger.warning(
            "Did not keep what %s %s returned: FastMCP gave a %s, which Sunstone does not "
            "know how to record.",
            kind,
            name,
            type(result).__name__,
        )
        return
    size_bytes = results.keep(request_id, kind, name, returned)
    logger.info("Kept what it returned (%s) in %s.", human_size(size_bytes), results.path.name)


def as_sent_to_client(result: Any, resource_uri: str) -> dict[str, Any] | None:
    """A call's result as the MCP message to the client carries it: JSON, with the protocol's
    field names (structuredContent, mimeType). FastMCP converts it the same way to send it.
    None for a result type other than a tool's, a prompt's or a resource's."""
    if isinstance(result, ToolResult):
        sent: Any = _as_call_tool_result(result.to_mcp_result())
    elif isinstance(result, PromptResult):
        sent = result.to_mcp_prompt_result()
    elif isinstance(result, ResourceResult):
        sent = result.to_mcp_result(resource_uri)
    else:
        return None
    return sent.model_dump(mode="json", by_alias=True, exclude_none=True)


def _as_call_tool_result(converted: Any) -> CallToolResult:
    """ToolResult.to_mcp_result() gives a CallToolResult, a (content, structured content)
    pair, or a list of content; FastMCP's wire handler makes each a CallToolResult so."""
    if isinstance(converted, CallToolResult):
        return converted
    if isinstance(converted, tuple):
        content, structured_content = converted
        return CallToolResult(content=content, structured_content=structured_content)
    return CallToolResult(content=converted)


def server_instructions(install_name: str | None) -> str:
    """What the model is told when it connects: first, for a named install, whose data this
    server holds, since one client can connect to several installs."""
    if not install_name:
        return SERVER_INSTRUCTIONS
    return (
        f"This Sunstone install holds one company's data: {install_name}.\n{SERVER_INSTRUCTIONS}"
    )


def create_server(
    data: SunstoneData,
    results: CallResultsFile | None = None,
    install_name: str | None = None,
) -> FastMCP:
    """The MCP server, reading Sunstone's data through data. With results, it keeps what each
    call returned there (CallLog). With install_name, its name and instructions name the
    company."""
    server = FastMCP(
        title_for_install(SERVER_NAME, install_name),
        instructions=server_instructions(install_name),
        mask_error_details=False,
    )
    server.add_middleware(CallLog(results))

    # ----------------------------------------------------------------------------------------
    # Guiding the user
    # ----------------------------------------------------------------------------------------
    @server.tool(
        annotations=READ_ONLY,
        description="What Sunstone can help with: four paths (Investigate spend, Value "
        "creation, Value capture, Decide), each with example questions and the tools that "
        "answer them. Call it when the user's goal is unclear, then offer the paths. Given a "
        "goal in the user's words, it puts the best-matching path first. " + WORD_MAPPINGS,
    )
    def get_started(
        goal: Annotated[
            str | None,
            Field(description="The user's goal in their own words, if they gave one."),
        ] = None,
        question: QuestionInput = None,
    ) -> SunstoneResult[GettingStarted]:
        return answered_or_explained(getting_started.get_started)(goal)

    # ----------------------------------------------------------------------------------------
    # Investigate spend
    # ----------------------------------------------------------------------------------------
    @server.tool(
        annotations=READ_ONLY,
        description="What did we spend, and where: spend for a period grouped by provider, "
        "service, team (division), project or use case, with each group's share and the "
        "change against the previous period of the same length. Untagged spend is its own "
        "row. Amounts are exact decimal text in the billing currency. Defaults: the last "
        "full month, by provider, EffectiveCost, AI services only. "
        "Cost basis: EffectiveCost (after discounts, commitments spread over their term; for "
        "trends), BilledCost (what the invoice shows; for reconciling), ListCost (public "
        "price), ContractedCost (negotiated price). Scope: ai (AI seats and model usage), "
        "ai_and_supporting_cloud (plus cloud services tagged to an AI use case), all_cloud "
        "(every charge). " + WORD_MAPPINGS,
    )
    def summarize_spend(
        period: Annotated[str | None, Field(description=PERIOD_HELP)] = None,
        group_by: Annotated[
            SpendGroupBy,
            Field(
                description="provider, service, division (team), project or use_case. "
                "model is not available: providers bill AI per service."
            ),
        ] = "provider",
        cost_basis: CostBasis = CostBasis.EFFECTIVE_COST,
        scope: SpendScope = SpendScope.AI,
        question: QuestionInput = None,
    ) -> SunstoneResult[spend.SpendSummary]:
        return answered_or_explained(spend.summarize_spend)(
            period, group_by, cost_basis, scope, data=data
        )

    @server.tool(
        annotations=READ_ONLY,
        description="How is spend moving: one amount per day, week (ISO, from Monday) or "
        "month over a period, and the change against the previous period of the same "
        "length. A day, week or month with no charges loaded is shown as missing, not zero. "
        "Defaults: the last 6 full months, monthly, EffectiveCost, AI services only. Cost "
        "basis and scope mean the same as in summarize_spend. " + WORD_MAPPINGS,
    )
    def get_spend_trend(
        period: Annotated[str | None, Field(description=PERIOD_HELP)] = None,
        granularity: Granularity = Granularity.MONTH,
        cost_basis: CostBasis = CostBasis.EFFECTIVE_COST,
        scope: SpendScope = SpendScope.AI,
        question: QuestionInput = None,
    ) -> SunstoneResult[spend.SpendTrend]:
        return answered_or_explained(spend.get_spend_trend)(
            period, granularity, cost_basis, scope, data=data
        )

    # ----------------------------------------------------------------------------------------
    # Value creation and value capture (the example company, synthetic)
    # ----------------------------------------------------------------------------------------
    @server.tool(
        annotations=READ_ONLY,
        description="Is AI actually making a difference for one use case: a measure per "
        "piece of work with AI against the comparison group (holdout: the 20% of tasks done "
        "without AI in the same months), the lift (with minus without), its range over "
        "re-runs, how sure we are, and the sample sizes. Measures: hours_per_piece (hands-on "
        "hours), staff_cost_per_piece (USD), other_savings_per_piece (USD, such as payment "
        "errors caught). Use everyday names: 'support triage', 'code review'. A team name "
        "returns its use cases to choose from. Default period: the whole AI period. "
        + WORD_MAPPINGS,
    )
    def compare_to_holdout(
        use_case: Annotated[
            str,
            Field(description="The use case, in everyday words or its official name."),
        ],
        measure: PieceOfWorkMeasure = PieceOfWorkMeasure.HOURS,
        period: Annotated[str | None, Field(description=PERIOD_HELP)] = None,
        question: QuestionInput = None,
    ) -> SunstoneResult[value.HoldoutComparisonAnswer | NameChoice]:
        return answered_or_explained(value.compare_to_holdout)(
            use_case, measure, period, data=data
        )

    @server.tool(
        annotations=READ_ONLY,
        description="What the difference is worth in dollars (value created), per use case: "
        "hours saved, staff time saved, other savings, the total cost of AI, savings minus "
        "that cost, and the verdict (Pays for itself, Costs more than it saves, Too early to "
        "tell), each measured against the comparison group. This answers ROI, 'is it worth "
        "it' and payback. Filter by use_case or team (division), or leave both empty for "
        "every use case. Covers the whole AI period. " + WORD_MAPPINGS,
    )
    def quantify_value(
        use_case: Annotated[
            str | None, Field(description="A use case in everyday words; empty for all.")
        ] = None,
        team: Annotated[
            str | None,
            Field(description="A team (division) in everyday words, such as 'support'."),
        ] = None,
        period: Annotated[
            str | None,
            Field(description="Leave empty: the whole AI period ('since launch')."),
        ] = None,
        question: QuestionInput = None,
    ) -> SunstoneResult[value.ValueQuantified | NameChoice]:
        return answered_or_explained(value.quantify_value)(use_case, team, period, data=data)

    @server.tool(
        annotations=READ_ONLY,
        description="Did the improvement turn into money: per team (division), value created "
        "(staff time saved plus other savings) against value captured (overtime and "
        "contractor spend below the months before AI, plus planned hires not needed), the "
        "gap (created minus captured) and the capture rate (captured over created), with "
        "each use case's value created listed under its team and a plain sentence on where "
        "the chain stopped. Deal and renewal margin are shown beside it, never added. This "
        "answers 'are the savings real' and 'did it hit the budget'. Covers the whole AI "
        "period. " + WORD_MAPPINGS,
    )
    def compare_value_created_to_captured(
        team: Annotated[
            str | None,
            Field(description="A team (division) in everyday words; empty for every team."),
        ] = None,
        period: Annotated[
            str | None,
            Field(description="Leave empty: the whole AI period ('since launch')."),
        ] = None,
        question: QuestionInput = None,
    ) -> SunstoneResult[value.CreatedAgainstCaptured | NameChoice]:
        return answered_or_explained(value.compare_value_created_to_captured)(
            team, period, data=data
        )

    # ----------------------------------------------------------------------------------------
    # Trust: freshness, lineage, definitions and documents
    # ----------------------------------------------------------------------------------------
    @server.tool(
        annotations=READ_ONLY,
        description="How current is the data: when each kind of data was last loaded, the "
        "latest API calls, downloads and loads per provider from the provenance log, and "
        "whether each recent billing month is final (Invoiced) or provisional (Open or "
        "Awaiting invoice). Call it before relying on recent figures.",
    )
    def check_data_freshness(
        question: QuestionInput = None,
    ) -> SunstoneResult[data_trust.DataFreshness]:
        return answered_or_explained(data_trust.check_data_freshness)(data=data)

    @server.tool(
        annotations=READ_ONLY,
        description="Where did this number come from: given any result's result_id, the "
        "service and inputs behind it, whether data has changed since, the SQL queries it "
        "runs, the files loaded into those tables (with times, row counts and checksums), "
        "the API calls and downloads they came from, and each metric's formula.",
    )
    def trace_result(
        result_id: Annotated[
            str, Field(description="The result_id from any Sunstone result, unchanged.")
        ],
        question: QuestionInput = None,
    ) -> SunstoneResult[data_trust.ResultLineage]:
        return answered_or_explained(data_trust.trace_result)(result_id, data=data)

    @server.tool(
        annotations=READ_ONLY,
        description="What exactly a metric means: its plain meaning, formula, unit, cost "
        "basis, evidence grade, owner and version, from the metric catalog. Everyday words "
        "work: 'ROI', 'time saved', 'capture rate'. If they fit several metrics, the "
        "options come back to choose from.",
    )
    def get_metric_definition(
        name: Annotated[str, Field(description="The metric in everyday words or its name.")],
        question: QuestionInput = None,
    ) -> SunstoneResult[MetricDefinition | NameChoice]:
        return answered_or_explained(data_trust.get_metric_definition)(name)

    @server.tool(
        annotations=READ_ONLY,
        description="Any of Sunstone's reference documents by URI, for chat apps that only "
        "use tools: sunstone://metrics (the metric catalog), sunstone://metrics/<name> (one "
        "metric), sunstone://glossary (terms in plain English), sunstone://data-dictionary "
        "(the FOCUS columns used and Sunstone's custom columns).",
    )
    def get_reference_document(
        uri: Annotated[
            str, Field(description="Such as sunstone://glossary or sunstone://metrics/lift.")
        ],
        question: QuestionInput = None,
    ) -> SunstoneResult[data_trust.ReferenceDocumentText]:
        return answered_or_explained(data_trust.get_reference_document)(uri)

    # ----------------------------------------------------------------------------------------
    # Resources
    # ----------------------------------------------------------------------------------------
    @server.resource(
        reference_documents.METRICS_URI,
        name="metric_catalog",
        description="Every metric's plain meaning, formula, unit, owner and version.",
        mime_type=reference_documents.JSON,
    )
    def metrics() -> str:
        return reference_documents.metrics_document().text

    @server.resource(
        reference_documents.METRIC_URI_TEMPLATE,
        name="metric",
        description="One metric from the catalog, by its name, such as value_created.",
        mime_type=reference_documents.JSON,
    )
    def metric(name: str) -> str:
        try:
            return reference_documents.metric_document(name).text
        except InputNotUnderstoodError as err:
            raise ValueError(str(err)) from err

    @server.resource(
        reference_documents.GLOSSARY_URI,
        name="glossary",
        description="FinOps and AI value terms in plain English.",
        mime_type=reference_documents.MARKDOWN,
    )
    def glossary() -> str:
        return reference_documents.glossary_document().text

    @server.resource(
        reference_documents.DATA_DICTIONARY_URI,
        name="data_dictionary",
        description="The FOCUS 1.2 columns Sunstone uses, and its x_ custom columns.",
        mime_type=reference_documents.MARKDOWN,
    )
    def data_dictionary() -> str:
        return reference_documents.data_dictionary_document().text

    # ----------------------------------------------------------------------------------------
    # Prompts
    # ----------------------------------------------------------------------------------------
    @server.prompt(
        description="Walk through one month's AI spend in plain English for a non-technical "
        "reader, using summarize_spend and get_spend_trend."
    )
    def explain_my_ai_bill(
        month: Annotated[
            str,
            Field(description="The month, such as 'last month', 'November 2026' or '2026-11'."),
        ] = "last month",
        audience: Annotated[
            str,
            Field(description="Who will read it: executive, finance or team_lead."),
        ] = "executive",
    ) -> str:
        return explain_my_ai_bill_text(month, audience_named(audience))

    @server.prompt(
        description="Ask Sunstone a question in your own words. Sunstone matches it to the "
        "answers it gives and writes them itself, with every figure cited; when nothing "
        "matches, it lists the questions it answers."
    )
    def ask_sunstone(
        question: Annotated[str, Field(description="The question, in your own words.")],
    ) -> str:
        return answered_or_explained(fixed_answers.ask_sunstone_answer, PromptError)(
            question, data=data
        )

    @server.prompt(
        description="Last month's AI spend by provider (EffectiveCost, exact amounts), "
        "written by Sunstone itself."
    )
    def ai_spend_last_month(
        month: Annotated[
            str,
            Field(description="Another month instead, such as '2026-10' or 'October 2026'."),
        ] = "",
    ) -> str:
        return answered_or_explained(fixed_answers.ai_spend_answer, PromptError)(
            month or None, data=data
        )

    @server.prompt(
        description="Value created against value captured since AI started, by team, "
        "written by Sunstone itself."
    )
    def value_created_vs_captured(
        team: Annotated[
            str,
            Field(description="One team instead of all, such as 'help desk' or 'Sales'."),
        ] = "",
    ) -> str:
        return answered_or_explained(fixed_answers.value_created_vs_captured_answer, PromptError)(
            team or None, data=data
        )

    return server


AUDIENCE_READER = {
    "executive": "an executive",
    "finance": "someone in finance",
    "team_lead": "a team lead",
}
AUDIENCES = "executive, finance or team_lead"
AUDIENCE_FOCUS = {
    "executive": "Lead with the total and whether it is going up or down, in two sentences. "
    "Skip cost-column names unless asked; say 'after discounts' instead.",
    "finance": "Name the cost basis of every figure (EffectiveCost, BilledCost). Say which "
    "months are provisional, and give the BilledCost total for reconciling with invoices.",
    "team_lead": "Focus on your team's and your use cases' share: use group_by division and "
    "use_case, and point out Untagged spend that may belong to the team.",
}


def audience_named(words: str) -> str:
    """The audience the words name, however they are written ("Team Lead", "team-lead").

    Prompt inputs arrive as typed text, so an unknown audience is refused in plain words
    rather than with a validation error.
    """
    audience = "_".join(words.strip().lower().replace("-", " ").split())
    if audience not in AUDIENCE_READER:
        raise PromptError(
            f"Sunstone does not know the audience {words!r}. It writes for {AUDIENCES}. "
            "Prompt inputs are read in order, month first: for example "
            "'explain_my_ai_bill 2026-11 finance'."
        )
    return audience


def explain_my_ai_bill_text(month: str, audience: str) -> str:
    """The prompt's instructions for the model. audience is a key of AUDIENCE_READER."""
    focus = AUDIENCE_FOCUS[audience]
    reader = AUDIENCE_READER[audience]
    return f"""\
Explain our AI bill for {month} to {reader} who is not technical.

1. Call summarize_spend with period "{month}" and group_by "provider", then again with
   group_by "service" and with group_by "use_case".
2. Call get_spend_trend with granularity "month" for the six months up to and including
   {month}, to show whether spend is rising or falling.
3. Write the explanation in plain English, short sentences, no jargon:
   - What we spent on AI in {month} and how that compares with the month before.
   - Where the money went: the two or three biggest providers, services and use cases.
   - Anything unusual: a jump, a new service, or spend nobody has claimed (Untagged).
   - What is not final yet: repeat the result's caveats about provisional months.
4. {focus}
5. Every amount is in the result's currency; never round in a way that changes the story.
   Quote the cost basis the result names.
6. Follow every figure with the source line of the result it came from, as written.
7. End by offering two of the results' next_steps as questions the reader could ask next.
"""


def create_app(
    data: SunstoneData | None = None,
    results: CallResultsFile | None = None,
    install_name: str | None = None,
) -> Starlette:
    """The ASGI app serving the MCP server at /mcp. With no data given, it reads PostgreSQL
    (DATABASE_URL), every session read-only. With results, it keeps what each call returned."""
    if data is None:
        data = postgres_data()
    return create_server(data, results, install_name).http_app(path=MCP_PATH)


# --------------------------------------------------------------------------------------------
# Serving it: `sunstone mcp serve-http`, with or without --reload
# --------------------------------------------------------------------------------------------
# With --reload, uvicorn imports this factory in each new worker process it starts, so the
# worker sets up its own logging and tracing; without it, the CLI calls the factory itself.
APP_FACTORY = f"{__name__}:app_for_serve_http"
# What --reload watches: Sunstone's code and its settings files (*.py, and *.toml).
SOURCE_DIRECTORY = Path(sunstone.__file__).resolve().parent


@dataclass(frozen=True)
class ServeHttpSettings:
    """What `serve-http` reads before serving: where logs go, their format, where traces go
    (None when tracing is off), and whether it keeps what each call returned."""

    log_dir: Path
    log_format: str  # "text" or "json" (Seq's CLEF), from [logging] format
    tracing_endpoint: str | None  # from [tracing] endpoint
    keep_results: bool = True  # from [logging] keep_results
    install_name: str | None = None  # SUNSTONE_INSTALL_NAME, from the install's .env

    @property
    def log_file(self) -> Path:
        as_json = self.log_format == "json"
        return self.log_dir / (MCP_HTTP_CLEF_FILE_NAME if as_json else MCP_HTTP_LOG_FILE_NAME)

    @property
    def results_file(self) -> Path | None:
        """Where what each call returned is kept (mcp_call_results); None when it is not."""
        return self.log_dir / MCP_HTTP_RESULTS_FILE_NAME if self.keep_results else None


def serve_http_settings() -> ServeHttpSettings:
    """The settings from the environment (SUNSTONE_LOG_DIR, SUNSTONE_TIME_ZONE) and
    mcp_server.toml. A setting that is not valid raises ValueError, before anything is
    served."""
    from sunstone.config import Settings

    settings = Settings.from_env()
    configured_zone()  # raises for a name that is not a time zone
    return ServeHttpSettings(
        log_dir=settings.log_dir,
        log_format=mcp_server_log_format(),
        tracing_endpoint=tracing.tracing_endpoint(),
        keep_results=mcp_server_keeps_results(),
        install_name=settings.install_name,
    )


def app_for_serve_http() -> ASGIApp:
    """The app `serve-http` serves, with its logging and tracing set up.

    The log goes to its own file, with request IDs: text, or Seq's JSON (CLEF) when
    mcp_server.toml says so. It also records other libraries' warnings and errors (FastMCP,
    uvicorn, psycopg). Unless [logging] keep_results is false, what each call returned goes
    to the results file beside it (mcp_call_results). With a tracing endpoint, the app sends
    traces not yet sent as it shuts down: a --reload worker ends without Python's exit
    handlers, so that is the last chance.
    """
    settings = serve_http_settings()
    as_json = settings.log_format == "json"
    configure_logging_for_mcp_server(
        settings.log_dir,
        file_name=settings.log_file.name,
        log_format=MCP_HTTP_LOG_FORMAT,
        file_formatter=ClefFormatter() if as_json else None,
    )
    logger.info(
        "Serving the install in %s%s.",
        INSTALL_ROOT,
        f" ({settings.install_name})" if settings.install_name else "",
    )
    check_database_is_up_to_date()
    if settings.results_file is None:
        logger.info("Not keeping what calls return: [logging] keep_results is false.")
        results = None
    else:
        logger.info("Keeping what each call returns in %s.", settings.results_file)
        results = CallResultsFile(settings.results_file)
    app = create_app(results=results, install_name=settings.install_name)
    if settings.tracing_endpoint is None:
        return app
    return SendTracesOnShutdown(app, tracing.start_tracing(settings.tracing_endpoint))


class SendTracesOnShutdown:
    """Wraps an ASGI app: when the server shuts down, the tracer provider sends the traces it
    has not sent yet, before the server reports that it has shut down."""

    def __init__(self, app: ASGIApp, tracer_provider: TracerProvider) -> None:
        self.app = app
        self.tracer_provider = tracer_provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return

        async def send_after_traces(message: Message) -> None:
            if message["type"] in ("lifespan.shutdown.complete", "lifespan.shutdown.failed"):
                self.tracer_provider.shutdown()
            await send(message)

        await self.app(scope, receive, send_after_traces)


def check_database_is_up_to_date() -> None:
    """Log a warning at start-up naming any SQL files the database has not applied. A
    database that can't be reached is logged and does not stop the server: each call then
    reports the error itself, as before this check existed."""
    import psycopg

    from sunstone.db import check_for_pending_migrations

    try:
        check_for_pending_migrations()
    except psycopg.Error:
        logger.exception("Could not check which SQL files the database has applied.")


def postgres_data() -> SunstoneData:
    """Sunstone's PostgreSQL database from DATABASE_URL, read-only."""
    from sunstone.config import Settings
    from sunstone.data_access.read_only_database import describe_connection
    from sunstone.data_access.sunstone_data import PostgresSunstoneData

    database_url = Settings.from_env().require_database_url()
    return PostgresSunstoneData(database_url, describe_connection(database_url))
