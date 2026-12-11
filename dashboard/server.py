#!/usr/bin/env python3
"""
Local dashboard server for the TradFi portfolio.

    python dashboard/server.py            # serve on http://127.0.0.1:8765
    python dashboard/server.py --port 9000

Routes
    GET  /            -> the dashboard page (index.html)
    GET  /data        -> current portfolio payload as JSON (computed from CSVs)
    POST /refresh     -> run the FULL pipeline (re-pull prices via
                         run_portfolio_update.py), then return a fresh payload.
                         This is what the "Refresh" button calls; it needs
                         internet and takes ~30-90s.
    POST /pdf         -> render the fully-expanded dashboard to a PDF via headless
                         Chrome/Edge, save it to output/, and return the bytes for
                         download. This is what the "Export PDF" button calls.

Pure standard library (http.server) — no Flask needed. Recompute happens per
request, so edits to names.csv or the CSVs show up on the next load.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import traceback
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DASHBOARD_DIR = Path(__file__).parent
PROJECT_DIR = DASHBOARD_DIR.parent
# Exported PDFs get their own folder, not dumped directly into output/.
PDF_DIR = PROJECT_DIR / "output" / "dashboard_pdfs"
sys.path.insert(0, str(DASHBOARD_DIR))

import compute  # noqa: E402
import trade_entry  # noqa: E402

# Serialize refreshes so two clicks can't run the pipeline concurrently.
_REFRESH_LOCK = threading.Lock()
# Serialize PDF renders (each spins up a headless browser).
_PDF_LOCK = threading.Lock()
# Serialize ledger writes so two form submits can't append at once.
_WRITE_LOCK = threading.Lock()


def find_browser() -> str | None:
    """Locate a Chromium-family browser for headless PDF rendering (Chrome first,
    Edge as fallback). Returns the executable path or None."""
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    # macOS / Linux
    mac = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for c in mac:
        if Path(c).exists():
            return c
    import shutil
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def render_pdf(port: int, hide: bool = False) -> tuple[bool, str]:
    """Drive a headless browser to print the fully-expanded dashboard to a PDF in
    output/dashboard_pdfs/. Returns (ok, path_or_error). The page is loaded from
    this same server with ?open=all&print=1 (plus &hide=1 to mask € amounts) so
    every section is expanded and print-styled."""
    browser = find_browser()
    if not browser:
        return False, "No Chrome/Edge browser found for PDF export."
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    suffix = "_hidden" if hide else ""
    out_pdf = PDF_DIR / f"portfolio_dashboard_{stamp}{suffix}.pdf"
    url = f"http://127.0.0.1:{port}/?open=all&print=1" + ("&hide=1" if hide else "")
    # A throwaway profile dir avoids clobbering the user's real Chrome session.
    import tempfile
    with tempfile.TemporaryDirectory() as prof:
        cmd = [
            browser, "--headless=new", "--disable-gpu", "--no-sandbox",
            f"--user-data-dir={prof}",
            "--no-pdf-header-footer",
            # give Plotly time to draw every chart AND snapshot them to static PNGs
            # (preparePrint) before capture; virtual time waits on our timers/promises.
            "--virtual-time-budget=25000",
            "--run-all-compositor-stages-before-draw",
            f"--print-to-pdf={out_pdf}",
            url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            return False, "PDF render timed out."
    if out_pdf.exists() and out_pdf.stat().st_size > 1000:
        return True, str(out_pdf)
    return False, f"PDF not produced. {(proc.stderr or '')[-500:]}"


def run_full_update() -> tuple[bool, str]:
    """Re-pull prices + rebuild CSVs via scripts/run_portfolio_update.py.
    Returns (ok, combined_output_tail)."""
    cmd = [sys.executable, str(PROJECT_DIR / "scripts" / "run_portfolio_update.py"),
           "--no-visuals"]  # dashboard draws its own charts; skip PNG rebuild for speed
    try:
        proc = subprocess.run(
            cmd, cwd=PROJECT_DIR, capture_output=True, text=True, timeout=600
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0, out[-4000:]
    except subprocess.TimeoutExpired:
        return False, "Update timed out after 600s."
    except Exception as e:  # noqa: BLE001
        return False, f"Update failed to launch: {e}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def do_GET(self):
        route = self.path.split("?", 1)[0]  # ignore query string for routing
        if route in ("/", "/index.html"):
            html = (DASHBOARD_DIR / "index.html").read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
        elif route == "/plotly.min.js":
            js = (DASHBOARD_DIR / "plotly.min.js").read_bytes()
            self._send(200, js, "application/javascript")
        elif route == "/data":
            try:
                self._json(200, compute.build_payload())
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
        elif route == "/cash":
            # current EUR/USD cash balances (for the Add-trade form's "available"
            # hint + funding validation). No network, cheap.
            try:
                self._json(200, {"cash": trade_entry.cash_balances()})
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
        elif route == "/entries":
            # tool-created transactions (editable/deletable), newest first.
            try:
                self._json(200, {"entries": trade_entry.list_entries()})
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
        elif route == "/export_orders":
            # The full orders ledger as a download, in the ORIGINAL 12-column
            # format (internal entry_id column dropped) so it's portable. Also
            # saves a dated copy into csv/ for convenience.
            try:
                data = trade_entry.clean_csv_bytes()
                saved = trade_entry.export_clean_csv()  # dated copy in csv/
                fname = f"orders_export_{datetime.now().strftime('%Y-%m-%d')}.csv"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("X-Saved-To", str(saved))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
        else:
            self._send(404, b"Not found", "text/plain")

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_POST(self):
        route = self.path.split("?", 1)[0]
        if route == "/add_entry":
            # Append one hand-entered trade or dividend to the orders ledger as
            # proper double-entry rows, patch the enriched snapshot, then return a
            # fresh (no-network) payload so the whole dashboard updates in place.
            if not _WRITE_LOCK.acquire(blocking=False):
                self._json(409, {"error": "Another entry is being saved."})
                return
            try:
                b = self._read_json_body()
                kind = b.pop("kind", "")
                written = trade_entry.add_entry(kind, **b)
                payload = compute.build_payload()
                payload["added"] = written
                payload["cash"] = trade_entry.cash_balances()
                self._json(200, payload)
            except ValueError as e:  # user-facing validation / blocked buy
                self._json(400, {"error": str(e)})
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
            finally:
                _WRITE_LOCK.release()
            return
        if route == "/delete_entry":
            # Remove a tool-created transaction (all its double-entry rows) and
            # reverse its snapshot effect, then return a fresh payload.
            if not _WRITE_LOCK.acquire(blocking=False):
                self._json(409, {"error": "Another entry is being saved."})
                return
            try:
                b = self._read_json_body()
                res = trade_entry.delete_entry(b.get("entry_id", ""))
                payload = compute.build_payload()
                payload["deleted"] = res
                payload["cash"] = trade_entry.cash_balances()
                payload["entries"] = trade_entry.list_entries()
                self._json(200, payload)
            except ValueError as e:
                self._json(400, {"error": str(e)})
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
            finally:
                _WRITE_LOCK.release()
            return
        if route == "/edit_entry":
            # Reverse+remove the old transaction, write the new values fresh
            # (rolled back atomically if the new values fail validation).
            if not _WRITE_LOCK.acquire(blocking=False):
                self._json(409, {"error": "Another entry is being saved."})
                return
            try:
                b = self._read_json_body()
                eid = b.pop("entry_id", "")
                kind = b.pop("kind", "")
                res = trade_entry.edit_entry(eid, kind, **b)
                payload = compute.build_payload()
                payload["added"] = res
                payload["cash"] = trade_entry.cash_balances()
                payload["entries"] = trade_entry.list_entries()
                self._json(200, payload)
            except ValueError as e:
                self._json(400, {"error": str(e)})
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
            finally:
                _WRITE_LOCK.release()
            return
        if route == "/refresh":
            if not _REFRESH_LOCK.acquire(blocking=False):
                self._json(409, {"error": "A refresh is already running."})
                return
            try:
                ok, log = run_full_update()
                if not ok:
                    self._json(500, {"error": "Price update failed.", "log": log})
                    return
                payload = compute.build_payload()
                payload["_refresh_log"] = log[-800:]
                self._json(200, payload)
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
            finally:
                _REFRESH_LOCK.release()
        elif route == "/pdf":
            if not _PDF_LOCK.acquire(blocking=False):
                self._json(409, {"error": "A PDF export is already running."})
                return
            try:
                port = getattr(self.server, "dashboard_port", 8765)
                hide = "hide=1" in (self.path.split("?", 1)[1] if "?" in self.path else "")
                ok, result = render_pdf(port, hide=hide)
                if not ok:
                    self._json(500, {"error": result})
                    return
                pdf_path = Path(result)
                data = pdf_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{pdf_path.name}"')
                self.send_header("X-Saved-To", str(pdf_path))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception:  # noqa: BLE001
                self._json(500, {"error": traceback.format_exc()})
            finally:
                _PDF_LOCK.release()
        else:
            self._send(404, b"Not found", "text/plain")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="don't auto-open a browser")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}/"
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.dashboard_port = args.port  # so the /pdf route can self-reference this server
    print(f"TradFi dashboard running at {url}")
    print("  (Refresh button re-pulls market prices — needs internet.)")
    print("  (Export PDF renders the dashboard to output/ via headless Chrome/Edge.)")
    print("  Press Ctrl+C to stop.")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
