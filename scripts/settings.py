"""Project-wide settings for the model portfolio.

Everything that defines the demo portfolio lives here, so the pipeline and the
dashboard read the same start date, targets and data locations.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
CSV_DIR = PROJECT_DIR / "csv"
RAW_DIR = PROJECT_DIR / "data" / "raw"

# Market-data cache: when these files exist the pipeline runs fully offline.
PRICE_CACHE = RAW_DIR / "raw_prices_daily.csv"
DIVIDEND_CACHE = RAW_DIR / "dividends.csv"
HICP_CACHE = RAW_DIR / "spain_hicp.csv"

# ---------------------------------------------------------------- model portfolio
START_DATE = "2020-01-02"        # first trading day of 2020
INITIAL_DEPOSIT_EUR = 100_000.0
REBALANCE_MONTHS = (1, 5, 9)     # every 4 months: first trading day of Jan, May, Sep

CHART_START = "2020-01-01"       # first month shown on monthly charts
HICP_START = "2019-12"           # inflation base month (month before the start)

# Target weights of the whole portfolio, and how each holding is classified.
# local ticker: (weight, yahoo ticker, quote ccy, order ccy, category, asset_type, country, sector)
MODEL = {
    "JPY":  (1 / 3, "JPYEUR=X", "EUR", "EUR", "Defensive", "Cash",  "Japan",     "Cash"),
    "GOLD": (1 / 3, "GC=F",     "USD", "EUR", "Defensive", "Gold",  "Commodity", "Commodity"),
    "FXI":  (1 / 6, "FXI",      "USD", "USD", "Offensive", "Stock", "China",     "Emerging Markets"),
    "QDVF": (1 / 6, "QDVF.DE",  "EUR", "EUR", "Offensive", "Stock", "USA",       "Energy"),
}

# Index benchmarks (pulled from the cache, or live from Yahoo when no cache).
INDEX_BENCHMARKS = {"S&P 500": "^GSPC", "MSCI World": "IWDA.AS"}
BOND_BENCHMARK_CANDIDATES = ["AGGH.AS", "EUNA.DE", "IEAG.AS"]  # bond leg of the 60/40
