@echo off
REM Double-click to start QueryMind locally: starts the local PostgreSQL, then the app at http://localhost:8501
cd /d "%~dp0"
echo Starting local PostgreSQL...
.venv\Scripts\python scripts\local_postgres.py
echo Starting QueryMind at http://localhost:8501  (close this window to stop it)
.venv\Scripts\streamlit run app.py --server.port 8501
pause
