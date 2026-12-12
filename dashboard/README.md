# Dashboard — local server

Interactive localhost dashboard for the portfolio. Live Plotly charts,
collapsible sections, and a **Refresh** button that re-pulls market prices.

## Run it

```bash
python dashboard/server.py
```

Opens `http://127.0.0.1:8765/` in your browser automatically.

- `--port 9000`  use a different port
- `--no-open`    don't auto-open the browser

Stop with `Ctrl+C`.

## What each part does

- **Header (never collapses)** — Current Holdings, ROI, PnL, Dividends, ROI annualized.
- **Hide amounts** button — masks every € / $ figure to `€•••` (KPIs, holdings
  table, month stats, chart € axes, hovers, and €-value bar labels) while keeping
  all %, weights, quantities, and chart shapes — the interactive equivalent of the
  shareable PNGs. The state is remembered across reloads (localStorage), and if it's
  on when you Export PDF, the PDF is masked too (saved with a `_hidden` suffix).
- **Refresh prices** button — runs `scripts/run_portfolio_update.py --no-visuals`,
  which rebuilds the price CSVs (from the market-data cache in `data/raw/`, or
  from Yahoo with `--live`), the enriched snapshot, the by-* group tables,
  `monthly_profit_margin.csv` and the holdings evolution, then recomputes the
  payload. The sections you had open stay open and their charts redraw.
- **Export PDF** button — renders the whole dashboard (all sections expanded, in a
  print-friendly light theme) to a timestamped PDF in
  `output/dashboard_pdfs/` (`portfolio_dashboard_YYYY-MM-DD_HHMM.pdf`) and also
  downloads it in the browser. Uses headless Chrome/Edge (auto-detected — no extra
  install); takes a few seconds. In the PDF each chart is snapshotted to a static
  image (live Plotly SVG doesn't survive Chrome's paged print), pie labels move
  inside with a legend, and bar value labels move inside the bars — so nothing
  clips at the page edge.
- Sections you can open/close: Conclusions · Allocation & Returns Over Time
  (value or time-weighted return, nominal or after inflation) · Strategy & Risk
  Comparison · Monthly Returns Heatmap · Rebalancing · Portfolio vs Benchmarks ·
  Taxes (Spain) · Dividends (when holdings pay any) · Holdings data table · Trades ·
  Current Month Statistics.
- Add `?open=all` to the URL to expand every section at once (handy for printing).

## Editing

- **Friendly asset names** live in `dashboard/names.csv` (`ticker,name`). Edit and
  reload the page — no restart needed.
- Numbers are recomputed from the CSVs on every page load, reusing the vetted
  functions in `scripts/build_visuals.py` (same cost-basis / PnL / ROI convention
  as the PNG dashboards). Table PnL comes from the cost-basis ledger, so it can
  differ from the spreadsheet's figures.

### Benchmarks

Every benchmark gets the same deposits on the same dates as the portfolio:

- **Market benchmarks**: accumulating UCITS funds a Spanish investor can buy, MSCI World
  (`IWDA.AS`), S&P 500 (`SXR8.DE`), euro government bonds (`VGEA.DE`) and a euro
  money-market fund (`XEON.DE`), plus a 60/40 mix of MSCI World and EUR-hedged global
  bonds, Browne's permanent portfolio and the same holdings bought on day one and never
  rebalanced. Read from `data/raw/` (or live from Yahoo when `LIVE_DATA=1`). A green
  bar shows the last quote date per index, or a red warning if the data is missing.

### Current-month dating

All monthly charts (profit evolution, sleeves, sectors, benchmarks) end at the
**last real data date**, not the future month-end. A `resample("ME")` labels the
current partial month at its month-END (e.g. an early-July point at `2026-07-31`),
which made an early-July value plot "as if we're in August" and left the benchmark
lines flat for the rest of the month. The month-end resamples in
`build_visuals.monthly_pnl_series`, `build_visuals.build_sector_monthly_margin`,
and `run_portfolio_update.build_monthly_margin` now clamp that final label to the
real last data date. Completed months keep their true month-end (June's point is
June's close — correct).

## Files

- `server.py`   — stdlib HTTP server (no Flask). Routes: `/`, `/data`, `/refresh`, `/pdf`, `/plotly.min.js`.
- `compute.py`  — builds the JSON payload from `csv/`.
- `index.html`  — the page (Plotly charts, collapsible sections).
- `names.csv`   — ticker → friendly name map.
- `plotly.min.js` — bundled locally so the page works offline.
