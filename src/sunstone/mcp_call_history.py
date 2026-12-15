"""The HTTP MCP server's calls, read back from its log: logs/sunstone_mcp_http.log, or in
JSON mode logs/sunstone_mcp_http.clef (Seq's CLEF format).

The server gives each tool call, prompt or resource read a request ID and writes it on every
line the call causes, with a start line and an end line (adapters/mcp_http_server.CallLog).
This module groups those lines back into calls, finds a call by its request ID or by part of
a result ID (the ID Claude shows in a Sunstone source line), and lays them out for reading.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sunstone.logging_setup import (
    LOG_FILE_BACKUP_COUNT,
    LOG_TIME_FORMAT,
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FILE_NAME,
    NO_REQUEST_ID,
    SEQ_LEVELS,
    human_size,
)

logger = logging.getLogger(__name__)

# One record as MCP_HTTP_LOG_FORMAT writes it. A record's further lines (a traceback) do not
# start with a timestamp.
_RECORD = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (?P<level>[A-Z]+)\s+"
    r"(?:\[req=(?P<request_id>[^\]]+)\] )?(?P<source>\S+): (?P<message>.*)$"
)
_STARTED = re.compile(
    r"^(?P<kind>Tool|Prompt|Resource) (?P<name>\S+) started(?:: (?P<inputs>.*)|\.)$"
)
_FINISHED = re.compile(r"^(?:Tool|Prompt|Resource) \S+ finished in (?P<seconds>[\d.]+) seconds\.$")
_FAILED = re.compile(
    r"^(?:Tool|Prompt|Resource) \S+ failed after (?P<seconds>[\d.]+) seconds: (?P<error>.*)$",
    re.DOTALL,
)
_RESULT_ID = re.compile(r"as result (?P<result_id>\S+~\S+), in ")
# A result ID: the service name, its inputs in base64, the data version and a hash.
_LONG_RESULT_ID = re.compile(
    r"\b(?P<service>\w+)~[A-Za-z0-9_\-=]{8,}~[0-9a-f]+~(?P<hash>[0-9a-f]+)"
)
NO_END_LINE = "no end line"
INPUTS_SHOWN_IN_LIST = 60


class CallNotFoundError(LookupError):
    """No call in the log fits the request ID or result ID given."""


@dataclass(frozen=True)
class LogLine:
    time: datetime
    level: str
    request_id: str
    source: str  # the logger name and function, such as sunstone.services.x.logged
    message: str  # with any further lines (a traceback) after a newline


@dataclass
class McpCall:
    """One tool call, prompt or resource read, from its start line to its end line."""

    request_id: str
    started_at: datetime
    kind: str = "?"
    name: str = "?"
    inputs: str = ""
    outcome: str = NO_END_LINE  # "ok", "failed" or NO_END_LINE
    seconds: float | None = None
    error: str | None = None
    result_ids: list[str] = field(default_factory=list)
    lines: list[LogLine] = field(default_factory=list)


_LEVEL_NAMES = {seq_level: level for level, seq_level in SEQ_LEVELS.items()}


def log_files(log_dir: Path, file_name: str = MCP_HTTP_LOG_FILE_NAME) -> list[Path]:
    """The server's log and its rotated copies, oldest first (.5 is the oldest)."""
    current = log_dir / file_name
    rotated = [log_dir / f"{file_name}.{number}" for number in range(LOG_FILE_BACKUP_COUNT, 0, -1)]
    return [path for path in [*rotated, current] if path.exists()]


def read_log_lines(log_dir: Path, log_format: str = "text") -> list[LogLine]:
    """Every record in the server's log files, oldest first: the text log, or for
    log_format "json" the CLEF log. Raises FileNotFoundError when the server has not written
    that log in log_dir."""
    file_name = MCP_HTTP_CLEF_FILE_NAME if log_format == "json" else MCP_HTTP_LOG_FILE_NAME
    files = log_files(log_dir, file_name)
    if not files:
        raise FileNotFoundError(
            f"No {file_name} in {log_dir}: the HTTP MCP server writes it when it runs "
            "(sunstone mcp serve-http) with the log format set to "
            f"'{log_format}' in src/sunstone/config/mcp_server.toml."
        )
    lines: list[LogLine] = []
    size_bytes = 0
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        size_bytes += len(text.encode("utf-8"))
        if log_format == "json":
            lines += [_clef_line(raw, path) for raw in text.splitlines() if raw.strip()]
            continue
        for raw in text.splitlines():
            record = _RECORD.match(raw)
            if record:
                lines.append(
                    LogLine(
                        time=datetime.strptime(record["time"], LOG_TIME_FORMAT).replace(
                            tzinfo=UTC
                        ),
                        level=record["level"],
                        request_id=record["request_id"] or NO_REQUEST_ID,
                        source=record["source"],
                        message=record["message"],
                    )
                )
            elif lines and raw.strip():
                last = lines[-1]
                lines[-1] = LogLine(
                    last.time, last.level, last.request_id, last.source, f"{last.message}\n{raw}"
                )
    logger.info(
        "Read %d log records (%s) from %s.",
        len(lines),
        human_size(size_bytes),
        ", ".join(str(path) for path in files),
    )
    return lines


def _clef_line(raw: str, path: Path) -> LogLine:
    """One CLEF event (as ClefFormatter writes it) as a LogLine."""
    try:
        event = json.loads(raw)
        moment = datetime.fromisoformat(event["@t"].replace("Z", "+00:00"))
    except (json.JSONDecodeError, KeyError, ValueError) as err:
        raise ValueError(f"{path} has a line that is not a CLEF event: {raw[:80]!r}") from err
    message = event.get("@m", "")
    if "@x" in event:
        message += "\n" + event["@x"].rstrip("\n")
    level = event.get("@l", "Information")
    return LogLine(
        time=moment.replace(microsecond=0),
        level=_LEVEL_NAMES.get(level, level.upper()),
        request_id=event.get("RequestId", NO_REQUEST_ID),
        source=f"{event.get('SourceContext', '?')}.{event.get('Function', '?')}",
        message=message,
    )


def mcp_calls(lines: list[LogLine]) -> list[McpCall]:
    """The calls in the log, in the order they started. Lines outside any call are left out."""
    calls: dict[str, McpCall] = {}
    for line in lines:
        if line.request_id == NO_REQUEST_ID:
            continue
        call = calls.setdefault(line.request_id, McpCall(line.request_id, line.time))
        call.lines.append(line)
        if started := _STARTED.match(line.message):
            call.kind, call.name = started["kind"], started["name"]
            call.inputs = started["inputs"] or ""
            call.started_at = line.time
        elif finished := _FINISHED.match(line.message):
            call.outcome, call.seconds = "ok", float(finished["seconds"])
        elif failed := _FAILED.match(line.message):
            call.outcome, call.seconds = "failed", float(failed["seconds"])
            call.error = failed["error"]
        if result := _RESULT_ID.search(line.message):
            call.result_ids.append(result["result_id"])
    return list(calls.values())


def find_calls(calls: list[McpCall], key: str) -> list[McpCall]:
    """The call with request ID key, or else every call whose result ID contains key (copied
    from a Sunstone source line, whole or in part). Raises CallNotFoundError when none fits."""
    key = key.strip().rstrip(";.")
    by_request_id = [call for call in calls if call.request_id == key]
    if by_request_id:
        return by_request_id
    by_result_id = [call for call in calls if any(key in rid for rid in call.result_ids)]
    if by_result_id:
        return by_result_id
    raise CallNotFoundError(
        f"No call in the server's log has the request ID '{key}' or a result ID containing it. "
        "Run 'sunstone mcp calls' to list the recent calls."
    )


def short_result_ids(text: str) -> str:
    """Result IDs shortened to their service and hash: summarize_spend~...~b1b82ee26c1d."""
    return _LONG_RESULT_ID.sub(lambda found: f"{found['service']}~...~{found['hash']}", text)


def _outcome_text(call: McpCall) -> str:
    if call.outcome == "ok":
        return "ok"
    if call.outcome == "failed":
        return "FAILED"
    return NO_END_LINE


def _seconds_text(call: McpCall) -> str:
    return "" if call.seconds is None else f"{call.seconds:.2f} s"


def format_call_list(calls: list[McpCall]) -> str:
    """A header and one aligned line per call: when, request ID, what, outcome, time, inputs."""
    rows = [
        (
            f"{call.started_at:%Y-%m-%d %H:%M:%S}",
            call.request_id,
            f"{call.kind} {call.name}",
            _outcome_text(call),
            _seconds_text(call),
            call.inputs
            if len(call.inputs) <= INPUTS_SHOWN_IN_LIST
            else call.inputs[: INPUTS_SHOWN_IN_LIST - 3] + "...",
        )
        for call in calls
    ]
    header = ("Started (UTC)", "Request", "Call", "Outcome", "Time", "Inputs")
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(len(header) - 1)]
    return "\n".join(
        "  ".join(
            [*(cell.ljust(width) for cell, width in zip(row[:-1], widths, strict=True)), row[-1]]
        ).rstrip()
        for row in [header, *rows]
    )


def format_call(call: McpCall) -> str:
    """One call: what it was, how it ended, its result ID in full, then its log lines, each
    with its time, level and module, and result IDs shortened."""
    outcome = _outcome_text(call)
    if call.seconds is not None:
        outcome += f", in {call.seconds:.2f} seconds"
    if call.error:
        outcome += f": {call.error}"
    header = [
        f"{call.kind} {call.name}, request {call.request_id}",
        f"Inputs:   {call.inputs or '(none)'}",
        f"Started:  {call.started_at:%Y-%m-%d %H:%M:%S} UTC",
        f"Outcome:  {outcome}",
        *(f"Result:   {result_id}" for result_id in call.result_ids),
        "",
    ]
    module_width = max(len(line.source.rsplit(".", 2)[-2]) for line in call.lines)
    body = []
    for line in call.lines:
        module = line.source.rsplit(".", 2)[-2]  # the module, without the function
        first, *more = short_result_ids(line.message).split("\n")
        body.append(f"  {line.time:%H:%M:%S}  {line.level:<7}  {module:<{module_width}}  {first}")
        body += [f"      {extra}" for extra in more]  # a traceback keeps its own indents
    return "\n".join(header + body)
