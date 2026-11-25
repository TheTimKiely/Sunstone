@echo off
rem Add the example company's latest complete week, then load it into PostgreSQL.
rem
rem Run by the Windows scheduled task "Sunstone example company weekly advance" every Monday
rem morning (see docs/weekly_synthetic_data_plan.md), or by hand at any time: it only adds
rem weeks that have ended and are not yet written, so running it twice does no harm.
rem
rem The command's output is appended to logs\example_advance.log; the full detail is in
rem logs\sunstone.log, as for every sunstone command.
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ==== %DATE% %TIME% >> logs\example_advance.log
.\.venv\Scripts\sunstone.exe example advance >> logs\example_advance.log 2>&1
