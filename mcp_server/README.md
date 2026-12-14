# Sunstone MCP server

This folder lets an AI assistant, such as the Claude desktop app, answer questions from Sunstone's FOCUS billing data. MCP (Model Context Protocol) is the open standard for connecting assistants to tools and data. The server is read-only: it cannot change your database or reach files outside your data folder.

It includes one of each kind of thing an MCP server can offer:

| Kind | Name | What it does |
| --- | --- | --- |
| Resource (material the app can attach to a chat) | `sunstone://guides/focus-columns` | Plain-English meaning of each FOCUS billing column |
| Tool (an action the model chooses to call) | `list_cost_tables` | Tables, columns, types and row counts |
| Tool | `run_read_only_query` | One guarded SELECT, for any question |
| Tool | `get_daily_cost_by_service` | Daily cost per provider and service between two dates |
| Prompt (a request template you pick from a menu) | `investigate_cost_change` | Step-by-step investigation of a cost jump |

## Files

| File | Purpose |
| --- | --- |
| `sunstone_mcp_server.py` | The server: resource, tools, prompt, logging |
| `read_only_cost_database.py` | DuckDB access with the guardrails below; every tool goes through it |
| `focus_column_guide.md` | Text served as the FOCUS column guide resource; edit it freely |
| `create_sample_focus_database.py` | Builds a 60-day synthetic FOCUS database with a planted Amazon Bedrock spike |
| `check_sunstone_mcp_server.py` | An MCP client that starts the server and tries every feature, including the guardrails |

## 1. Install

In the Python environment Sunstone already uses (PowerShell):

```powershell
pip install "mcp>=2.3" "duckdb>=2.0"
```

Tested with mcp 2.3.0 and duckdb 2.0.1 on Linux; not yet run on Windows.

## 2. Try it on sample data

```powershell
python mcp_server\create_sample_focus_database.py
python mcp_server\check_sunstone_mcp_server.py
```

The check prints each step: tools listed, guide read, Bedrock daily costs, cost by service, and three refused queries (a DELETE, a read of `C:\Windows\win.ini`, and two statements at once).

## 3. Point it at your real data

Two environment variables:

- `SUNSTONE_DUCKDB_PATH`: full path to your `.duckdb` file. Default: `data\sunstone.duckdb` under the project folder.
- `SUNSTONE_FOCUS_TABLE`: the table or view holding FOCUS rows. Default: `focus_costs`.

```powershell
$env:SUNSTONE_FOCUS_TABLE = "focus_costs"
python mcp_server\check_sunstone_mcp_server.py C:\path\to\Sunstone\data\sunstone.duckdb
```

SQL can read files only inside the folder that holds the `.duckdb` file. Keep the raw exports under that folder if your views read Parquet or CSV files directly.

DuckDB lets one process write to a database file, or several read it, but not both at once. If the Streamlit dashboard opens the file for writing, the server will fail with a lock error while the dashboard runs. Open it with `duckdb.connect(path, read_only=True)` in the dashboard too.

## 4. Look inside with MCP Inspector

MCP Inspector is the official tool for calling a server's tools by hand and seeing the raw messages. It needs Node.js.

```powershell
npx @modelcontextprotocol/inspector python mcp_server\sunstone_mcp_server.py
```

Set `SUNSTONE_DUCKDB_PATH` under Environment Variables in the Inspector page, then Connect.

## 5. Connect it to the Claude desktop app

Open the app's config file. In the app: Settings, then Developer, then Edit Config. The file is `%APPDATA%\Claude\claude_desktop_config.json`. Add the server, with full paths (run `where python` to find yours) and doubled backslashes:

```json
{
  "mcpServers": {
    "sunstone": {
      "command": "C:\\path\\to\\python.exe",
      "args": ["C:\\path\\to\\Sunstone\\mcp_server\\sunstone_mcp_server.py"],
      "env": {
        "SUNSTONE_DUCKDB_PATH": "C:\\path\\to\\Sunstone\\data\\sunstone.duckdb",
        "SUNSTONE_FOCUS_TABLE": "focus_costs",
        "SUNSTONE_SHOW_TRACEBACKS": "true"
      }
    }
  }
}
```

Fully quit and reopen the app. Then ask, for example: "Using Sunstone, what did each service cost over the last 30 days?" The app keeps each server's stderr in a log file under `%APPDATA%\Claude\logs`; look there if the tools don't appear.

## Guardrails

1. The database is opened read-only, a fresh connection per call.
2. SQL can read files only inside the data folder. Other files, the network and extension installs are switched off, and the settings are locked.
3. Exactly one SELECT statement per call. WITH, DESCRIBE and SHOW count as SELECT.
4. At most 500 rows come back; `was_truncated` says when more existed.
5. Queries stop after 30 seconds.

Limits 4 and 5 are set in `CostDatabaseSettings` in `read_only_cost_database.py`.

## Logs

- `logs\sunstone_mcp_server.log`: every call, with the source file and tables, the destination, row count, bytes sent and time taken. Errors include full stack traces.
- `logs\mcp_tool_calls.jsonl`: one JSON line per tool call, for analysis. Bytes sent are a rough proxy for the tokens each call costs the model.

While `SUNSTONE_SHOW_TRACEBACKS` is `true`, an unexpected error also returns its full stack trace to the client. Set it to `false` when you are done developing.

## Next steps

1. Add narrow tools such as `list_open_cost_alerts` (from phase 1) and `get_ai_cost_per_unit`.
2. Run the 20 phase-2 test questions twice: once with only `run_read_only_query`, once with the narrow tools. Compare accuracy and bytes sent.
3. Add AWS's open-source Billing and Cost Management MCP server to the same config. Check whether your FOCUS export and AWS's own cost data agree.
