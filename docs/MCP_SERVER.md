# The Sunstone MCP server

The MCP server lets an AI assistant, such as the Claude desktop app, answer questions from
Sunstone's PostgreSQL data: "What did Vertex AI cost each day in October?", "How much spend is
Untagged?", "Where did the November AWS data come from?" It can only read.

MCP (Model Context Protocol) is the open standard for connecting assistants to tools and data.
An MCP server offers three kinds of things, and Sunstone's has each:

| Kind | Name | What it gives the assistant |
| --- | --- | --- |
| Resource (material the app can attach to a chat) | `sunstone://docs/glossary` | `docs/glossary.md` |
| Tool (an action the model chooses to call) | `list_sunstone_tables` | The tables and views in schema `sunstone` |
| Tool | `describe_sunstone_table` | One table's columns and types |
| Tool | `daily_cost_by_service` | `metrics.daily_cost_by_service`: billed cost and effective cost per UTC day, provider and ServiceName, for one billing month |
| Tool | `usage_cost_by_service` | `metrics.usage_cost_by_service`: effective cost and list cost of Usage charges (before credits) |
| Tool | `allocation_coverage` | `metrics.allocation_coverage`: allocated by tag, by rule, or Untagged, on billed cost and on usage before credits |
| Tool | `provenance_trail` | Where each loaded file came from, from `sunstone.provenance_events` |
| Tool | `run_read_only_query` | One SELECT the model writes, run as a role that can only read |
| Prompt (a request template you pick from a menu) | `investigate_cost_change` | A step-by-step investigation of a jump in one service's spend |
| Prompt | `answer_open_question` | Any question no tool or dashboard page was built for, answered with its work shown |

The metric tools call `metrics.py` through the same readers as the dashboard, so the
assistant sees the dashboard's numbers. Amounts are sent as exact decimal text, each with
its cost type and BillingCurrency. Load times are in local time (`SUNSTONE_TIME_ZONE` in `.env`, or this
computer's zone); charge days, billing months and the rows of `run_read_only_query` are UTC.

Code: `src/sunstone/mcp_server.py` (the server) and `src/sunstone/read_only_query.py` (the
guards on model-written SQL).

**There are now two Sunstone MCP servers.** This guide covers the first: `sunstone mcp
serve`, over standard input and output, with the metric tools above and model-written SQL.
The second, `sunstone mcp serve-http`, serves Streamable HTTP at `/mcp`. It answers AI spend
and value questions in plain terms, through services that use the dashboard's own
calculations, and it runs no model-written SQL. See "Over HTTP: AI spend and value answers"
in the README for how to run it, test it, and connect Claude to it. Code:
`src/sunstone/adapters/mcp_http_server.py` and `src/sunstone/services/`.

## 1. Install

In Sunstone's Python environment:

```powershell
pip install -e ".[mcp]"
```

The metric tools now work with the `DATABASE_URL` already in `.env`.

## 2. Create a role that can only read (for `run_read_only_query`)

`run_read_only_query` runs SQL that an AI model wrote. A model can make mistakes, or be
misled by text inside the data it reads, so this tool never uses `DATABASE_URL`: the
`sunstone` role there owns the tables, and with the Docker setup in README.md it is a
superuser. The tool refuses any role that could change data.

Open psql as the owner (Docker example from README.md):

```powershell
docker exec -it sunstone-postgres psql -U sunstone -d sunstone
```

Then create the role, choosing your own password:

```sql
CREATE ROLE sunstone_mcp_reader LOGIN PASSWORD 'choose-a-password';
GRANT CONNECT ON DATABASE sunstone TO sunstone_mcp_reader;
GRANT USAGE ON SCHEMA sunstone TO sunstone_mcp_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA sunstone TO sunstone_mcp_reader;
-- Tables and views that later migrations create are readable too.
ALTER DEFAULT PRIVILEGES FOR ROLE sunstone IN SCHEMA sunstone
    GRANT SELECT ON TABLES TO sunstone_mcp_reader;
```

Add its connection to `.env` (never to a file in git):

```text
SUNSTONE_MCP_DATABASE_URL=postgresql://sunstone_mcp_reader:choose-a-password@localhost:5432/sunstone
```

Without this setting the other six tools still work, and `run_read_only_query` says what
is missing.

## 3. Look inside with MCP Inspector (optional)

MCP Inspector is the official tool for calling a server's tools by hand and seeing the
messages. It needs Node.js. From the repository root:

```powershell
npx @modelcontextprotocol/inspector .venv\Scripts\sunstone.exe mcp serve
```

## 4. Connect it to the Claude desktop app

In the app, open Settings, then Developer, then Edit Config. That opens
`%APPDATA%\Claude\claude_desktop_config.json`. Add Sunstone (backslashes doubled):

```json
{
  "mcpServers": {
    "sunstone": {
      "command": "C:\\code\\FinOps\\Sunstone\\.venv\\Scripts\\sunstone.exe",
      "args": ["mcp", "serve"]
    }
  }
}
```

No settings go in this file: the server reads `.env` from the install folder, as every
`sunstone` command does: the repository root, unless `SUNSTONE_INSTALL_DIR` names another
(README, "Another company"). Quit the app fully and reopen it. Then ask, for example: "Using
Sunstone, what did each AI service cost per day in October 2026, as effective cost?"

## Controls: how far to trust an answer

An assistant can produce a wrong analysis quickly and fluently. In testing it read a
difference between two groups as the effect of the AI model, from a query that had dropped
most of the rows, in data where the model cannot affect the result. Four controls decide how
far an answer can be trusted. Two are automatic, one is checked by tests, and one is a rule
for people.

| Control | What it does | Where it lives | Automatic? |
| --- | --- | --- | --- |
| 1. Decisions use governed numbers | Figures to act on come from tested definitions in `metrics.py`, through the metric tools and the dashboard. Model-written SQL is labeled exploratory | `metrics.py`; the metric tools in `mcp_server.py`; the `evidence` field on every `run_read_only_query` result | Partly: the labels are automatic, the rule is for people |
| 2. Every answer shows its work | The SQL behind each number, the rows left out and why, the records behind each figure, groups under 30 records called "too few to tell", observed and modeled figures labeled, no cause read from a difference unless groups were assigned at random | `SHOW_YOUR_WORK_RULES` in `answer_rules.py`, sent in the server's instructions when an app connects and included in both prompts. For `sunstone finding ask`, `finding_ontology.py` turns them into checks (see [Findings](FINDINGS.md)) | Through MCP, instructions: the model is told every time, but a person still checks. Through `finding ask`, enforced: an answer that breaks them is refused |
| 3. What the data can and cannot show is written down | Each table and key column has a description: what it holds, how it joins (including links that are not declared foreign keys), and its limits. For example: "each request's model is chosen at random ... so this data cannot show whether the model affects quality" | `sql/015_table_and_column_comments.sql` (PostgreSQL `COMMENT ON`), returned by `list_sunstone_tables`, `describe_sunstone_table`, and with every query result as `notes_on_tables_read` | Yes: the notes arrive with the rows, so the model sees them even if it skips the description tools |
| 4. The error rate is measured | A set of test questions with known answers, rerun when descriptions, prompts or models change | Not built yet: the next step | |

**What is tested.** `tests/test_postgres_mcp_server.py` fails if any table or view in schema
`sunstone` has no description, if `fact_ai_usage` stops saying what it cannot show, or if a
query result arrives without the notes on the tables it read. `tests/test_mcp_server.py` checks
that the rules reach the model in the instructions and in both prompts.

**What is not automatic.** Controls 2 and 3 tell the model what to do and what the data
means; they cannot force it to reason correctly. A person still reads the SQL before acting
on an exploratory answer, which is how the error above was found. Control 4 is what turns
"usually right" into a measured error rate.

**Keeping the descriptions true.** They describe the data as it is now. When a table changes
meaning, or the example company's simulation changes (for example if the model choice starts
to affect quality), update the description in a new `sql/` migration.

## Guards on model-written SQL

`read_only_query.py` applies five, so that no single mistake lets a query change data:

1. **A role that can only read.** Every call checks the role first and refuses a superuser,
   a role that can change or create anything in schema `sunstone`, or one that may read or
   write files on the database server.
2. **A read-only transaction.**
3. **One statement.** The query is sent with a parameter, and PostgreSQL refuses more than
   one statement in a parameterized query.
4. **Only a query.** The SQL is placed inside `SELECT * FROM ( ... )`, which accepts SELECT,
   WITH ... SELECT, VALUES and TABLE, and nothing that changes data.
5. **Limits.** At most 500 rows come back, and a query is stopped after 30 seconds.

`tests/test_postgres_mcp_server.py` tries a DELETE, a second statement, a bracket that
escapes the wrapper, a DELETE inside WITH, and `pg_read_file`, and checks that each is
refused and `sunstone.fact_cost` is unchanged.

## Logs

Standard output carries the MCP messages, so the server never prints there. It logs to
standard error (the Claude app keeps that in a log file under `%APPDATA%\Claude\logs`) and to
`logs/sunstone.log`. Each tool call is one line naming the source, the destination, the rows
and the size sent, for example:

```text
MCP tool daily_cost_by_service(billing_period='2026-10', service_name='Model API',
ai_services_only=False): from sunstone.fact_cost (provider charges, billing period 2026-10)
to the MCP client, 28 rows, 4.3 KB, in 0.03 seconds.
```

The size is a rough guide to how many tokens each call costs the model.

## Not yet recorded as provenance

Tool calls are logged but do not write provenance events, in the same way that the
dashboard's reads do not. Recording them would need a new `event_type` (such as
`mcp_tool_call`) in `provenance.py`, the `provenance_events` CHECK constraint (a new
migration) and the table in CLAUDE.md. That would let Sunstone measure its own AI use, as
FinOps for AI asks, and is worth deciding on before phase 5 of the roadmap.
