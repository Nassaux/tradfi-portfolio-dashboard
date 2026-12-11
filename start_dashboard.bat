@echo off
REM Double-click to open the dashboard (Windows). First run installs the Python packages.
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3 is needed: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  pause
  exit /b 1
)
if not exist .venv (
  echo First run: setting up, this takes a minute...
  python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
if not exist csv\strategy_comparison.csv python scripts\run_portfolio_update.py --no-visuals
python dashboard\server.py
pause
