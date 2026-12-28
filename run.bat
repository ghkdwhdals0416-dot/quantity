@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv folder not found. Python environment must be installed first.
  pause
  exit /b 1
)
echo Starting... Browser will open soon. Close this window to stop.
".venv\Scripts\python.exe" -m streamlit run app.py --server.address localhost --server.showEmailPrompt false --browser.gatherUsageStats false
pause
