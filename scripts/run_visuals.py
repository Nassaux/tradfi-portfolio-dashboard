#!/usr/bin/env python3
"""
Rebuild ALL dashboards from the existing CSVs (no price re-pull).

This is the "visuals button": fast, runnable offline (benchmark/inflation lookups
degrade gracefully if there's no internet). It does NOT refresh market prices — run
run_portfolio_update.py for that (which then calls this script at the end).

Runs build_visuals.py -> holdings / dividends / analytics / evolution dashboards
(+ masked copies that hide euro amounts).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent
PROJECT_DIR = SCRIPT_DIR.parent

STEPS = [
    ("Dashboards", "build_visuals.py"),
]


def main() -> int:
    failures = []
    for label, script in STEPS:
        print(f"\n===== {label} ({script}) =====")
        result = subprocess.run([sys.executable, str(SCRIPT_DIR / script)], cwd=PROJECT_DIR)
        if result.returncode != 0:
            failures.append(label)
            print(f"  !! {label} failed (exit {result.returncode})")

    print("\n" + "=" * 50)
    if failures:
        print(f"Visuals finished with errors in: {', '.join(failures)}")
        return 1
    print("All visuals rebuilt successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
