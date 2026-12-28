# How a question travels through the HTTP MCP server

This follows one request from Claude to Sunstone's HTTP MCP server (`sunstone mcp
serve-http`) and back: which code runs, in what order, and what information is passed at
each step. The example is `summarize_spend`; every other tool takes the same path through
different services.

Code: `src/sunstone/adapters/mcp_http_server.py` (the MCP surface), `src/sunstone/services/`
(the rules and the answer's envelope), `src/sunstone/metric_core/` (the calculations) and
`src/sunstone/data_access/` (the reads). The older server over standard input and output,
`sunstone mcp serve`, is described in [MCP_SERVER.md](MCP_SERVER.md) and is not covered here.

## 1. The layers

```mermaid
flowchart LR
    subgraph Client["Claude (the MCP client)"]
        Model["Model: picks a tool and its inputs, reads the result"]
        Host["Host app: sends the call, shows it to the user"]
    end

    subgraph Server["sunstone mcp serve-http (one Python process)"]
        direction LR
        Uvicorn["uvicorn<br/>HTTP at 127.0.0.1:8000"]
        Adapter["Adapter<br/>adapters/mcp_http_server.py<br/>FastMCP: tools, resources, prompts,<br/>CallLog, error handling"]
        Services["Services<br/>services/<br/>input checks, periods, caveats,<br/>result envelope, next steps"]
        Core["Metric core<br/>metric_core/<br/>calculations on DataFrames,<br/>no I/O"]
        Access["Data access<br/>data_access/<br/>read-only SQL, cache,<br/>data snapshot"]
    end

    DB[("PostgreSQL<br/>schema sunstone<br/>read-only sessions")]
    Log[["Log file<br/>logs/sunstone_mcp_http.log<br/>or .clef for Seq"]]
    Traces[["Jaeger<br/>OTLP at :4318"]]

    Model --> Host
    Host -- "HTTP POST /mcp<br/>JSON-RPC tools/call" --> Uvicorn
    Uvicorn --> Adapter --> Services
    Services --> Core
    Services --> Access --> DB
    Adapter -. "lines tagged with<br/>the request ID" .-> Log
    Services -.-> Log
    Access -.-> Log
    Adapter -. "spans, when [tracing]<br/>endpoint is set" .-> Traces
    Services -.-> Traces
    Access -.-> Traces
```

The rule that keeps the layers apart: the metric core never imports FastMCP, Streamlit or a
web framework, and does no I/O. The services call it with DataFrames that data access read.
The adapter calls the services in the same process; there is no REST API in between.

## 2. Before any question: connecting

When Claude connects (at start-up, or after `/mcp` reconnects), it opens an MCP session:

1. `POST /mcp` with `initialize`. The reply carries the server's name, its instructions
   (`SERVER_INSTRUCTIONS` in `services/getting_started.py`, the "cite every figure" rules)
   and an `mcp-session-id` header. Claude sends that header with every later request.
2. `tools/list`, `resources/list` and `prompts/list`. Each tool comes with its description,
   its input schema (built by FastMCP from the Python type hints and `Field` descriptions)
   and its output schema (from the `SunstoneResult[...]` return type). Every tool is marked
   read-only and idempotent.

The model chooses tools from these descriptions alone; it never sees the code. The sessions
live in the server's memory, so after a restart (including a `--reload`) Claude may need to
reconnect.

## 3. One tool call, step by step

```mermaid
sequenceDiagram
    autonumber
    participant M as Claude (model + host)
    participant U as uvicorn + FastMCP<br/>(Streamable HTTP)
    participant C as CallLog middleware
    participant T as Tool function<br/>summarize_spend
    participant S as Service<br/>services/spend.py
    participant D as Data access<br/>PostgresSunstoneData
    participant P as PostgreSQL
    participant K as Metric core<br/>metric_core/spend.py

    M->>U: POST /mcp, mcp-session-id<br/>tools/call summarize_spend<br/>{period: "last month", group_by: "service",<br/>question: "What did we spend ..."}
    Note over U: Opens span "tools/call summarize_spend".
    U->>C: on_call_tool(name, arguments)
    Note over C: New request ID (8 hex characters),<br/>set for every log line this call causes<br/>and as sunstone.request_id on the span.<br/>Logs "Tool summarize_spend started: ..."<br/>and "Asked in session ... for question ...".
    C->>T: call_next: FastMCP checks the inputs against<br/>the schema, then a worker thread runs the tool
    T->>S: answered_or_explained(spend.summarize_spend)<br/>(period, group_by, cost_basis, scope, data)
    Note over S: @logged_service_call opens span<br/>"service summarize_spend" with the inputs,<br/>and starts recording source reads.
    S->>S: Check the words: group_by, cost basis, scope<br/>Resolve the period ("last month" to dates, from today's local date)
    S->>D: snapshot()
    D->>P: 2 SELECTs: data loads, provenance totals
    P-->>D: rows
    D-->>S: DataSnapshot (version hash, last load per kind of data)
    S->>D: charges()
    alt cached for this snapshot and under 5 minutes old
        D-->>S: charges from the cache
    else
        D->>P: SELECT the charges
        P-->>D: rows (numeric as Decimal)
        D-->>S: charges DataFrame
    end
    S->>D: group_names(), billing_months()
    D->>P: SELECTs
    P-->>D: rows
    D-->>S: DataFrames
    Note over D: Each read: a span "read" plus the table name,<br/>with the SQL (placeholders only), rows and bytes,<br/>and a log line "Read (table) into ...: N rows, size".
    S->>K: charges_in_scope, charges_in_range,<br/>require_one_currency, spend_by_group,<br/>total_of, change_against_previous_period
    K-->>S: Decimal amounts, shares, change
    Note over S: Builds the answer (amounts as exact decimal text)<br/>and the caveats (provisional months,<br/>synthetic data, Untagged spend).
    S->>S: result_of(...): result ID, source line,<br/>as_of, next steps
    Note over S: Logs one line: the service, its inputs,<br/>the tables read, rows and size returned,<br/>the result ID and the time taken.<br/>Puts result ID, rows and bytes on the span.
    S-->>T: SunstoneResult[SpendSummary]
    T-->>C: the result
    Note over C: Logs "Tool summarize_spend finished in N seconds."
    C-->>U: the result
    Note over U: Serializes the result as structured content<br/>(JSON matching the output schema) plus the<br/>same JSON as text. Closes the span.
    U-->>M: HTTP 200, an SSE event with the JSON-RPC result
    Note over M: The model reads the figures, copies the<br/>source line after each one, and offers<br/>next_steps as follow-up questions.
```

### What is passed at each step

| Step | From → to | What is passed |
| --- | --- | --- |
| Request | Claude → server | HTTP POST to `/mcp` with the `mcp-session-id` header. The body is JSON-RPC: `method: tools/call`, the tool's name and the inputs the model chose, as JSON. Inputs the model leaves out take the defaults in the tool's signature. |
| Middleware | FastMCP → `CallLog` | The tool name and the arguments. `CallLog` adds the request ID, which travels by context variable, not by argument: every log line, and the source line, picks it up. It logs the session, the client, and the question (from the optional `question` input) with its ID, the first 8 hex characters of its SHA-256; the JSON log puts `QuestionId` and `SessionId` on every line of the call. |
| Schema check | FastMCP | Inside `call_next`, the inputs are checked against the tool's input schema. An input outside the schema (such as `group_by: "flavour"`) is refused here, before the service runs, and `CallLog` logs the failure under the request ID. |
| Tool → service | adapter → service | The inputs as plain values, except `question`, which stops at the adapter, plus `data`, the `SunstoneData` reader made once when the app starts. The tool adds no logic; `answered_or_explained` only translates errors (section 4). |
| Service → data access | service → `PostgresSunstoneData` | Calls such as `snapshot()`, `charges()`, `group_names()`. No SQL leaves the data access layer; the services only see DataFrames. |
| Data access → PostgreSQL | psycopg | Fixed SELECTs written in `data_access/sunstone_data.py`, with parameters. Every connection is opened with `default_transaction_read_only=on` and `TimeZone=UTC`, so PostgreSQL itself refuses any write. No model-written SQL runs on this server. |
| PostgreSQL → data access | rows | `numeric` arrives as `Decimal`, `timestamptz` as UTC datetimes. Each read is recorded: the source (table or view), rows and bytes. |
| Service → metric core | DataFrames in, values out | The charges in scope and period, the cost basis, the grouping. The metric core returns `Decimal` amounts, charge counts, shares and the change against the previous period. It reads nothing and writes nothing. |
| Service → envelope | `result_of` | The service name, its resolved inputs (the period as dates, not "last month"), the data snapshot, the answer, the unit, the period, the cost basis or evidence grade, assumptions and caveats. |
| Service → adapter | `SunstoneResult` | The envelope, below. |
| Server → Claude | HTTP response | The envelope as JSON, in `structuredContent` and as text, inside a JSON-RPC result sent as a server-sent event. |

### The envelope that comes back

Every tool returns the same envelope (`SunstoneResult` in `metric_core/results.py`):

| Field | What it holds | Where it comes from |
| --- | --- | --- |
| `result_id` | `<service>~<inputs>~<data snapshot>~<check>`. The same service, resolved inputs and data always give the same ID. | `services/result_ids.py`: inputs as canonical JSON in base64url; the snapshot version is a hash of the data loads and provenance totals; the check is 12 hex characters of SHA-256. |
| `source` | One line to copy after every figure: the tool, the result ID, the period, the cost basis or evidence grade, "data as of" (local time), and `request <id>`. | `source_line()` in `metric_core/results.py`. The request ID is the only part that differs between two identical calls. |
| `answer` | The figures or rows. Money is exact decimal text in the billing currency, never a float. | The service's own model, such as `SpendSummary`. |
| `unit`, `period`, `as_of` | The unit (such as `USD`), the dates covered (charges count by UTC day), and when the data behind it was last loaded, in local time. | `result_of`, from the resolved period and the snapshot. |
| `cost_basis`, `evidence_grade`, `value_status` | Spend answers name the FOCUS cost column summed; value answers say how strongly the value is proven, and whether it is realized or projected. | The service. |
| `assumptions`, `caveats` | What the answer assumes, and what to watch for: provisional months, synthetic data, Untagged spend shown as its own row. | The service. |
| `next_steps` | Two or three follow-up questions, each naming the tool and inputs that would answer it. | `services/next_steps.py`, from facts about the result (for example, spend rose past the threshold). |

The model gets figures, units and provenance together, so it can answer without doing
arithmetic of its own and can cite where each figure came from. `trace_result` turns any
`result_id` back into the service, inputs, SQL, loaded files and formulas behind it, without
the server having stored anything.

## 4. When something goes wrong

```mermaid
flowchart TD
    Call["Tool call arrives;<br/>CallLog gives it a request ID"] --> Schema{"Inputs match<br/>the schema?"}
    Schema -- No --> SchemaErr["FastMCP refuses it:<br/>pydantic's validation message"]
    Schema -- Yes --> Service["Service runs"]
    Service --> Outcome{"How did it end?"}
    Outcome -- "Answer" --> Ok["SunstoneResult returned"]
    Outcome -- "Words not understood<br/>(InputNotUnderstoodError)" --> Explain["ToolError with Sunstone's own message:<br/>what was wrong and an example to try"]
    Outcome -- "Name fits several things" --> Choice["A normal result: the options,<br/>each offered as a next step"]
    Outcome -- "Any other exception" --> Unexpected["Traceback logged in full on the server.<br/>ToolError: 'could not answer because of an<br/>unexpected ...; the full error is in logs/...'"]
    Explain --> Back["Returned to Claude as an error result<br/>(isError: true); the model can retry<br/>with better inputs or tell the user"]
    Unexpected --> Back
    SchemaErr --> Back
```

A failed call still gets a request ID and its log lines: `CallLog` logs "failed after N
seconds", the service decorator (when the service ran) logs what it had read before failing,
and the trace's spans are marked as errors. The model never sees a traceback or SQL; the person running the server
finds them by the request ID.

## 5. What is recorded on the side

Nothing in the answer depends on these, but they are how a person checks what happened.

```mermaid
flowchart LR
    Answer["Source line in the chat:<br/>... request 5a1380dd"]
    Log["Log file: every line of the call<br/>ends with the request ID<br/>(RequestId field in Seq)"]
    Trace["Jaeger: one trace per request,<br/>tagged sunstone.request_id"]
    CLI["sunstone mcp calls 5a1380dd"]

    Answer -- "request ID" --> CLI --> Log
    Answer -- "request ID" --> Trace
    Log -- "@tr trace ID (CLEF format)" --> Trace
    Answer -- "result_id" --> TraceResult["trace_result tool:<br/>sources, SQL, files, formulas"]
```

| Record | What it holds for one call | Settings |
| --- | --- | --- |
| Log | Tool started and finished; each read (source, rows, size); the service line (inputs, reads, rows and size returned, result ID, time); warnings and tracebacks. Never the rows themselves. | `[logging] format` in `src/sunstone/config/mcp_server.toml`: `text`, or `json` for Seq. The folder is `SUNSTONE_LOG_DIR`, `logs/` by default. |
| Results file | What each call that succeeded returned, exactly as the client received it, one JSON line per call under its request ID, in `logs/sunstone_mcp_http.results.jsonl`. The MCP activity viewer shows it; the log only says "Kept what it returned (size)". | `[logging] keep_results` in the same file, `true` by default. |
| Trace | `tools/call <tool>` (from FastMCP), with `service <name>` under it, and `read <source>` under that, each timed, with inputs, rows, bytes and the result ID. | `[tracing] endpoint` in the same file. Empty means no tracing. |
| Result ID | Enough to rebuild the answer's lineage later, with `trace_result`. | Always on. |

## 6. How the server is started

`sunstone mcp serve-http` reads the settings first, so a bad setting stops it before it
serves anything. Then `app_for_serve_http()` sets up the log file, builds the FastMCP app over
a read-only PostgreSQL reader (`DATABASE_URL`) and, when tracing is on, starts sending traces.
uvicorn serves that app.

With `--reload`, a watcher process restarts the serving process whenever a `.py` or `.toml`
file in `src/sunstone` changes; each new process runs `app_for_serve_http()` again. Open MCP
sessions are lost at a restart. Traces not yet sent go out as the server shuts down.

## Keeping this up to date

This describes the code as of the `--reload` change (December 2026). Update it when a layer,
the envelope's fields, the error handling, or what is logged or traced changes.
