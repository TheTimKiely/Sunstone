"""What each HTTP MCP call returned, kept beside the server's log.

The log says what a call did (adapters/mcp_http_server.CallLog); this file keeps what it sent
back: logs/sunstone_mcp_http.results.jsonl, one JSON line for each tool call, prompt or
resource read that succeeded. A failed call's error is in the log. Each line:

    {"time": "2026-12-16T22:53:19.665Z", "request_id": "4ee62b8c", "kind": "Tool",
     "name": "summarize_spend", "returned": {...}}

returned is the result exactly as the MCP message to the client carries it, with the
protocol's field names: for a tool, content (the JSON text the model reads) and
structuredContent; for a prompt, its messages; for a resource, its contents. The request ID
is the one on the call's log lines, so a result is found from its call.

The file rotates like the log, at about 5 MB, keeping five older files. It holds the answers
as the client got them, billing figures included, which is why it is apart from the log
(which never holds them) and stays in logs/, outside git. [logging] keep_results = false in
mcp_server.toml turns it off.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from sunstone.logging_setup import LOG_FILE_BACKUP_COUNT, MAXIMUM_LOG_FILE_BYTES, human_size
from sunstone.mcp_call_history import log_files

logger = logging.getLogger(__name__)

MCP_HTTP_RESULTS_FILE_NAME = "sunstone_mcp_http.results.jsonl"


@dataclass(frozen=True)
class KeptResult:
    """What one call returned, as kept in the results file."""

    request_id: str
    kind: str  # Tool, Prompt or Resource
    name: str  # the tool or prompt name, or the resource's URI
    kept_at: datetime
    returned: dict[str, Any]  # as the MCP message to the client carries it
    size_bytes: int  # of its line in the file

    @property
    def texts(self) -> list[str]:
        """The text the client got, block by block: a tool's content, a prompt's messages, a
        resource's contents. For a Sunstone tool, one block: the answer as JSON."""
        if self.kind == "Prompt":
            blocks = [message.get("content", {}) for message in self.returned.get("messages", [])]
        elif self.kind == "Resource":
            blocks = self.returned.get("contents", [])
        else:
            blocks = self.returned.get("content", [])
        return [block["text"] for block in blocks if isinstance(block.get("text"), str)]


class CallResultsFile:
    """The results file the server writes: one JSON line per call, rotated like the log.

    Writes go through a logging handler, which takes a lock for each line and rotates the
    file, so calls running at the same time never interleave their lines. The file is
    created with its first line."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._handler = RotatingFileHandler(
            path,
            maxBytes=MAXIMUM_LOG_FILE_BYTES,
            backupCount=LOG_FILE_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))

    def keep(self, request_id: str, kind: str, name: str, returned: Mapping[str, Any]) -> int:
        """Adds what the call returned; gives the size of its line in bytes."""
        now = datetime.now(UTC).isoformat(timespec="milliseconds")
        line = json.dumps(
            {
                "time": now.replace("+00:00", "Z"),
                "request_id": request_id,
                "kind": kind,
                "name": name,
                "returned": returned,
            },
            ensure_ascii=False,
        )
        # A record with no args: the handler writes the line as it is, % signs included.
        self._handler.handle(logging.makeLogRecord({"msg": line, "levelno": logging.INFO}))
        return len(line.encode("utf-8"))

    def close(self) -> None:
        self._handler.close()


def kept_results(log_dir: Path) -> dict[str, KeptResult]:
    """Every result kept in log_dir's results file and its rotated copies, by request ID.
    Empty when there is no results file. A line that is not JSON, such as one still being
    written, is skipped with a warning."""
    files = log_files(log_dir, MCP_HTTP_RESULTS_FILE_NAME)
    results: dict[str, KeptResult] = {}
    size_bytes = 0
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        size_bytes += len(text.encode("utf-8"))
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                kept = json.loads(line)
            except json.JSONDecodeError as err:
                logger.warning("Skipped line %d of %s: not JSON (%s).", number, path, err)
                continue
            results[kept["request_id"]] = KeptResult(
                request_id=kept["request_id"],
                kind=kept["kind"],
                name=kept["name"],
                kept_at=datetime.fromisoformat(kept["time"]),
                returned=kept["returned"],
                size_bytes=len(line.encode("utf-8")),
            )
    if files:
        logger.info(
            "Read %d kept results (%s) from %d file%s in %s.",
            len(results),
            human_size(size_bytes),
            len(files),
            "" if len(files) == 1 else "s",
            log_dir,
        )
    return results
