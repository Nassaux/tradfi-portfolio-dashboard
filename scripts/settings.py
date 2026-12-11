"""Project-wide settings for the model portfolio.

Everything that defines the demo portfolio lives here, so the pipeline and the
dashboard read the same start date, targets and data locations.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pandas as pd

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


class Holding(NamedTuple):
    yahoo: str          # Yahoo Finance symbol
    quote: str          # currency the symbol is quoted in
    ccy: str            # currency the position is bought and held in
    category: str       # Defensive / Offensive
    asset_type: str     # Bond / Cash / Gold / Stock
    country: str
    sector: str
    sleeve: str         # rebalancing sleeve: Cash / Gold / Stocks
    withholding: float = 0.0   # tax withheld at source on distributions


# The model: Browne's permanent portfolio without the bonds. A third each in gold,
# cash (a euro money-market fund) and world stocks, every holding the plain
# representative of its asset class, so nothing is picked with hindsight.
HOLDINGS = {
    "GOLD": Holding("GC=F", "USD", "EUR", "Defensive", "Gold", "Commodity", "Commodity", "Gold"),
    "MMF": Holding("XEON.DE", "EUR", "EUR", "Defensive", "Money market", "Eurozone", "Cash", "Cash"),
    "WORLD": Holding("IWDA.AS", "EUR", "EUR", "Offensive", "Stock", "World", "Equities", "Stocks"),
}
TARGETS = [(START_DATE, {"GOLD": 1 / 3, "MMF": 1 / 3, "WORLD": 1 / 3})]

# Variants: the same rule with one sleeve swapped.
CHF_LABEL = "Cash in Swiss francs"
CHF_HOLDINGS = {
    "GOLD": HOLDINGS["GOLD"],
    "CHF": Holding("CHFEUR=X", "EUR", "EUR", "Defensive", "Cash", "Switzerland", "Cash", "Cash"),
    "WORLD": HOLDINGS["WORLD"],
}
CHF_TARGETS = [(START_DATE, {"GOLD": 1 / 3, "CHF": 1 / 3, "WORLD": 1 / 3})]

TILT_LABEL = "China + US energy stocks (hindsight)"
TILT_HOLDINGS = {
    "GOLD": HOLDINGS["GOLD"],
    "MMF": HOLDINGS["MMF"],
    "FXI": Holding("FXI", "USD", "USD", "Offensive", "Stock", "China", "Equities", "Stocks", 0.15),
    "QDVF": Holding("QDVF.DE", "EUR", "EUR", "Offensive", "Stock", "USA", "Energy", "Stocks"),
}
TILT_TARGETS = [(START_DATE, {"GOLD": 1 / 3, "MMF": 1 / 3, "FXI": 1 / 6, "QDVF": 1 / 6})]


# ---------------------------------------------------------------- Browne's permanent portfolio
# The rule the model starts from (Harry Browne, late 1960s): 25% each in stocks, long-term
# government bonds, cash and gold, back to 25% every January. Here in euros, with
# accumulating UCITS funds a Spanish investor can buy.
BROWNE_LABEL = "Permanent portfolio (Browne)"
LONG_BOND = "DBXF.DE"            # Xtrackers II Eurozone Government Bond 15-30 UCITS ETF 1C
BROWNE_HOLDINGS = {
    "WORLD": HOLDINGS["WORLD"],
    "LONGBOND": Holding(LONG_BOND, "EUR", "EUR", "Defensive", "Bond", "Eurozone", "Government Bonds", "Bonds"),
    "MMF": HOLDINGS["MMF"],
    "GOLD": HOLDINGS["GOLD"],
}
BROWNE_TARGETS = [(START_DATE, {tk: 0.25 for tk in BROWNE_HOLDINGS})]
BROWNE_REBALANCE_MONTHS = (1,)


def target_weights(date, targets=None) -> dict[str, float]:
    """Target weight of every holding on `date` (0 for holdings not in the mix)."""
    targets = targets or TARGETS
    date = pd.Timestamp(date)
    active = targets[0][1]
    for start, weights in targets:
        if date >= pd.Timestamp(start):
            active = weights
    return {tk: active.get(tk, 0.0) for tk in HOLDINGS}


CURRENT_TARGETS = target_weights(pd.Timestamp.max.normalize())

# Index benchmarks: accumulating UCITS ETFs in EUR a Spanish investor can buy
# (pulled from the cache, or live from Yahoo when no cache).
INDEX_BENCHMARKS = {
    "MSCI World": "IWDA.AS",                 # iShares Core MSCI World (Acc)
    "S&P 500": "SXR8.DE",                    # iShares Core S&P 500 (Acc)
    "Euro government bonds": "VGEA.DE",      # Vanguard Eurozone Govt Bond (Acc)
    "Cash (money market)": "XEON.DE",        # Xtrackers EUR overnight rate (Acc)
}
BOND_BENCHMARK_CANDIDATES = ["AGGH.AS", "EUNA.DE", "IEAG.AS"]  # bond leg of the 60/40
