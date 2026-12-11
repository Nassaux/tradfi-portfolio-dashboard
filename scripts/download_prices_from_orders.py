#!/usr/bin/env python3
"""
Download daily prices for tickers found in orders_clean_adjusted_with_div.csv,
resolve local ticker names to Yahoo Finance symbols, and convert prices to the
order currency (EUR or USD).

Offline mode: when data/raw/raw_prices_daily.csv exists (see settings.py) prices
are read from that cache instead of Yahoo, so the whole pipeline runs without
internet. Pass --live to ignore the cache.

Usage:
  python download_prices_from_orders.py
  python download_prices_from_orders.py --orders-file orders_clean_adjusted_with_div.csv \
      --ticker-map-file ticker_mapping.csv --output-file daily_prices_from_orders.csv
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd

import settings

try:
    import yfinance as yf
except ImportError:  # offline use only needs the cache
    yf = None


DEFAULT_TICKER_MAP: Dict[str, Dict[str, str]] = {
    # local_ticker: {"yahoo_ticker": "...", "quote_currency": "..."}
    "GOLD": {"yahoo_ticker": "GC=F", "quote_currency": "USD"},
    "JPY": {"yahoo_ticker": "JPYEUR=X", "quote_currency": "EUR"},
}
# Holdings of the model portfolio (settings.HOLDINGS)
DEFAULT_TICKER_MAP.update({
    tk: {"yahoo_ticker": h.yahoo, "quote_currency": h.quote} for tk, h in settings.HOLDINGS.items()
})

PRICE_CACHE: Dict[str, pd.Series] = {}


def load_price_cache(path: Path) -> None:
    """Fill PRICE_CACHE (yahoo symbol -> close series) from the long-format cache."""
    raw = pd.read_csv(path, parse_dates=["date"])
    for sym, g in raw.groupby("yahoo_ticker"):
        s = g.set_index("date")["close"].astype(float).sort_index()
        s.name = "close"
        PRICE_CACHE[sym] = s

# Exchanges commonly needed for EU-listed instruments when local tickers differ.
EU_SUFFIX_CANDIDATES = [
    "",
    ".DE",
    ".PA",
    ".AS",
    ".MI",
    ".L",
    ".SW",
    ".MC",
    ".BR",
    ".LS",
    ".HE",
    ".VI",
    ".ST",
    ".CO",
    ".OL",
    ".IR",
    ".F",
]

# Known symbol-level currency hints to avoid repeated API metadata calls.
KNOWN_QUOTE_CURRENCY = {
    "GC=F": "USD",
    "JPYEUR=X": "EUR",
    "EURUSD=X": "USD",
    "USDEUR=X": "EUR",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--orders-file",
        default="csv/orders_clean_adjusted_with_div.csv",
        help="Path to orders CSV.",
    )
    parser.add_argument(
        "--ticker-map-file",
        default="csv/ticker_mapping.csv",
        help="Optional mapping CSV with columns: local_ticker,yahoo_ticker,quote_currency",
    )
    parser.add_argument(
        "--start-date",
        default="2019-12-01",
        help="Start date (YYYY-MM-DD), default 2019-12-01.",
    )
    parser.add_argument(
        "--end-date",
        default=dt.date.today().isoformat(),
        help="End date (YYYY-MM-DD), default today.",
    )
    parser.add_argument(
        "--output-file",
        default="csv/daily_prices_from_orders.csv",
        help="Output CSV path.",
    )
    parser.add_argument(
        "--unresolved-file",
        default="csv/unresolved_tickers.csv",
        help="CSV path for unresolved local tickers.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Download from Yahoo even when the local price cache exists.",
    )
    return parser.parse_args()


def normalize_ccy(value: Optional[str]) -> Optional[str]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    ccy = str(value).strip().upper()
    if ccy == "GBX":
        return "GBP"
    if ccy == "EURC":
        return "EUR"
    return ccy


def load_user_mapping(path: Path) -> Dict[str, Dict[str, str]]:
    if not path.exists():
        return {}
    mapping_df = pd.read_csv(path)
    required = {"local_ticker", "yahoo_ticker", "quote_currency"}
    missing = required - set(mapping_df.columns)
    if missing:
        raise ValueError(f"{path} missing required columns: {sorted(missing)}")

    out: Dict[str, Dict[str, str]] = {}
    for _, row in mapping_df.iterrows():
        local = str(row["local_ticker"]).strip().upper()
        yahoo = str(row["yahoo_ticker"]).strip()
        quote = normalize_ccy(row["quote_currency"])
        if local and yahoo and quote:
            out[local] = {"yahoo_ticker": yahoo, "quote_currency": quote}
    return out


def download_close_series(symbol: str, start_date: str, end_date: str) -> pd.Series:
    if PRICE_CACHE:
        s = PRICE_CACHE.get(symbol, pd.Series(dtype=float))
        return s[(s.index >= pd.to_datetime(start_date)) & (s.index <= pd.to_datetime(end_date))]
    if yf is None:
        raise RuntimeError("yfinance is not installed and no price cache was found.")
    end_plus_one = (pd.to_datetime(end_date) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    hist = yf.download(
        symbol,
        start=start_date,
        end=end_plus_one,
        auto_adjust=False,
        progress=False,
        interval="1d",
    )
    if hist.empty:
        return pd.Series(dtype=float)
    series: pd.Series | pd.DataFrame
    if isinstance(hist.columns, pd.MultiIndex):
        try:
            close_block = hist.xs("Close", axis=1, level=0)
        except Exception:
            return pd.Series(dtype=float)
        if isinstance(close_block, pd.DataFrame):
            if close_block.shape[1] == 0:
                return pd.Series(dtype=float)
            series = close_block.iloc[:, 0]
        else:
            series = close_block
    else:
        if "Close" not in hist.columns:
            return pd.Series(dtype=float)
        series = hist["Close"]
        if isinstance(series, pd.DataFrame):
            if series.shape[1] == 0:
                return pd.Series(dtype=float)
            series = series.iloc[:, 0]

    series = pd.to_numeric(series, errors="coerce")
    series.index = pd.to_datetime(series.index).tz_localize(None)
    series.name = "close"
    return series.dropna()


def infer_quote_currency(symbol: str) -> Optional[str]:
    symbol = symbol.strip()
    if symbol in KNOWN_QUOTE_CURRENCY:
        return KNOWN_QUOTE_CURRENCY[symbol]

    if symbol.endswith("=X") and len(symbol.split("=")[0]) == 6:
        pair = symbol.split("=")[0].upper()
        return pair[3:6]

    try:
        tk = yf.Ticker(symbol)
        ccy = getattr(tk, "fast_info", {}).get("currency")
        if not ccy:
            ccy = (tk.info or {}).get("currency")
        return normalize_ccy(ccy)
    except Exception:
        return None


def build_candidates(local_ticker: str) -> list[str]:
    base = local_ticker.upper()
    return [base + suffix for suffix in EU_SUFFIX_CANDIDATES]


def resolve_symbol(
    local_ticker: str,
    expected_order_ccy: str,
    merged_mapping: Dict[str, Dict[str, str]],
    start_date: str,
    end_date: str,
) -> Tuple[Optional[str], Optional[str], str]:
    local = local_ticker.upper()
    expected = expected_order_ccy.upper()

    # Cash currencies that should be represented as constant 1.0 in own currency.
    if local in {"EUR", "EURO"}:
        return None, "EUR", "constant_cash"
    if local == "USD":
        return None, "USD", "constant_cash"

    if local in merged_mapping:
        symbol = merged_mapping[local]["yahoo_ticker"]
        quote = normalize_ccy(merged_mapping[local]["quote_currency"])
        return symbol, quote, "manual_map"

    fallback_candidate: Optional[tuple[str, str]] = None
    for candidate in build_candidates(local):
        series = download_close_series(candidate, start_date, end_date)
        if series.empty:
            continue
        quote = infer_quote_currency(candidate)
        if quote is None:
            quote = expected
        # Prefer first candidate quoted in expected currency and stop probing.
        if quote.upper() == expected:
            return candidate, quote, "auto_resolve"
        # Keep first valid as fallback if no expected-currency candidate is found.
        if fallback_candidate is None:
            fallback_candidate = (candidate, quote)

    if fallback_candidate is not None:
        candidate, quote = fallback_candidate
        return candidate, quote, "auto_resolve"

    return None, None, "unresolved"


def get_eurusd_series(start_date: str, end_date: str) -> pd.Series:
    series = download_close_series("EURUSD=X", start_date, end_date)
    if series.empty:
        raise RuntimeError("Could not download EURUSD=X series required for EUR/USD conversion.")
    return series


def convert_series_to_order_ccy(
    price_series: pd.Series,
    quote_ccy: str,
    order_ccy: str,
    eurusd_series: pd.Series,
) -> Tuple[pd.Series, str]:
    quote = quote_ccy.upper()
    target = order_ccy.upper()

    if quote == target:
        return price_series, "none"

    fx = eurusd_series.reindex(price_series.index).ffill().bfill()

    if quote == "USD" and target == "EUR":
        return price_series / fx, "EURUSD=X (USD->EUR)"
    if quote == "EUR" and target == "USD":
        return price_series * fx, "EURUSD=X (EUR->USD)"

    raise ValueError(f"Unsupported conversion: {quote} -> {target}")


def main() -> None:
    args = parse_args()
    if not args.live and settings.PRICE_CACHE.exists():
        load_price_cache(settings.PRICE_CACHE)
        if args.end_date is None or args.end_date == dt.date.today().isoformat():
            args.end_date = max(s.index.max() for s in PRICE_CACHE.values()).strftime("%Y-%m-%d")
        print(f"Using cached prices from {settings.PRICE_CACHE} (pass --live to re-download)")

    orders_path = Path(args.orders_file)
    map_path = Path(args.ticker_map_file)
    output_path = Path(args.output_file)
    unresolved_path = Path(args.unresolved_file)

    orders = pd.read_csv(orders_path)
    for col in ["ticker", "currency"]:
        if col not in orders.columns:
            raise ValueError(f"Column '{col}' not found in {orders_path}")

    orders["ticker"] = orders["ticker"].astype(str).str.strip().str.upper()
    orders["currency"] = orders["currency"].astype(str).str.strip().str.upper()

    # Keep only currencies we were asked to support in output representation.
    pairs = (
        orders.loc[orders["currency"].isin(["EUR", "USD"]), ["ticker", "currency"]]
        .drop_duplicates()
        .rename(columns={"currency": "order_currency"})
        .sort_values(["ticker", "order_currency"])
        .reset_index(drop=True)
    )

    user_map = load_user_mapping(map_path)
    merged_map = {**DEFAULT_TICKER_MAP, **user_map}

    eurusd = get_eurusd_series(args.start_date, args.end_date)

    results = []
    unresolved = []
    symbol_price_cache: Dict[str, pd.Series] = {}

    for _, pair in pairs.iterrows():
        local_ticker = pair["ticker"]
        order_ccy = pair["order_currency"]

        symbol, quote_ccy, source = resolve_symbol(
            local_ticker=local_ticker,
            expected_order_ccy=order_ccy,
            merged_mapping=merged_map,
            start_date=args.start_date,
            end_date=args.end_date,
        )

        if source == "unresolved" or quote_ccy is None:
            unresolved.append({"ticker": local_ticker, "order_currency": order_ccy})
            continue

        if source == "constant_cash":
            date_index = pd.date_range(
                pd.to_datetime(args.start_date),
                pd.to_datetime(args.end_date),
                freq="D",
            )
            price_quote = pd.Series(1.0, index=date_index, name="price_quote_ccy")
        else:
            if symbol not in symbol_price_cache:
                symbol_price_cache[symbol] = download_close_series(
                    symbol, args.start_date, args.end_date
                )
            price_quote = symbol_price_cache[symbol]

        if price_quote.empty:
            unresolved.append({"ticker": local_ticker, "order_currency": order_ccy})
            continue

        try:
            price_order, fx_used = convert_series_to_order_ccy(
                price_series=price_quote,
                quote_ccy=quote_ccy,
                order_ccy=order_ccy,
                eurusd_series=eurusd,
            )
        except ValueError:
            unresolved.append({"ticker": local_ticker, "order_currency": order_ccy})
            continue

        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(price_order.index).normalize(),
                "ticker": local_ticker,
                "order_currency": order_ccy,
                "yahoo_ticker": symbol if symbol is not None else local_ticker,
                "quote_currency": quote_ccy,
                "price_quote_ccy": pd.to_numeric(price_quote, errors="coerce").to_numpy(),
                "price_order_currency": pd.to_numeric(price_order, errors="coerce").to_numpy(),
                "fx_used": fx_used,
                "resolution_source": source,
            }
        )
        results.append(frame)

    if results:
        out = pd.concat(results, ignore_index=True)
        out["date"] = pd.to_datetime(out["date"])
        out = out.sort_values(["date", "ticker", "order_currency"]).reset_index(drop=True)
        out.to_csv(output_path, index=False)
    else:
        pd.DataFrame(
            columns=[
                "date",
                "ticker",
                "order_currency",
                "yahoo_ticker",
                "quote_currency",
                "price_quote_ccy",
                "price_order_currency",
                "fx_used",
                "resolution_source",
            ]
        ).to_csv(output_path, index=False)

    if unresolved:
        pd.DataFrame(unresolved).drop_duplicates().to_csv(unresolved_path, index=False)
    else:
        pd.DataFrame(columns=["ticker", "order_currency"]).to_csv(unresolved_path, index=False)

    print(f"Saved price file: {output_path}")
    print(f"Saved unresolved tickers: {unresolved_path}")
    if unresolved:
        print("Some tickers require manual mapping. Fill ticker_mapping.csv and rerun.")


if __name__ == "__main__":
    main()
