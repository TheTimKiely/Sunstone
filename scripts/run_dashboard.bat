@echo off
cd /d "%~dp0.."
echo Sunstone dashboard: http://127.0.0.1:8502/allocation
.\.venv\Scripts\python.exe -m streamlit run src/workloads/dashboard/app.py --server.address=127.0.0.1 --server.port=8502
