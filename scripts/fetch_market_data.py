#!/usr/bin/env python3
"""Download the market data cache used by the whole project (needs internet).

    python scripts/fetch_market_data.py

Writes data/raw/raw_prices_daily.csv, data/raw/dividends.csv and
data/raw/spain_hicp.csv. Everything else in the project then runs offline.
"""
from __future__ import annotations

import json
import urllib.request

import pandas as pd
import yfinance as yf

import settings as S

START = "2019-12-01"
EXTRA = {"EURUSD=X": "USD"} | {sym: "EUR" for sym in S.INDEX_BENCHMARKS.values()} | {S.LONG_BOND: "EUR"}


def closes(symbol: str) -> pd.Series:
    df = yf.download(symbol, start=START, progress=False, auto_adjust=False)
    if df.empty:
        return pd.Series(dtype=float)
    s = df["Close"]
    if isinstance(s, pd.DataFrame):
        s = s.iloc[:, 0]
    return s.dropna()


# every holding of the model, its variants and Browne's portfolio
ALL_HOLDINGS = S.HOLDINGS | S.CHF_HOLDINGS | S.TILT_HOLDINGS | S.BROWNE_HOLDINGS


def main() -> None:
    S.RAW_DIR.mkdir(parents=True, exist_ok=True)
    tickers = {h.yahoo: h.quote for h in ALL_HOLDINGS.values()} | EXTRA
    rows, report = [], []
    for sym, ccy in tickers.items():
        s = closes(sym)
        report.append((sym, len(s)))
        rows += [{"date": d.date(), "yahoo_ticker": sym, "close": float(v), "currency": ccy} for d, v in s.items()]
    for sym in S.BOND_BENCHMARK_CANDIDATES:  # first bond ETF with history back to 2020
        s = closes(sym)
        if len(s) and s.index.min() <= pd.Timestamp("2020-01-31"):
            report.append((sym, len(s)))
            rows += [{"date": d.date(), "yahoo_ticker": sym, "close": float(v), "currency": "EUR"} for d, v in s.items()]
            break
    pd.DataFrame(rows).to_csv(S.PRICE_CACHE, index=False)

    divs = []
    for tk, h in ALL_HOLDINGS.items():
        if h.asset_type not in ("Stock", "Bond"):
            continue
        d = yf.Ticker(h.yahoo).dividends
        divs += [{"date": i.date(), "yahoo_ticker": h.yahoo, "amount_per_share": float(v), "currency": h.quote}
                 for i, v in d.items() if i.tz_localize(None) >= pd.Timestamp(START)]
    pd.DataFrame(divs, columns=["date", "yahoo_ticker", "amount_per_share", "currency"]).to_csv(S.DIVIDEND_CACHE, index=False)

    url = ("https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"
           f"prc_hicp_midx?format=JSON&geo=ES&coicop=CP00&unit=I15&sinceTimePeriod={S.HICP_START}&lang=EN")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.load(urllib.request.urlopen(req, timeout=30))
    inv = {pos: per for per, pos in d["dimension"]["time"]["category"]["index"].items()}
    hicp = pd.DataFrame(sorted((inv[int(k)], v) for k, v in d["value"].items()), columns=["month", "hicp"])
    hicp.to_csv(S.HICP_CACHE, index=False)

    for sym, n in report:
        print(f"  {sym:10s} {n:5d} daily closes")
    print(f"  dividends: {len(divs)} payments · Spain HICP: {len(hicp)} months")


if __name__ == "__main__":
    main()
