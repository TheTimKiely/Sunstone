@echo off
rem Start the AI value explorer, Sunstone's main dashboard.
rem Port 8504 keeps it apart from the Workload Inspector (run_dashboard.bat).
cd /d "%~dp0.."
echo AI value explorer: http://127.0.0.1:8504
.\.venv\Scripts\python.exe -m streamlit run src/workloads/metrics_dashboard/ai_value_dashboard.py --server.address=127.0.0.1 --server.port=8504
