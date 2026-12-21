@echo off
rem Start the reviewed answer editor: read and edit the contract evaluation cases' answers.
cd /d "%~dp0.."
echo Reviewed answer editor: http://127.0.0.1:8508
.\.venv\Scripts\python.exe -m streamlit run src/workloads/reviewed_answer_editor/reviewed_answer_editor.py --server.address=127.0.0.1 --server.port=8508
