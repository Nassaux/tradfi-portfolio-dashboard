#!/usr/bin/env python3
"""Export a static copy of the dashboard to docs/ (for GitHub Pages).

    python scripts/export_static.py

Writes docs/index.html (the dashboard page in static mode), docs/data.json
(the payload the local server would serve) and docs/plotly.min.js.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
import compute  # noqa: E402

DOCS = ROOT / "docs"


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    payload = compute.build_payload()
    (DOCS / "data.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    html = html.replace("<head>", "<head>\n<script>window.STATIC_MODE = true;</script>", 1)
    html = html.replace('src="/plotly.min.js"', 'src="plotly.min.js"')  # relative for Pages
    (DOCS / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(ROOT / "dashboard" / "plotly.min.js", DOCS / "plotly.min.js")
    (DOCS / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Static dashboard written to {DOCS}")


if __name__ == "__main__":
    main()
