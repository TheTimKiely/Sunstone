"""Ask an AI model a question about Sunstone's data, and accept its answer only when it obeys
the finding ontology (finding_ontology.py).

`sunstone finding ask <request.toml>` runs it. A finding request is a TOML file with a question
and the SQL queries that answer it (docs/examples/finding_request_cheaper_model.toml). Here:

1. The request's queries run as the read-only role (read_only_query.py, the same guards as
   the MCP server's run_read_only_query). The model never writes or runs SQL itself.
2. The question, each query's SQL and rows, and the notes on the tables each query read go to
   the Claude API with the ontology's JSON Schema. Structured outputs make the answer that
   shape.
3. The answer is checked twice: the ontology's rules (validators), then that every observed
   number appears in the results of the query it names, so no number is invented.
4. Any problem goes back to the model to fix, up to MAXIMUM_ATTEMPTS times. A finding that
   still breaks a rule is refused, never returned. structured_answers.py does steps 2 to 4,
   for this and for contract_extraction.py.

Needs the optional dependency (pip install -e ".[ai]") and an Anthropic API key in the
ANTHROPIC_API_KEY environment variable, or in .env, which is not committed.
"""

from __future__ import annotations

import json
import logging
import tomllib
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from sunstone.answer_rules import SHOW_YOUR_WORK_RULES
from sunstone.config import Settings
from sunstone.finding_ontology import EvidenceClass, Finding
from sunstone.json_values import to_json_value
from sunstone.logging_setup import human_size
from sunstone.read_only_query import ReadOnlyQueryResult, run_read_only_query
from sunstone.structured_answers import DEFAULT_MODEL, ask_for_structured_answer

logger = logging.getLogger(__name__)

MAXIMUM_ANSWER_TOKENS = 8000

SYSTEM_PROMPT = f"""\
You answer questions from Sunstone's FinOps data: cloud billing in FOCUS format and a synthetic
example company's AI use. You cannot run SQL. Use only the query results in the request, and
read the notes on the tables each query read before drawing any conclusion: they say what
the data can and cannot show.

Every figure names the query it comes from (query_name). An observed figure's value must
appear in that query's results. A figure worked out from several values is calculated and
says how. An estimate is modeled and lists its assumptions. Money always carries its cost
type and currency; never add amounts in different currencies.

{SHOW_YOUR_WORK_RULES}"""


class NamedQuery(BaseModel):
    """One query in a finding request: a reviewed SQL query and what it is for."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    purpose: str
    sql: str


class FindingRequest(BaseModel):
    """A question and the queries that answer it, read from a TOML file."""

    question: str
    queries: list[NamedQuery] = Field(min_length=1)

    @model_validator(mode="after")
    def query_names_are_unique(self) -> FindingRequest:
        names = [query.name for query in self.queries]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"Query names must be unique; repeated: {', '.join(repeated)}")
        return self


def load_finding_request(request_path: Path) -> FindingRequest:
    """Read and check a finding request file."""
    request_text = request_path.read_text(encoding="utf-8-sig")  # accepts a Windows BOM
    request = FindingRequest.model_validate(tomllib.loads(request_text))
    logger.info(
        "Read the finding request %s (%d queries, %s): %s",
        request_path,
        len(request.queries),
        human_size(len(request_text.encode("utf-8"))),
        request.question,
    )
    return request


def run_request_queries(
    request: FindingRequest, database_url: str
) -> dict[str, ReadOnlyQueryResult]:
    """Run each of the request's queries as the read-only role, in the request's order."""
    results = {}
    for query in request.queries:
        result = run_read_only_query(database_url, query.sql)
        logger.info(
            "Query %s: from %s to the finding request, %d rows%s, in %.2f seconds.",
            query.name,
            ", ".join(result.source_tables) or "no tables",
            len(result.rows),
            " (more rows matched and were left out)" if result.was_truncated else "",
            result.duration_seconds,
        )
        results[query.name] = result
    return results


def evidence_message(request: FindingRequest, results: dict[str, ReadOnlyQueryResult]) -> str:
    """The question and every query's SQL, rows and table notes, as the model will read them."""
    evidence = [
        {
            "query_name": query.name,
            "purpose": query.purpose,
            "sql": query.sql,
            "columns": results[query.name].columns,
            "rows": to_json_value(
                [
                    [row[column] for column in results[query.name].columns]
                    for row in results[query.name].rows
                ]
            ),
            "row_count": len(results[query.name].rows),
            "was_truncated": results[query.name].was_truncated,
            "notes_on_tables_read": results[query.name].table_descriptions,
        }
        for query in request.queries
    ]
    return f"Question: {request.question}\n\nQuery results:\n{json.dumps(evidence, indent=2)}"


def numbers_not_in_the_results(
    finding: Finding, results: dict[str, ReadOnlyQueryResult]
) -> list[str]:
    """Problems with where the finding's numbers come from: a query name the request does not
    have, an observed value that is not in its query's results, or a comparison's group size
    that is not in them. Calculated and modeled values are checked by their rules instead."""
    problems = []
    for figure in finding.figures:
        if figure.query_name not in results:
            problems.append(
                f"Figure {figure.label!r} names query {figure.query_name!r}, "
                f"which the request does not have; use one of {sorted(results)}"
            )
        elif figure.evidence is EvidenceClass.OBSERVED and not appears_in(
            figure.value, results[figure.query_name]
        ):
            problems.append(
                f"Figure {figure.label!r} is observed, but {figure.value} is not in the results "
                f"of {figure.query_name}: use a value from them, or mark it calculated and say how"
            )
    for comparison in finding.comparisons:
        if comparison.query_name not in results:
            problems.append(
                f"Comparison of {comparison.measure!r} names query "
                f"{comparison.query_name!r}, which the request does not have"
            )
            continue
        for group, records in (
            (comparison.first_group, comparison.first_group_records),
            (comparison.second_group, comparison.second_group_records),
        ):
            if not appears_in(Decimal(records), results[comparison.query_name]):
                problems.append(
                    f"Comparison of {comparison.measure!r}: {records} records for {group!r} is "
                    f"not in the results of {comparison.query_name}"
                )
    return problems


def appears_in(value: Decimal, result: ReadOnlyQueryResult) -> bool:
    """Whether a number is in a query's results, allowing it to be rounded to the places shown
    (12.3 matches 12.3456). Text and other values are skipped."""
    places = Decimal(1).scaleb(value.as_tuple().exponent)
    for row in result.rows:
        for cell in row.values():
            if isinstance(cell, bool) or not isinstance(cell, int | float | Decimal):
                continue
            number = Decimal(str(cell))
            try:
                if number == value or number.quantize(places, rounding=ROUND_HALF_UP) == value:
                    return True
            except InvalidOperation:  # too many digits to round to these places
                continue
    return False


def ask_for_finding(
    request: FindingRequest,
    settings: Settings,
    claude_client: Any | None = None,
    model: str = DEFAULT_MODEL,
) -> Finding:
    """Answer a finding request with a Finding that obeys the ontology, or raise
    AnswerRefusedError.

    claude_client is an anthropic.Anthropic client; tests pass a stand-in.
    """
    if not settings.mcp_database_url:
        raise RuntimeError(
            "SUNSTONE_MCP_DATABASE_URL is not set. A finding request's queries run as the "
            "read-only role; docs/MCP_SERVER.md shows how to create it."
        )
    results = run_request_queries(request, settings.mcp_database_url)
    reply = ask_for_structured_answer(
        Finding,
        system_prompt=SYSTEM_PROMPT,
        request_text=evidence_message(request, results),
        request_name="the question and query results",
        answer_name="finding",
        check_answer=lambda finding: numbers_not_in_the_results(finding, results),
        maximum_answer_tokens=MAXIMUM_ANSWER_TOKENS,
        claude_client=claude_client,
        model=model,
    )
    finding = reply.answer
    logger.info(
        "The finding has %d figures and %d comparisons; data can answer: %s; confidence: %s.",
        len(finding.figures),
        len(finding.comparisons),
        finding.data_can_answer,
        finding.confidence,
    )
    return finding
