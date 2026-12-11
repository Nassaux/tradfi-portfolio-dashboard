#!/usr/bin/env bash
# Double-click to open the dashboard (macOS; on Linux run ./start_dashboard.command).
# First run installs the Python packages.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is needed: https://www.python.org/downloads/"
  read -r -p "Press Enter to close" _; exit 1
fi
if [ ! -d .venv ]; then
  echo "First run: setting up, this takes a minute..."
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
[ -f csv/strategy_comparison.csv ] || python scripts/run_portfolio_update.py --no-visuals
python dashboard/server.py
