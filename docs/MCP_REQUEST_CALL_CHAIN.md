# Who calls what: one MCP request, function by function

This answers five questions about Sunstone's HTTP MCP server, naming the file and function at
every step:

1. How does Claude know Sunstone exists, and that it answers AI spend questions?
2. How does the model choose a tool and its inputs?
3. What do FastMCP and the MCP library do on their own (discovery, negotiation, schemas)?
4. When a tool is called, which functions run, in what order, with what arguments?
5. What comes back, who formats it, and what does the model actually see?

The example is the question "What did we spend on AI last month, by service?", answered by
`summarize_spend`. For the layers and the logging and tracing around a call, see
[MCP_HTTP_REQUEST_FLOW.md](MCP_HTTP_REQUEST_FLOW.md).

Versions this was traced in: FastMCP 4.2.9, the `mcp` library 2.3.0, uvicorn 0.54.0. Paths
starting `fastmcp/` or `mcp/` are in `.venv/Lib/site-packages/`; every other path is in
`src/sunstone/`.

## The four parties

| Party | What it is | What it decides |
| --- | --- | --- |
| **The model** (Claude) | The language model. It never opens a connection or runs code. | Whether to use a tool, which one, and with what inputs. How to word the answer. |
| **The host** (Claude Code or the Claude desktop app) | The program the model runs in. It holds the MCP connections. | Which servers to connect to (from its settings). Whether the user must approve a call. What the model is shown. |
| **FastMCP and the `mcp` library** | Libraries inside Sunstone's server process. | Nothing about Sunstone. They speak the protocol: the handshake, listing tools, checking inputs, turning results into JSON. |
| **Sunstone's code** | The adapter, services, metric core and data access. | Everything about the answer. |

## 1. How Claude knows Sunstone exists

Nothing finds Sunstone automatically. The host is told about it in its settings, and
connects when a session starts.

**Where it is configured.** Claude Code keeps its MCP servers in `%USERPROFILE%\.claude.json`,
under the project `C:/code/FinOps/Sunstone`, in `mcpServers`. There are two entries today,
`sunstone` and `sunstone-http`, and both point at `http://127.0.0.1:8000/mcp`. So Claude Code
connects to the same server twice, and the model sees every Sunstone tool twice, under two
names (`mcp__sunstone__summarize_spend` and `mcp__sunstone-http__summarize_spend`).

**What happens when the host connects.**

```mermaid
sequenceDiagram
    autonumber
    participant H as Host<br/>(Claude Code)
    participant F as FastMCP + mcp library<br/>(inside Sunstone's process)
    participant S as Sunstone code

    Note over S: At start-up, serve-http (cli.py) calls<br/>app_for_serve_http, then create_app, then<br/>create_server (adapters/mcp_http_server.py).
    S->>F: FastMCP("Sunstone", instructions=SERVER_INSTRUCTIONS)
    S->>F: @server.tool on each tool function (10 tools),<br/>@server.resource (4), @server.prompt (4)
    Note over F: For each tool, FunctionTool.from_function reads the<br/>Python signature: ParsedFunction.from_function<br/>builds the input schema from the type hints<br/>and Field descriptions, and the output schema<br/>from the return type SunstoneResult[...].
    H->>F: Handshake: initialize (or server/discover on the<br/>newest protocol version), with the client's<br/>protocol versions and capabilities
    F-->>H: Server name "Sunstone", protocol version,<br/>capabilities (tools, resources, prompts),<br/>instructions = SERVER_INSTRUCTIONS
    H->>F: tools/list, resources/list, prompts/list
    F-->>H: For each tool: name, description,<br/>inputSchema, outputSchema, annotations<br/>(read-only, idempotent)
    Note over H: Gives the model the instructions and<br/>the tools, named mcp__(server)__(tool).
```

FastMCP answers every message in this diagram itself. Sunstone's only part is what it gave
at start-up: the instructions text and the decorated functions. No Sunstone function runs
during the handshake or `tools/list`.

**The negotiation.** The client proposes protocol versions, and the server picks one both
support. The `mcp` library supports both the older handshake (`initialize`, then an
`mcp-session-id` header on every request) and the newest version (`server/discover`, with the
protocol version sent on every request and no session). Which one Claude Code uses with
Sunstone has not been checked; the tools behave the same either way.

**What the model is shown.**

- **The server's instructions,** in its system prompt under "MCP Server Instructions":
  "Sunstone answers questions about AI spend and AI value…", plus when to call `get_started`,
  and that every figure must be followed by its source line. The text is
  `SERVER_INSTRUCTIONS` in `services/getting_started.py`.
- **Each tool's name, description and input schema.** A description is the `description=`
  text in its `@server.tool(...)` in `adapters/mcp_http_server.py`. Most end with
  `WORD_MAPPINGS`, for example "ROI ... are value creation questions (quantify_value)".
- **When the host has many tools,** Claude Code may at first show the model only the tool
  names, and load a tool's full description and schema when the model asks for it. That
  happened in the session that wrote this document.

## 2. How the model chooses a tool

There is no routing code. The model reads the user's question, the server instructions and
the tool descriptions, and picks a tool the way it picks any next step: by judgment.

```mermaid
flowchart TD
    Q["User: What did we spend on AI<br/>last month, by service?"] --> Fit{"Do the server instructions<br/>or a tool description fit?"}
    Fit -- "No: another source fits better" --> Other["The model answers some other way.<br/>Sunstone is never called."]
    Fit -- "Yes: 'Sunstone answers questions<br/>about AI spend'" --> Clear{"Is the goal clear?"}
    Clear -- "No" --> GS["Calls get_started(goal=...)<br/>and offers the four paths"]
    Clear -- "Yes" --> Pick["Picks summarize_spend: its description says<br/>'What did we spend, and where ... grouped by<br/>provider, service, team ...'"]
    Pick --> Inputs["Fills the inputs from the input schema:<br/>period = 'last month'<br/>group_by = 'service' (one of the listed values)<br/>cost_basis and scope left out, so defaults apply"]
    Inputs --> Approve{"Host: does the user<br/>have to approve it?"}
    Approve -- "Yes, and declined" --> Stop["Not sent"]
    Approve -- "Allowed" --> Send["Host sends tools/call"]
```

The schema does two jobs. It tells the model what it may send (for example, `group_by` must
be one of `provider`, `service`, `model`, `division`, `project`, `use_case`), and FastMCP
checks the call against it when it arrives (section 4, step 9).

## 3. What the host sends

One HTTP request:

```text
POST http://127.0.0.1:8000/mcp
Content-Type: application/json
Accept: application/json, text/event-stream
mcp-session-id: ...            (older protocol only)

{"jsonrpc": "2.0", "id": 7, "method": "tools/call",
 "params": {"name": "summarize_spend",
            "arguments": {"period": "last month", "group_by": "service"}}}
```

The name has no `mcp__sunstone-http__` prefix: the host adds that for the model and takes it
off again.

## 4. The call chain, function by function

```mermaid
sequenceDiagram
    participant H as Host
    participant UV as uvicorn
    participant FM as FastMCP + mcp library
    participant AD as adapters/<br/>mcp_http_server.py
    participant SV as services/
    participant DA as data_access/
    participant PG as PostgreSQL
    participant MC as metric_core/

    H->>UV: HTTP POST /mcp (JSON-RPC tools/call)
    UV->>AD: SendTracesOnShutdown.__call__(scope, receive, send)<br/>passes any non-lifespan request straight on
    AD->>FM: Starlette app from create_app()<br/>routes /mcp to StreamableHTTPASGIApp
    Note over FM: StreamableHTTPSessionManager.handle_request<br/>parses the JSON-RPC message and finds the session.<br/>FastMCPServerMiddleware opens the trace span.
    FM->>FM: MCPOperationsMixin._on_call_tool(ctx, params)<br/>then FastMCP.call_tool("summarize_spend", arguments)
    FM->>AD: CallLog.on_call_tool(context, call_next)
    AD->>AD: logged_call("Tool", "summarize_spend",<br/>arguments, call_next(context), origin_of(context))<br/>new request ID, logs "started" and "Asked in session"
    AD->>FM: await call_next(context)
    FM->>FM: FastMCP.call_tool(..., run_middleware=False)<br/>get_tool("summarize_spend"), FunctionTool.run(arguments)
    Note over FM: Pydantic checks the arguments against the<br/>signature and fills the defaults. Then the function<br/>runs in a worker thread (it is not async).
    FM->>AD: summarize_spend(period="last month", group_by="service",<br/>cost_basis=EffectiveCost, scope=ai)<br/>(the function inside create_server)
    AD->>SV: answered_or_explained(spend.summarize_spend)<br/>(period, group_by, cost_basis, scope, data=data)
    Note over SV: logged_service_call's wrapper "logged"<br/>(services/service_call_log.py) opens the<br/>service span and recording_source_reads().
    SV->>SV: spend.summarize_spend (services/spend.py):<br/>choose_option x3 (services/input_errors.py)<br/>resolve_period, last_full_month (services/periods.py)
    SV->>DA: data.snapshot()  (PostgresSunstoneData)
    DA->>PG: read_only_connection, then read_frame x2:<br/>data loads, provenance totals
    PG-->>DA: rows
    DA-->>SV: DataSnapshot (version, last load per kind)
    SV->>DA: data.charges(), data.group_names()
    DA->>PG: read_frame (charges are cached for 5 minutes<br/>while the snapshot is unchanged)
    PG-->>DA: rows, numeric as Decimal
    DA-->>SV: pandas DataFrames
    SV->>MC: metric_core/spend.py: charges_in_scope, charges_in_range,<br/>require_one_currency, spend_by_group, total_of,<br/>change_against_previous_period
    MC-->>SV: Decimal amounts, shares, change
    SV->>DA: data.billing_months() for the caveats
    DA-->>SV: billing months and their status
    SV->>SV: result_of (services/result_envelope.py):<br/>result_id_for (services/result_ids.py),<br/>source_line (metric_core/results.py),<br/>next_steps_for (services/next_steps.py)
    SV-->>AD: SunstoneResult[SpendSummary] (a pydantic object)<br/>"logged" writes the service log line first
    AD-->>FM: the same object, returned by the tool function
    Note over FM: FunctionTool.run calls Tool.convert_result:<br/>the object becomes a JSON dict (structured content)<br/>and the same JSON as one text block. ToolResult.
    FM-->>AD: ToolResult, back through call_next
    AD-->>FM: logged_call keeps it in the results file (keep_result),<br/>logs "finished", returns it unchanged
    FM->>FM: _on_call_tool: ToolResult.to_mcp_result()<br/>gives a CallToolResult
    FM-->>H: HTTP 200: the JSON-RPC response<br/>(as a server-sent event or plain JSON)
```

### Each step, with its arguments and return value

| # | Caller → called (file) | Arguments | Returns |
| --- | --- | --- | --- |
| 1 | uvicorn → the app it was given | ASGI `scope`, `receive`, `send` (the HTTP request) | — |
| 2 | → `SendTracesOnShutdown.__call__` (`adapters/mcp_http_server.py`) | the same | Only acts at shutdown; passes requests through. Present only when tracing is on. |
| 3 | → the Starlette app from `create_app()` → `StreamableHTTPASGIApp.__call__` (`fastmcp/server/http.py`) → `StreamableHTTPSessionManager.handle_request` (`mcp/server/streamable_http_manager.py`) | the same | The JSON-RPC message, parsed and matched to its session |
| 4 | → `MCPOperationsMixin._on_call_tool` (`fastmcp/server/mixins/mcp_operations.py`) | `params.name = "summarize_spend"`, `params.arguments = {"period": "last month", "group_by": "service", "question": "What did we spend on AI last month, by service?"}` | a `CallToolResult` (step 21) |
| 5 | → `FastMCP.call_tool` (`fastmcp/server/server.py`) | name, arguments | `ToolResult` |
| 6 | → `CallLog.on_call_tool` (`adapters/mcp_http_server.py`) | `context.message` (name, arguments), `call_next`; `origin_of(context)` reads the session and the client's name and version from `context.fastmcp_context` | `ToolResult`, unchanged |
| 7 | → `logged_call` (same file) | `"Tool"`, name, arguments, the awaitable `call_next(context)`, the `CallOrigin` | the same. Sets the request ID with `log_request_id`, and the question ID and session with `log_call_fields` (`logging_setup.py`); logs the start line, then the "Asked in session ... for question ..." line. On the way back, `keep_result` writes what the call returned to the results file (`mcp_call_results.py`) and logs only its size |
| 8 | → `FastMCP.call_tool(..., run_middleware=False)` → `get_tool` → `FunctionTool.run` (`fastmcp/tools/function_tool.py`) | arguments | `ToolResult` |
| 9 | pydantic, inside `FunctionTool.run` | arguments | Typed values, defaults filled: `cost_basis=CostBasis.EFFECTIVE_COST`, `scope=SpendScope.AI`. A value outside the schema stops here with an error. |
| 10 | → `summarize_spend`, the function defined inside `create_server` (`adapters/mcp_http_server.py`), in a worker thread | `period`, `group_by`, `cost_basis`, `scope`, `question` | `SunstoneResult[SpendSummary]` |
| 11 | → `answered_or_explained(spend.summarize_spend)` (same file) | the four inputs, without `question` (it only labels the log), plus `data=data`: the `PostgresSunstoneData` that `create_app` made from `DATABASE_URL` at start-up | the same; turns errors into `ToolError` (section 6) |
| 12 | → `logged` inside `logged_service_call` (`services/service_call_log.py`) | the same | the same; logs the service line, labels the trace span |
| 13 | → `summarize_spend` (`services/spend.py`) | the same | `SunstoneResult[SpendSummary]` |
| 14 | → `choose_option` (`services/input_errors.py`), `resolve_period`, `last_full_month` (`services/periods.py`) | the words given | `SpendGrouping.SERVICE`, `CostBasis.EFFECTIVE_COST`, `SpendScope.AI`, and a period with start and end dates (UTC) |
| 15 | → `PostgresSunstoneData.snapshot` (`data_access/sunstone_data.py`) → `read_only_connection`, `read_frame` (`data_access/read_only_database.py`) | — | `DataSnapshot`: a version hash and the last load time of each kind of data |
| 16 | → `charges`, `group_names` (same class) → `read_frame` | — | pandas DataFrames. Each read calls `record_source_read` (`data_access/source_reads.py`) |
| 17 | → `metric_core/spend.py`: `charges_in_scope`, `charges_in_range`, `require_one_currency`, `spend_by_group`, `total_of`, `change_against_previous_period` | DataFrames, the cost basis, the grouping, the dates | `Decimal` amounts, charge counts, shares, the change against the previous period |
| 18 | → `_spend_caveats` (`services/spend.py`) → `data.billing_months()` | the charges in the period, the period, the cost basis | a list of caveat sentences |
| 19 | → `result_of` (`services/result_envelope.py`) → `result_id_for`, `source_line` (which reads `current_request_id()`), `next_steps_for` | the service name, the resolved inputs, the snapshot, the answer, the unit, the period, the cost basis, assumptions, caveats | `SunstoneResult[SpendSummary]` |
| 20 | back up to `FunctionTool.run` → `Tool.convert_result` (`fastmcp/tools/base.py`) | the `SunstoneResult` object | `ToolResult(content=[one text block], structured_content={...})` |
| 21 | back up to `_on_call_tool` → `ToolResult.to_mcp_result()` | — | `CallToolResult`, which the `mcp` library writes as the JSON-RPC response |

Steps 6, 7, 10 to 19 are Sunstone's code. FastMCP calls into Sunstone twice: the middleware
(step 6) and the tool function (step 10). Everything else in the chain is FastMCP or the `mcp`
library.

## 5. What comes back, and who formats it

**Sunstone builds the content.** The service returns a pydantic object, `SunstoneResult`
(`metric_core/results.py`): `result_id`, `source`, `answer` (here `SpendSummary`, with each
amount as exact decimal text such as `"123.456789"`), `unit`, `period`, `as_of`,
`cost_basis`, `assumptions`, `caveats` and `next_steps`. All the wording a person reads (the
source line, the caveats, the next steps) is written by Sunstone.

**FastMCP only changes its encoding, in `Tool.convert_result`:**

1. The object is turned into JSON with pydantic, following the tool's output schema. This is
   `structuredContent`.
2. The same JSON is put in one text block. This is `content`.
3. Nothing is summarized, renamed or reworded. FastMCP adds nothing to the text.

The response on the wire:

```text
{"jsonrpc": "2.0", "id": 7,
 "result": {"content": [{"type": "text",
                         "text": "{\"result_id\":\"summarize_spend~...\",\"source\":\"Source: ...\", ...}"}],
            "structuredContent": {"result_id": "summarize_spend~...", "source": "Source: ...", ...},
            "isError": false}}
```

**It goes to the host, not straight to the model.** The host receives the HTTP response,
then passes the result to the model as the outcome of its tool call. In this project's
Claude Code sessions, the model received the envelope as one JSON text, the `content` above:
for example `{"result_id":"summarize_spend~eyJj...","source":"Source: Sunstone
summarize_spend, result ...`. The model then writes the answer for the user from it. The
figures, and the source line after each one, come from that JSON. The sentences around them
are the model's own.

## 6. When it fails

| Where | What raises | What the host gets |
| --- | --- | --- |
| Step 9, input outside the schema (such as `group_by: "flavour"`) | pydantic, inside `FunctionTool.run` | `isError: true`, with pydantic's message naming the allowed values. `CallLog` has already logged "started", and logs "failed". |
| Step 14, words Sunstone does not understand (such as a period it cannot read) | `InputNotUnderstoodError`, caught in `answered_or_explained` | `isError: true`, with Sunstone's own message: what was wrong and an example. |
| Any other step, an unexpected exception | caught in `answered_or_explained`, which logs the traceback (`logger.exception`) | `isError: true`, with "Sunstone could not answer because of an unexpected ...; the full error is in logs/sunstone_mcp_http.log". |

In every case `_on_call_tool` returns the error as an ordinary result with `isError: true`,
not as a protocol error, so the model can read it and try again with different inputs.

## Keeping this up to date

This was traced from the code and the installed libraries in December 2026. FastMCP's
internal names (steps 3 to 5, 8, 20 and 21) can change when FastMCP is upgraded. Sunstone's
names change only with Sunstone's code.
