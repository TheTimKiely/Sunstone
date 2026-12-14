The Sunstone folder hasn't reached this session yet. Your computer is linked, but its list of connected folders is still empty. I'll start now by building and testing the server here with a small sample FOCUS billing database. Once the folder comes through, I'll match it to your real tables and save it into the project. If it doesn't show up, use "Add folder" again or type the folder's full path here.

Now the server itself.

The starter server is in the zip above. Unzip it into your Sunstone project so you get a `Sunstone\mcp_server\` folder, then follow the README inside. Your Sunstone folder never reached this session, so I built and tested it here on a sample database instead. The tests ran on Linux, not on Windows yet.

It has one of each thing an MCP server can offer:

- **Resource:** a plain-English guide to the FOCUS billing columns, which a chat app can attach to a conversation.
- **Tools:** `list_cost_tables` (tables, columns and row counts), `run_read_only_query` (one SQL query for any question) and `get_daily_cost_by_service` (daily cost per service between two dates).
- **Prompt:** "Investigate a cost change", a saved request you pick from a menu.

What I checked, using the included test script that starts the server the way the Claude desktop app does:

- **The tools work.** On a 60-day sample database, they found the Amazon Bedrock cost spike I planted in it.
- **The safety limits hold.** It refused a DELETE, refused to read a file outside the data folder, and refused two statements sent at once. It cuts results off at 500 rows and stops a query after 30 seconds.
- **Logging works.** Each call is logged with the file and tables it read, where the result went, the rows and bytes sent, and how long it took. Errors keep their full stack traces, and a second log keeps one line per tool call.

Two things to check against your setup:

- **Database and table name.** I assumed your FOCUS rows are in `data\sunstone.duckdb`, in a table called `focus_costs`. If they're named differently, two settings in the README change them.
- **The dashboard.** DuckDB won't let a second program read the database while another has it open for writing. If your Streamlit dashboard opens the file that way, open it read-only too.

If you look up MCP examples online, older ones import `FastMCP`. The current Python library calls it `MCPServer`, which is what this code uses.

If you connect the Sunstone folder, I can match the server to your real tables and save it straight into the project.