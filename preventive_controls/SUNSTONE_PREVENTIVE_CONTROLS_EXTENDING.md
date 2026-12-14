Now the server changes: the show-your-work rules, descriptions in the table tools, and notes attached to every query result.

I've added the controls to Sunstone and saved them into your project. Your full test suite passes, 615 tests including 6 new ones for the controls.

**To use them**

1. Run `sunstone db init`. It applies the new migration, which adds the descriptions to your database.
2. Point the Claude app at the PostgreSQL server (`sunstone.exe` with `mcp serve`) and restart the app. It is still set up to run the old DuckDB starter, which has none of these controls.

**Control 2: every answer shows its work**

- **Where:** a single block of rules, `SHOW_YOUR_WORK_RULES`, in `src/sunstone/mcp_server.py`.
- **How:** the server sends these rules to the model every time an app connects, and both prompts repeat them. Every answer has to include:
  - the SQL behind each number;
  - the rows left out and why;
  - how many records stand behind each figure, with any group under 30 records called "too few to tell";
  - which figures are counted in the data and which are estimates, with estimates labeled "modeled";
  - whether the data can answer the question at all;
  - no claim that one thing caused another unless the groups were assigned at random.
- **New prompt, `answer_open_question`:** for questions nobody planned for. It makes the model read the table descriptions and say whether the data can answer the question before it writes any SQL.
- **The label:** every result from `run_read_only_query` now carries an `evidence` field saying it's exploratory.
- **The limit:** these are instructions. The model is told every time, but a person still checks the SQL.

**Control 3: what the data can and cannot show is written down**

- **Where:** a new migration, `sql/015_table_and_column_comments.sql`, using PostgreSQL's `COMMENT ON` (descriptions stored in the database itself, which DBeaver also shows).
- **What it records:** every table and view, plus key columns, gets a description of what it holds, how it joins (including links the database doesn't enforce, such as `fact_ai_usage.task_id` to `fact_task`) and its limits. The description on `fact_ai_usage` now says each request's model is chosen at random, so the data can't show whether the model affects quality. The one on `fact_task` says to leave rework rows out when counting tasks or rework rates, and that the holdout group is the valid comparison. Either would have stopped the mistake I made.
- **How it reaches the model:** `list_sunstone_tables` and `describe_sunstone_table` return the descriptions. More importantly, every query result now carries `notes_on_tables_read`, the descriptions of the tables the query touched. The model receives the limits along with the rows, even if it never asks for them. That part is automatic.
- **What's tested:** `tests/test_postgres_mcp_server.py` now fails if any table or view has no description, so a table added later must be described before the tests pass. It also checks that query results arrive with their notes.

**Controls 1 and 4**

- **Control 1, decisions use governed numbers:** already in place. The metric tools call `metrics.py`, the same definitions as the dashboard, and model-written SQL is now labeled exploratory.
- **Control 4, measuring the error rate:** not built yet. It's the set of test questions with known answers, and the only way to know how often the assistant is wrong rather than hope.

`docs/MCP_SERVER.md` has a new section, "Controls: how far to trust an answer", with a table of where each control lives. The glossary has a new entry for "exploratory answer".