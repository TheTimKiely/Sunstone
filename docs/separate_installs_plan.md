# Plan: one Sunstone install per company

Status: built (2026-12-17), with all three recommendations in section 2. The demo runs at
`C:\SunstoneTenants\demo` on ports 8100, 8604 and 8606, and passed the checks in section 6.

## 1. The goal

Sunstone can serve several companies (tenants) from one computer. Each company gets its own
**install**: its own folder, its own database and its own ports. All installs run the same copy
of the code.

- There is no tenant chooser and no tenant name to type: which install you start decides it.
- No table gets a tenant ID. Queries, tables and result IDs stay as they are.
- The first new install is a **demo** that holds only the synthetic example company.
- The current install keeps its folder, database, ports and data.

| | Current install | Demo install |
|---|---|---|
| Folder | `C:\code\FinOps\Sunstone` (data, logs and settings stay where they are) | `C:\SunstoneTenants\demo` |
| Database | `sunstone` | `sunstone_demo`, on the same PostgreSQL server |
| MCP server | 8000 | 8100 |
| Dashboard | 8504 | 8604 |
| MCP activity viewer | 8506 | 8606 |
| Data | Real AWS and Google Cloud bills, plus the example company | The example company only |

Ports 8100, 8604 and 8606 were free on 2026-12-17. Jaeger is shared, on its current ports.

## 2. Decisions for you

| # | Question | Recommendation |
|---|---|---|
| 1 | Should the demo be the same example company you have now, or a new one? | **The same one.** Its seed (20261143) was chosen under an older rule, so a new install would pick a different company with different figures. Copying the seed keeps the figures you know. |
| 2 | Should your current install move to its own folder too? | **Not yet.** It works as it is. The catch: your allocation rules and Google Cloud settings, which name real cloud resources, stay in the code repository. Moving them is a small follow-up once the demo works. |
| 3 | May I close the `sunstone` database to other logins? | **Yes.** By default PostgreSQL lets every login connect to every database. The only other login today is `dealcoach_user`, which belongs to another project. If something of yours reads Sunstone through it, say so. |

## 3. What an install folder holds

```
C:\SunstoneTenants\demo\
  .env                     database connection, and the name shown on screen
  allocation_rules.toml    how untagged charges are attributed (empty for the demo)
  everyday_names.toml      the words people use for teams, use cases and providers
  mcp_server.toml          log format, tracing, spend-rise threshold
  config.toml              AWS and Google Cloud billing exports (left out of the demo)
  gcp_config.json          Google Cloud project and model (left out of the demo)
  dekit.yaml               this install's three programs, on its own ports
  sunstone-demo.bat        runs any sunstone command for this install
  data\  logs\             raw, prepared and provenance files; logs and saved MCP answers
```

The folder is outside the code repository, so a company's data and settings can't be committed.

**Why the launcher isn't called `sunstone.bat`:** PowerShell doesn't run a program from the
current folder unless you type `.\`. Typing plain `sunstone` in the demo folder, with the
project's `.venv` active, would run the command on your *current* install. With a different name,
the same slip gives "not recognized" instead.

## 4. Rules that keep companies apart

1. **One variable selects the install.** The launcher and `dekit.yaml` set
   `SUNSTONE_INSTALL_DIR`. When it isn't set, Sunstone behaves exactly as it does today.
2. **Nothing is borrowed from another install.** If a file is missing from the folder, the command
   that needs it stops and names the file. It never falls back to the settings in the code. Without
   this rule, `sunstone billing sync gcp --ingest` in the demo would load your real Google Cloud
   bill, because those settings are built into the code today.
3. **A conflicting database connection is an error.** A `DATABASE_URL` already set in the terminal
   normally wins over `.env`. In an install folder, Sunstone stops if the two differ.
4. **Each new install has its own database login,** which is not a superuser and can't connect to
   the `sunstone` database. Your current install signs in as `dealcoach`, a superuser, so it can
   still reach everything.
5. **Every screen names its company:** the dashboard, the activity viewer, the MCP server's name
   and instructions, the start-up log line and the traces.

## 5. The steps

### Step 1. Let the code run from an install folder

Tests first, then the change. It is one new setting in `src/sunstone/config.py`, used wherever the
code now assumes the repository folder.

| What | Where it is fixed today |
|---|---|
| `.env`, `config.toml`, `data/`, `logs/` | `src/sunstone/config.py:28-36, 66` |
| Google Cloud settings | `src/sunstone/config.py:39`, `src/workloads/gcp/gcp_ai_workload.py:21` |
| Allocation rules | `src/sunstone/cost_allocation.py:28` |
| Everyday names | `src/sunstone/services/everyday_names.py:30` |
| MCP server settings | `src/sunstone/logging_setup.py:55`, `src/sunstone/services/next_steps.py:34` (the same path, written twice) |
| Audit, price and workload files in `data/local/` | `billing/gcp_audit.py:317-318`, `pricing.py:19, 46-47`, `cli.py:1448, 1493, 1497`, `src/workloads/aws/aws_email_workload.py:65`, `src/workloads/gcp/gcp_ai_workload.py:682` |

These stay shared, because they are the same for every company: the SQL files, the metric catalog,
the glossary, the data dictionary, the FOCUS catalog, Google's token price meters and the sample
data.

### Step 2. Show which company you are looking at

- `SUNSTONE_INSTALL_NAME` in `.env`, such as `Demo company`, appears everywhere rule 5 lists.
- Traces go to Jaeger under their own service, such as `sunstone-mcp-demo`.
- With no name set, the screens look as they do today.

### Step 3. Catch a database that is behind the code

With shared code, an update needs `sunstone db init` in every install. That is easy to miss: your
current database has 14 of the 15 SQL files applied. The missing one, `015`, only adds table
descriptions.

- The dashboard and the MCP server will say at start-up which SQL files have not been applied.
- `sunstone db init` stays a command you run. Nothing updates a database by itself.

### Step 4. Create the demo

1. On the current install, run `sunstone db init` to apply `015` (done 2026-12-17). The current
   install's example company stops at 2026-W48 until its weekly update is fixed, so the demo is
   advanced only that far (`--through 2026-11-29`), and both hold the same weeks.
2. Copy `install_template/` (new, in the repository) to `C:\SunstoneTenants\demo` and fill it in.
3. Create the login and database. You run this part, because it sets a password.
   `scripts\create_install_database.py` asks for the password, runs these statements and
   writes the connection to the folder's `.env`:

   ```sql
   CREATE ROLE sunstone_demo LOGIN PASSWORD 'choose-a-password';
   CREATE DATABASE sunstone_demo OWNER sunstone_demo;
   REVOKE CONNECT ON DATABASE sunstone_demo FROM PUBLIC;
   REVOKE CONNECT ON DATABASE sunstone FROM PUBLIC;       -- decision 3
   ```

4. Copy only `company.json`, which holds the seed, to the demo's `data\raw\synthetic\`.
5. Run `.\sunstone-demo db init`, then `.\sunstone-demo example advance --through 2026-11-29`. This simulates and loads
   the whole history. It also writes the demo's own provenance records, which copied data files
   would not have.
6. Run `dekit up` in the demo folder, then connect Claude:

   ```powershell
   claude mcp add --transport http sunstone-demo http://localhost:8100/mcp
   ```

Step 5 is already tested. On 2026-12-17 the seed rebuilt the company in a scratch folder in 35
seconds, and all 652 files in the 65 weeks you already have were identical. The demo needs no
allocation rules: none of the synthetic charges are attributed by a rule today.

### Step 5. Prove they are separate

See section 6.

### Step 6. Update the documentation

README (setup, and a short "Add another company" section), `.env.example`, `docs/MCP_SERVER.md`
and the `Dockerfile` comments.

## 6. How we will know it works

| Check | Expected result |
|---|---|
| No `SUNSTONE_INSTALL_DIR` | Every path is the same as today, and all existing tests pass |
| Demo folder set | Every file Sunstone writes is inside the demo folder |
| Demo has no `.env`, but the repository does | Stops: `DATABASE_URL` is not set. It never uses the repository's |
| `DATABASE_URL` in the terminal differs from the folder's `.env` | Stops, without showing either value |
| A settings file is missing | The command that needs it stops and names the file |
| `.\sunstone-demo billing sync gcp` and `billing download aws` | Both refuse: the demo has no cloud accounts |
| The demo's login connects to `sunstone` | PostgreSQL refuses |
| Load the demo, then count rows in `sunstone` | No table has changed |
| Demo billed and effective cost, by month | Equal to the example company's share in `sunstone`, to the last decimal, with both at the same week |
| Real charges in the demo | None: every answer says the charges are synthetic |
| Both installs running at once | Each dashboard, MCP server and viewer shows its own company's name and figures |

The first five become automated tests. The database checks join the existing PostgreSQL tests, which
run in GitHub Actions and were skipped on this computer (no `SUNSTONE_TEST_DATABASE_URL`). The rest
are checked live on the demo.

## 7. What this doesn't cover

- **Sign-in.** Ports on your own computer are only reachable from it. Nothing here makes it safe to
  put an install on the internet.
- **Hosting.** The same folder can later be mounted in one container per customer, built from the
  existing `Dockerfile`.
- **Other databases on the server.** The demo login can still connect to your nine other databases.
  Their tables stay closed to it unless one was opened to every login.
- **A shared server for many companies.** Each install runs three programs. That suits a handful of
  companies. With dozens, or customers who sign up themselves, revisit this plan.
- **Comparing companies.** No query can span two installs.

## 8. Undoing it

Stop the demo's programs, drop the `sunstone_demo` database and its login, and delete its folder.
If you approved decision 3, also run `GRANT CONNECT ON DATABASE sunstone TO PUBLIC`. The code change
can stay: it does nothing unless `SUNSTONE_INSTALL_DIR` is set.

## 9. Why not the alternatives

| Alternative | Why not |
|---|---|
| A tenant ID on every row | The usual choice for software with thousands of small customers ([PlanetScale](https://dev.to/planetscale/approaches-to-tenancy-in-postgres-2m83), [ClickHouse](https://clickhouse.com/resources/engineering/multi-tenant-saas-postgres-architecture)). Here it would change every table, key and query, and one missed filter would show a company's bills to another. |
| A PostgreSQL schema per company | 184 table names in 23 Python files are written as `sunstone.<table>`. PostgreSQL's own advice is separate databases for users who should not know about each other ([docs](https://www.postgresql.org/docs/current/manage-ag-overview.html)). |
| A full copy of the code per company | Works today, but every update is repeated in every copy, and company settings sit in files that git tracks. |
