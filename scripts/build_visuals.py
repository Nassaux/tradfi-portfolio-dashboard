#!/usr/bin/env python3
"""
Build two summary visuals from the pipeline CSV outputs:

  1) output/visual_holdings_dashboard.png
       - KPI header: total holdings (EUR), ROI (%), PnL ($)
       - Pie charts: allocation by asset_type and by category
       - Bar charts (with stacked green/red PnL): by country, sector, ticker

  2) output/visual_evolution.png
       - Monthly profit margin (total / defensive / offensive)  [existing chart]
       - Monthly profit margin by sector

Reads from csv/, writes PNGs to output/. No network access.
"""

from __future__ import annotations

import os
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import settings

SCRIPT_DIR = Path(__file__).parent
PROJECT_DIR = SCRIPT_DIR.parent
CSV_DIR = PROJECT_DIR / "csv"
# Set LIVE_DATA=1 to pull benchmarks / inflation from the internet instead of data/raw/.
LIVE_DATA = os.environ.get("LIVE_DATA") == "1"
OUTPUT_DIR = PROJECT_DIR / "output"

GREEN = "#2e9e5b"
RED = "#d1495b"
BLUE = "#3a6ea5"
GREY = "#9aa0a6"

# Categories in the orders file that are bookkeeping, not real positions.
NON_POSITION_CATEGORIES = {"cash movement", "cash deposit"}


# --------------------------------------------------------------------------- #
# Data loading / derivation
# --------------------------------------------------------------------------- #
def latest_usd_to_eur(snapshot: pd.DataFrame) -> float:
    """Derive 1 USD in EUR from any USD position already converted in the snapshot."""
    usd = snapshot[snapshot["order_currency"] == "USD"]
    usd = usd[usd["holding_value_order_ccy"].abs() > 1e-9]
    if usd.empty:   # no USD position held: use the latest EUR/USD close from the cache
        if settings.PRICE_CACHE.exists():
            raw = pd.read_csv(settings.PRICE_CACHE)
            fx = raw.loc[raw["yahoo_ticker"] == "EURUSD=X"].sort_values("date")["close"]
            if len(fx):
                return float(1.0 / fx.iloc[-1])
        return 1.0
    ratio = usd["holding_value_eur"] / usd["holding_value_order_ccy"]
    return float(ratio.median())


def build_cost_basis(
    orders: pd.DataFrame, prices: pd.DataFrame, usd_now: float, fx_neutral: bool
) -> pd.DataFrame:
    """
    Per-ticker buy cost, sell proceeds and dividends (EUR).

    Follows the notebook's margin definition:
        PnL    = current_value + sell_proceeds + dividends - buy_cost
        margin = PnL / buy_cost

    `order_cost` is already signed in the source data (buys positive, sells
    negative), so we split by action rather than re-signing.

    FX convention for USD-currency rows:
      * fx_neutral=False -> convert each row at the USD->EUR rate on its date
        (true EUR economic result, includes currency gain/loss).
      * fx_neutral=True  -> convert every USD row at TODAY's rate (`usd_now`),
        stripping FX so the result is pure asset performance.
    """
    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["ticker"] = o["ticker"].astype(str).str.strip().str.upper()
    o["currency"] = o["currency"].astype(str).str.strip().str.upper()

    fx_usd_eur = _usd_eur_timeseries(prices)
    o = o.merge(fx_usd_eur, left_on="order_date", right_on="date", how="left")
    o["usd_in_eur"] = o["usd_in_eur"].ffill().bfill()

    rate = usd_now if fx_neutral else o["usd_in_eur"]
    o["order_cost_eur"] = np.where(o["currency"].eq("EUR"), o["order_cost"], o["order_cost"] * rate)

    real = o[~o["category"].str.lower().isin(NON_POSITION_CATEGORIES)]
    real = real.assign(
        buy_cost_eur=np.where(real["action"].eq("B"), real["order_cost_eur"], 0.0),
        # Sell rows carry negative order_cost; flip to a positive proceeds figure.
        sell_proceeds_eur=np.where(real["action"].eq("S"), -real["order_cost_eur"], 0.0),
    )
    cost = real.groupby("ticker", as_index=False)[["buy_cost_eur", "sell_proceeds_eur"]].sum()
    return cost


def total_dividends_eur(orders: pd.DataFrame, prices: pd.DataFrame, usd_now: float, fx_neutral: bool) -> float:
    """Dividends are logged on the EUR/USD cash ledgers (action DIV), not on the
    paying stock, so they are a portfolio-level credit. Convert USD divs at the
    chosen FX convention and sum."""
    d = orders[orders["action"].astype(str).str.upper() == "DIV"].copy()
    if d.empty:
        return 0.0
    d["order_date"] = pd.to_datetime(d["order_date"])
    d["currency"] = d["currency"].astype(str).str.upper()
    fx = _usd_eur_timeseries(prices)
    d = d.merge(fx, left_on="order_date", right_on="date", how="left")
    d["usd_in_eur"] = d["usd_in_eur"].ffill().bfill()
    rate = usd_now if fx_neutral else d["usd_in_eur"]
    d["eur"] = np.where(d["currency"].eq("EUR"), d["order_cost"], d["order_cost"] * rate)
    return float(d["eur"].sum())


def total_deposits_eur(orders: pd.DataFrame, prices: pd.DataFrame, usd_now: float, fx_neutral: bool) -> float:
    """Total capital the user funded into the account (DEP rows on the EUR/USD
    ledgers). This is the denominator for the 'return on invested capital' ROI
    used by the monthly profit-margin chart. `quantity` is the cash amount.

    fx_neutral=True converts USD deposits at today's rate (matches an FX-neutral
    view); False uses the historical rate at deposit time (true funded EUR)."""
    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["currency"] = o["currency"].astype(str).str.upper()
    o["ticker"] = o["ticker"].astype(str).str.upper()
    dep = o[(o["action"].astype(str).str.upper() == "DEP") & (o["ticker"].isin(["EUR", "USD"]))]
    if dep.empty:
        return 0.0
    fx = _usd_eur_timeseries(prices)
    dep = dep.merge(fx, left_on="order_date", right_on="date", how="left")
    dep["usd_in_eur"] = dep["usd_in_eur"].ffill().bfill()
    rate = usd_now if fx_neutral else dep["usd_in_eur"]
    eur = np.where(dep["currency"].eq("EUR"), dep["quantity"], dep["quantity"] * rate)
    return float(np.sum(eur))


def load_dividends_by_ticker(usd_now: float) -> pd.DataFrame:
    """Authoritative per-stock dividend list (csv/dividends_by_ticker.csv): date,
    ticker, amount, currency. USD amounts are converted to EUR at the LATEST FX
    rate (revalues as FX moves). Falls back to an empty frame if absent."""
    path = CSV_DIR / "dividends_by_ticker.csv"
    if not path.exists():
        return pd.DataFrame(columns=["date", "ticker", "amount", "currency", "eur"])
    d = pd.read_csv(path)
    d["date"] = pd.to_datetime(d["date"])
    d["ticker"] = d["ticker"].astype(str).str.strip().str.upper()
    d["currency"] = d["currency"].astype(str).str.strip().str.upper()
    d["eur"] = np.where(d["currency"].eq("EUR"), d["amount"], d["amount"] * usd_now)
    return d


def dividends_by_month(divs: pd.DataFrame) -> pd.DataFrame:
    """Monthly dividend income split by source currency (EUR vs USD-converted)."""
    if divs.empty:
        return pd.DataFrame(columns=["month", "eur_div", "usd_div_in_eur", "total"])
    d = divs.copy()
    d["month"] = d["date"].dt.to_period("M").dt.to_timestamp("M")
    d["eur_div"] = np.where(d["currency"].eq("EUR"), d["eur"], 0.0)
    d["usd_div_in_eur"] = np.where(d["currency"].eq("USD"), d["eur"], 0.0)
    g = d.groupby("month", as_index=False)[["eur_div", "usd_div_in_eur"]].sum()
    g["total"] = g["eur_div"] + g["usd_div_in_eur"]
    return g.sort_values("month")


def dividends_by_stock(divs: pd.DataFrame) -> pd.DataFrame:
    """Per-stock dividend totals (EUR), with source currency, sorted descending."""
    if divs.empty:
        return pd.DataFrame(columns=["ticker", "eur", "currency"])
    g = divs.groupby("ticker", as_index=False).agg(
        eur=("eur", "sum"),
        currency=("currency", lambda c: "/".join(sorted(set(c)))),
        n=("eur", "size"),
    )
    return g.sort_values("eur", ascending=False)


# Spain HICP all-items index (2015=100), hardcoded so the real-return line works
# OFFLINE. Refreshed from Eurostat when reachable. Last confirmed month below; any
# month after it is forward-filled (drawn dotted to flag it as an estimate).
def _load_hicp_cache() -> dict:
    """Spain HICP from data/raw/spain_hicp.csv (downloaded once from Eurostat)."""
    if not settings.HICP_CACHE.exists():
        return {}
    h = pd.read_csv(settings.HICP_CACHE)
    return {str(m): float(v) for m, v in zip(h["month"], h["hicp"])}


SPAIN_HICP = _load_hicp_cache()
# months after the last cached value are forward-filled estimates (dotted)
LAST_CONFIRMED_HICP_MONTH = max(SPAIN_HICP) if SPAIN_HICP else settings.HICP_START


def fetch_spain_hicp(start_month: str = settings.HICP_START) -> tuple[pd.Series, pd.Timestamp]:
    """Spain HICP monthly index (2015=100). Starts from the hardcoded SPAIN_HICP
    (offline-safe) and overlays any newer values from Eurostat's free API when
    reachable. Returns (series, last_confirmed_month_end) so the caller knows which
    tail months are forward-filled estimates."""
    import json
    import urllib.request

    data = dict(SPAIN_HICP)
    last_confirmed = LAST_CONFIRMED_HICP_MONTH
    url = (
        "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"
        f"prc_hicp_midx?format=JSON&geo=ES&coicop=CP00&unit=I15&sinceTimePeriod={start_month}&lang=EN"
    )
    try:
        if SPAIN_HICP and not LIVE_DATA:
            raise RuntimeError("using cache")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        d = json.load(urllib.request.urlopen(req, timeout=20))
        idx = d["dimension"]["time"]["category"]["index"]
        inv = {pos: period for period, pos in idx.items()}
        live = {inv[int(k)]: v for k, v in d["value"].items()}
        if live:
            data.update(live)
            last_confirmed = max(live)
            print(f"  Spain HICP refreshed from Eurostat (latest {last_confirmed}).")
    except Exception:
        print(f"  (Spain HICP from local cache through {last_confirmed})")

    s = pd.Series(data, dtype=float)
    s.index = pd.PeriodIndex(s.index, freq="M").to_timestamp("M")
    last_ts = pd.Period(last_confirmed, freq="M").to_timestamp("M")
    return s.sort_index(), last_ts


def add_real_return(pnl_series: pd.DataFrame, hicp: pd.Series, last_confirmed: pd.Timestamp) -> pd.DataFrame:
    """Add `real_roi` = inflation-adjusted ROI since inception:
        real_roi = (1 + nominal_roi) / (HICP_t / HICP_0) - 1
    `infl_estimated` flags month-ends past `last_confirmed` (HICP forward-filled),
    so the panel can render those as a dotted continuation."""
    s = pnl_series.copy()
    if hicp.empty:
        s["real_roi"] = np.nan
        s["infl_cum"] = np.nan
        s["infl_estimated"] = False
        return s
    h = hicp.reindex(hicp.index.union(s["date"])).sort_index().ffill()
    h_on = s["date"].map(h)
    base = h_on.iloc[0]
    s["infl_cum"] = h_on / base - 1.0
    s["real_roi"] = (1 + s["roi"]) / (h_on / base) - 1.0
    s["infl_estimated"] = s["date"] > last_confirmed
    return s


def monthly_pnl_series(
    orders: pd.DataFrame, portfolio_ts: pd.DataFrame, prices: pd.DataFrame, start: str
) -> pd.DataFrame:
    """Month-end cumulative PnL (EUR) and ROI (= profit margin on funded capital)
    since inception. Reconciles with monthly_profit_margin.csv's total_margin.

    PnL  = total portfolio value (EUR) - cumulative deposits (EUR, historical FX)
    ROI  = PnL / cumulative deposits
    """
    fx = _usd_eur_timeseries(prices)

    pv = portfolio_ts.copy()
    pv["date"] = pd.to_datetime(pv["date"])
    pv["order_currency"] = pv["order_currency"].astype(str).str.upper()
    val = pv.pivot_table(
        index="date", columns="order_currency", values="market_value_order_currency", aggfunc="sum"
    ).fillna(0.0)
    val = val.merge(fx.set_index("date"), left_index=True, right_index=True, how="left")
    val["usd_in_eur"] = val["usd_in_eur"].ffill().bfill()
    val["total_eur"] = val.get("EUR", 0.0) + val.get("USD", 0.0) * val["usd_in_eur"]

    # Cumulative deposits to each date (historical FX -> a stable funded-capital base).
    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["currency"] = o["currency"].astype(str).str.upper()
    o["ticker"] = o["ticker"].astype(str).str.upper()
    o = o.merge(fx, left_on="order_date", right_on="date", how="left")
    o["usd_in_eur"] = o["usd_in_eur"].ffill().bfill()
    dep = o[(o["action"].astype(str).str.upper() == "DEP") & (o["ticker"].isin(["EUR", "USD"]))].copy()
    dep["inv_eur"] = np.where(dep["currency"].eq("EUR"), dep["quantity"], dep["quantity"] * dep["usd_in_eur"])
    daily_dep = dep.groupby("order_date")["inv_eur"].sum().reindex(val.index, fill_value=0.0).cumsum()
    val["invested_eur"] = daily_dep

    val["pnl_eur"] = val["total_eur"] - val["invested_eur"]
    val["roi"] = val["pnl_eur"] / val["invested_eur"].replace(0, np.nan)

    monthly = val.resample("ME").last().reset_index()
    # The current month is incomplete: resample("ME") labels its last point at the
    # future month-END (e.g. 2026-07-31) even though the data only runs to the last
    # real day (e.g. 2026-07-06). That makes an early-July point plot as end-of-July
    # ("as if we're in August"). Clamp the final label to the actual last data date
    # so the line ends where the data really ends. Completed months keep their true
    # month-end label (correct — June's point is June's close).
    last_data_date = val.index.max()
    if not monthly.empty and monthly["date"].iloc[-1] > last_data_date:
        monthly.iloc[-1, monthly.columns.get_loc("date")] = last_data_date
    monthly = monthly[monthly["date"] >= pd.to_datetime(start)]
    return monthly[["date", "total_eur", "invested_eur", "pnl_eur", "roi"]].dropna(subset=["roi"])


def risk_metrics(pnl_series: pd.DataFrame) -> dict:
    """Risk/return stats from the monthly value path, with DEPOSITS REMOVED so a
    contribution is not mistaken for a gain (the money-weighted trap).

    Monthly return r_t = (value_t - value_{t-1} - deposit_t) / value_{t-1}, where
    deposit_t = invested_{t} - invested_{t-1}. Annualized return is the deposit-
    based ROI scaled to a yearly rate; Sharpe & volatility use the r_t series.
    """
    s = pnl_series.copy().reset_index(drop=True)
    if len(s) < 2:
        return {}
    s["deposit"] = s["invested_eur"].diff().fillna(0.0)
    prev_val = s["total_eur"].shift(1)
    ret = ((s["total_eur"] - prev_val - s["deposit"]) / prev_val).dropna()
    months = len(ret)

    peak = s["total_eur"].cummax()
    dd = (s["total_eur"] - peak) / peak

    ann_vol = ret.std() * np.sqrt(12)
    # Annualized return = the true (deposit-based) ROI compounded to a yearly rate.
    final_roi = s["roi"].iloc[-1]
    ann_ret = (1 + final_roi) ** (12 / months) - 1 if months else 0.0
    # Sharpe from the geometric monthly return implied by ann_ret (rf=0).
    mean_month = (1 + ann_ret) ** (1 / 12) - 1
    sharpe = (mean_month * 12) / ann_vol if ann_vol else 0.0
    return {
        "ann_return": ann_ret * 100,
        "total_roi": final_roi * 100,
        "ann_vol": ann_vol * 100,
        "sharpe": sharpe,
        "max_dd": dd.min() * 100,
        "best_month": ret.max() * 100,
        "worst_month": ret.min() * 100,
        "pct_positive": (ret > 0).mean() * 100,
        "n_months": months,
    }


def sleeve_breakdown(snap: pd.DataFrame, orders: pd.DataFrame) -> pd.DataFrame:
    """Defensive vs Offensive sleeve: value, buy cost, PnL, ROI. The snapshot
    already carries `category` (gold and cash = Defensive; stocks = Offensive)."""
    s = snap.copy()
    s["sleeve"] = s["category"].astype(str).str.title()
    s = s[s["sleeve"].isin(["Defensive", "Offensive"])]
    g = s.groupby("sleeve", as_index=False).agg(
        value=("holding_value_eur", "sum"),
        buy_cost=("buy_cost_eur", "sum"),
        pnl=("pnl_eur", "sum"),
    ).rename(columns={"sleeve": "category"})
    g["roi"] = g["pnl"] / g["buy_cost"].replace(0, np.nan) * 100
    return g


def dividend_yield_on_cost(divs: pd.DataFrame, snap: pd.DataFrame) -> pd.DataFrame:
    """Per-stock total dividends vs buy cost -> yield on cost (%). Only currently
    held stocks (with a positive cost base)."""
    by_stock = divs.groupby("ticker", as_index=False)["eur"].sum()
    d = by_stock.merge(snap[["ticker", "buy_cost_eur", "holding_value_eur"]], on="ticker", how="left")
    d = d[(d["holding_value_eur"] > 1e-6) & (d["buy_cost_eur"] > 0)]
    d["yield_on_cost"] = d["eur"] / d["buy_cost_eur"] * 100
    return d.sort_values("yield_on_cost", ascending=False)


def _usd_eur_timeseries(prices: pd.DataFrame) -> pd.DataFrame:
    """Build a date -> (1 USD in EUR) series.

    USD rows are stored in USD (price 1.0), so we recover the rate from a USD-quoted
    asset's order-currency price vs its quote price where available; fall back to a
    constant derived from the latest snapshot if unavailable.
    """
    # Use any row priced in EUR for a USD-quoted asset: price_order_currency / price_quote_ccy.
    df = prices.copy()
    df["date"] = pd.to_datetime(df["date"])
    mask = (
        (df["quote_currency"].astype(str).str.upper() == "USD")
        & (df["order_currency"].astype(str).str.upper() == "EUR")
        & (df["price_quote_ccy"].abs() > 1e-9)
    )
    fx = df[mask].copy()
    fx["usd_in_eur"] = fx["price_order_currency"] / fx["price_quote_ccy"]
    fx = (
        fx.groupby("date", as_index=False)["usd_in_eur"].median().sort_values("date")
    )
    return fx[["date", "usd_in_eur"]]


def enrich_with_pnl(snapshot: pd.DataFrame, cost: pd.DataFrame, ledger_cash: set[str]) -> pd.DataFrame:
    s = snapshot.copy()
    s["ticker"] = s["ticker"].astype(str).str.strip().str.upper()
    s = s.merge(cost, on="ticker", how="left")
    s["buy_cost_eur"] = s["buy_cost_eur"].fillna(0.0)
    s["sell_proceeds_eur"] = s["sell_proceeds_eur"].fillna(0.0)

    # PnL = current value + realized proceeds - buy cost (realized + unrealized),
    # matching the notebook's margin definition. ROI base = buy cost.
    s["pnl_eur"] = s["holding_value_eur"] + s["sell_proceeds_eur"] - s["buy_cost_eur"]
    s["cost_base_eur"] = s["buy_cost_eur"]

    # Settlement-cash residuals (USD/EUR ledger balances from deposits, dividends,
    # sale proceeds) are uninvested cash on hand, not an investment: €0 PnL and they
    # carry NO cost base (they must not inflate the ROI denominator). They still
    # count toward total holdings via holding_value_eur.
    is_ledger = s["ticker"].isin(ledger_cash)
    s.loc[is_ledger, "pnl_eur"] = 0.0
    s.loc[is_ledger, "cost_base_eur"] = 0.0
    return s


# --------------------------------------------------------------------------- #
# Chart helpers
# --------------------------------------------------------------------------- #
# Shareable mode: when True, all absolute currency amounts are masked (ROI %, weight
# % and chart shapes stay). Toggled by build_share_copies(); never on for normal run.
SHARE_MODE = False


def fmt_eur(x: float) -> str:
    if SHARE_MODE:
        return "€•••"
    return f"€{x:,.0f}"


def fmt_usd(x: float) -> str:
    if SHARE_MODE:
        return "$•••"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.0f}"


def _hide_money_axis(ax, which: str = "y") -> None:
    """In share mode, blank the tick labels on a €-scaled axis (keeps the bars/lines
    and their relative shape, removes the absolute numbers)."""
    if not SHARE_MODE:
        return
    if which in ("y", "both"):
        ax.set_yticklabels([""] * len(ax.get_yticks()))
    if which in ("x", "both"):
        ax.set_xticklabels([""] * len(ax.get_xticks()))


def pie(ax, df: pd.DataFrame, label_col: str, title: str) -> None:
    d = df[df["holding_value_eur"] > 0].sort_values("holding_value_eur", ascending=False)
    vals = d["holding_value_eur"].to_numpy()
    labels = d[label_col].astype(str).str.title().to_numpy()
    cmap = plt.get_cmap("tab20")
    colors = [cmap(i % 20) for i in range(len(vals))]
    wedges, _texts, autotexts = ax.pie(
        vals,
        labels=labels,
        autopct=lambda p: f"{p:.0f}%" if p >= 4 else "",
        startangle=90,
        counterclock=False,
        colors=colors,
        textprops={"fontsize": 8},
        pctdistance=0.75,
        wedgeprops={"linewidth": 1, "edgecolor": "white"},
    )
    for at in autotexts:
        at.set_color("white")
        at.set_fontsize(8)
        at.set_fontweight("bold")
    ax.set_title(title, fontsize=11, fontweight="bold")


def pnl_bar(ax, df: pd.DataFrame, label_col: str, title: str, top_n: int | None = None) -> None:
    """Horizontal bars: current holding value (grey) with a green/red PnL overlay.

    Grey bar length = current holding value. A green segment extends past the bar
    end when the position is up; a red segment overlays the bar's tail when it is
    down. PnL follows the notebook's realized+unrealized definition.
    """
    agg = {"holding_value_eur": ("holding_value_eur", "sum"), "pnl_eur": ("pnl_eur", "sum")}
    if "buy_cost_eur" in df.columns:
        agg["buy_cost_eur"] = ("buy_cost_eur", "sum")
    d = df.groupby(label_col, as_index=False).agg(**agg)
    d = d[d["holding_value_eur"].abs() > 1e-6].sort_values("holding_value_eur")
    if top_n is not None and len(d) > top_n:
        d = d.tail(top_n)

    labels = d[label_col].astype(str).str.title().to_numpy()
    value = d["holding_value_eur"].to_numpy()
    pnl = d["pnl_eur"].to_numpy()
    # % PnL = pnl / buy cost (the position's invested capital). NaN where no cost
    # basis (e.g. settlement-cash rows) -> shown blank.
    if "buy_cost_eur" in d.columns:
        base = d["buy_cost_eur"].to_numpy()
        pnl_pct = np.where(np.abs(base) > 1e-6, pnl / base * 100.0, np.nan)
    else:
        pnl_pct = np.full(len(d), np.nan)
    y = np.arange(len(d))

    # Current holding value in grey.
    ax.barh(y, value, color=GREY, alpha=0.55, label="Holding value")
    # Gains extend beyond the value bar (green); losses overlay its tail (red).
    pos = np.where(pnl > 0, pnl, 0.0)
    neg = np.where(pnl < 0, -pnl, 0.0)
    ax.barh(y, pos, left=value, color=GREEN, label="Gain")
    ax.barh(y, neg, left=value - neg, color=RED, label="Loss")

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8)
    ax.set_title(title, fontsize=11, fontweight="bold")
    ax.axvline(0, color="black", linewidth=0.6)
    ax.grid(axis="x", linestyle=":", alpha=0.4)
    _hide_money_axis(ax, "x")

    # Annotate past the end of each bar: holding value, then PnL % in brackets
    # (the % is shareable; the € value is masked in share mode).
    bar_end = value + pos
    span = max(bar_end.max(), 1.0)
    for yi, val, pl, pct, end in zip(y, value, pnl, pnl_pct, bar_end):
        col = GREEN if pl >= 0 else RED
        pct_str = "" if np.isnan(pct) else f"  ({'+' if pct >= 0 else ''}{pct:.0f}%)"
        ax.text(
            end + span * 0.01,
            yi,
            f"{fmt_eur(val)}{pct_str}",
            va="center",
            fontsize=7,
            color=col,
        )
    ax.set_xlim(min(0, value.min()) * 1.05, span * 1.40)


# --------------------------------------------------------------------------- #
# Figure 1: holdings dashboard
# --------------------------------------------------------------------------- #
def build_dashboard(snap: pd.DataFrame, pnl_series: pd.DataFrame, summary: dict, out_path=None) -> None:
    total_eur = summary["total_eur"]
    h = summary["hist"]
    n = summary["neutral"]
    div_total = summary["div_total"]
    invested = h["base"]  # funded capital, historical FX (a fixed number)

    fig = plt.figure(figsize=(16, 16))
    gs = fig.add_gridspec(
        4, 3, height_ratios=[0.5, 1.0, 1.2, 0.95], hspace=0.5, wspace=0.32
    )

    # --- KPI header spanning the top row ---
    ax_kpi = fig.add_subplot(gs[0, :])
    ax_kpi.axis("off")
    # ROI = return on funded capital (deposit-based, matches the monthly-margin
    # chart). Shown for both FX conventions; dividends are a 4th KPI.
    kpis = [
        ("Current Holdings", fmt_eur(total_eur), BLUE, f"invested {fmt_eur(invested)}"),
        ("ROI", f"{h['roi']:+.1f}%", GREEN if h["roi"] >= 0 else RED,
         f"FX-neutral {n['roi']:+.1f}%"),
        ("PnL", fmt_eur(h["pnl_eur"]), GREEN if h["pnl_eur"] >= 0 else RED,
         f"{fmt_usd(h['pnl_usd'])} · FX-neutral {fmt_eur(n['pnl_eur'])}"),
        ("Dividends Earned", fmt_eur(div_total), GREEN, "USD @ latest FX"),
    ]
    for i, (label, value, color, sub) in enumerate(kpis):
        x = 0.125 + i * 0.25
        ax_kpi.text(x, 0.70, value, ha="center", va="center", fontsize=25,
                    fontweight="bold", color=color, transform=ax_kpi.transAxes)
        ax_kpi.text(x, 0.30, label, ha="center", va="center", fontsize=12,
                    color="#444", transform=ax_kpi.transAxes)
        ax_kpi.text(x, 0.07, sub, ha="center", va="center", fontsize=9,
                    color="#888", style="italic", transform=ax_kpi.transAxes)
    fig.suptitle("Portfolio Holdings Dashboard", fontsize=18, fontweight="bold", y=0.96)

    # --- Pie charts: asset type & category ---
    by_asset = pd.read_csv(CSV_DIR / "current_positions_by_asset_type.csv")
    by_cat = pd.read_csv(CSV_DIR / "current_positions_by_category.csv")
    pie(fig.add_subplot(gs[1, 0]), by_asset, "asset_type", "Allocation by Asset Type")
    pie(fig.add_subplot(gs[1, 1]), by_cat, "category", "Allocation by Category")

    # --- Bar by country (top-right of middle row) ---
    pnl_bar(fig.add_subplot(gs[1, 2]), snap, "country", "By Country (value & PnL)")

    # --- Row 3: sector and ticker bars ---
    pnl_bar(fig.add_subplot(gs[2, 0]), snap, "sector", "By Sector (value & PnL)")
    ax_tk = fig.add_subplot(gs[2, 1:])
    pnl_bar(ax_tk, snap, "ticker", "By Ticker (value & PnL)")
    ax_tk.legend(loc="lower right", fontsize=8, framealpha=0.9)

    # --- Row 4: cumulative PnL / ROI evolution since inception ---
    ax_pnl = fig.add_subplot(gs[3, :])
    pnl_evolution_panel(ax_pnl, pnl_series)

    out = out_path or (OUTPUT_DIR / "visual_holdings_dashboard.png")
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved: {out}")


def pnl_evolution_panel(ax, s: pd.DataFrame) -> None:
    """Dual-axis: cumulative PnL in EUR (bars/line, left) and ROI % (line, right),
    by month-end since inception. Quarter-ends are marked and labelled with the
    since-inception profit margin at that point."""
    if s.empty:
        ax.axis("off")
        ax.text(0.5, 0.5, "No PnL history", ha="center", va="center")
        return
    d = s.copy().reset_index(drop=True)
    x = d["date"]

    # Left axis: cumulative PnL in EUR (filled area, coloured by sign at the end).
    end_pos = d["pnl_eur"].iloc[-1] >= 0
    ax.fill_between(x, 0, d["pnl_eur"], color=GREEN if end_pos else RED, alpha=0.15)
    ax.plot(x, d["pnl_eur"], color=GREEN if end_pos else RED, linewidth=2.0,
            label=f"Cumulative PnL  {fmt_eur(d['pnl_eur'].iloc[-1])}")
    ax.axhline(0, color="black", linewidth=0.6)
    ax.set_ylabel("Cumulative PnL (€)")
    ax.grid(axis="y", linestyle=":", alpha=0.35)
    _hide_money_axis(ax, "y")

    # Right axis: ROI % since inception (nominal) and, in red, REAL ROI = nominal
    # deflated by cumulative Spain inflation since inception.
    ax2 = ax.twinx()
    ax2.plot(x, d["roi"] * 100, color=BLUE, linewidth=1.6, linestyle="--",
             label=f"Nominal ROI  {d['roi'].iloc[-1] * 100:+.1f}%")
    has_real = "real_roi" in d.columns and d["real_roi"].notna().any()
    if has_real:
        real = d["real_roi"] * 100
        est = d.get("infl_estimated", pd.Series(False, index=d.index)).to_numpy()
        # Solid where inflation is confirmed; dotted for the forward-filled tail.
        real_lbl = f"Real ROI (after Spain inflation)  {real.iloc[-1]:+.1f}%"
        if est.any():
            split = int(np.argmax(est))  # first estimated index
            ax2.plot(x.iloc[:split + 1], real.iloc[:split + 1], color=RED, linewidth=1.8,
                     label=real_lbl)
            # dotted continuation, sharing the boundary point
            ax2.plot(x.iloc[split:], real.iloc[split:], color=RED, linewidth=1.8,
                     linestyle=":", label="Real ROI (inflation estimated — Eurostat lag)")
        else:
            ax2.plot(x, real, color=RED, linewidth=1.8, label=real_lbl)
        final_real = real.iloc[-1]
        final_nom = d["roi"].iloc[-1] * 100
        infl = d["infl_cum"].iloc[-1] * 100
        ax2.annotate(f"real {final_real:+.1f}%", (x.iloc[-1], final_real),
                     textcoords="offset points", xytext=(-4, -12), ha="right",
                     fontsize=8, fontweight="bold", color=RED)
        est_note = "  (recent months estimated)" if est.any() else ""
        ax.text(0.5, 0.93,
                f"inflation drag since inception: {infl:.1f}%  →  nominal {final_nom:+.1f}% becomes real {final_real:+.1f}%{est_note}",
                transform=ax.transAxes, ha="center", fontsize=8.5, color=RED, style="italic")
    ax2.set_ylabel("ROI since inception (%)", color="#444")
    ax2.tick_params(axis="y", labelcolor="#444")

    # Quarter-end markers labelled with nominal / real margin %.
    q = d[d["date"].dt.month.isin([3, 6, 9, 12])]
    ax2.scatter(q["date"], q["roi"] * 100, color=BLUE, s=24, zorder=5)
    for _, r in q.iterrows():
        lbl = f"Q{(r['date'].month - 1) // 3 + 1} {r['date'].year % 100:02d}\n{r['roi'] * 100:+.1f}%"
        if has_real and pd.notna(r.get("real_roi")):
            lbl += f"\nreal {r['real_roi'] * 100:+.1f}%"
        ax2.annotate(lbl, (r["date"], r["roi"] * 100), textcoords="offset points",
                     xytext=(0, 8), ha="center", fontsize=6, color="#555")

    ax.set_title("Profit Evolution Since Inception — PnL (€), nominal & real ROI (%)",
                 fontsize=11, fontweight="bold")
    lines1, lab1 = ax.get_legend_handles_labels()
    lines2, lab2 = ax2.get_legend_handles_labels()
    ax.legend(lines1 + lines2, lab1 + lab2, loc="upper left", fontsize=8)


def dividends_panel(ax, div_months: pd.DataFrame, div_total: float) -> None:
    """Monthly dividend income, stacked by source currency (EUR vs USD-converted),
    with a cumulative line."""
    if div_months.empty:
        ax.axis("off")
        ax.text(0.5, 0.5, "No dividend data", ha="center", va="center")
        return
    d = div_months.copy()
    x = d["month"].dt.strftime("%b %y")
    ax.bar(x, d["eur_div"], color=BLUE, label="EUR dividends")
    ax.bar(x, d["usd_div_in_eur"], bottom=d["eur_div"], color="#e0a96d",
           label="USD dividends (→EUR @ latest FX)")
    ax.set_title(
        f"Dividends Earned by Month  —  total {fmt_eur(div_total)}  "
        f"(€{d['eur_div'].sum():,.0f} EUR + €{d['usd_div_in_eur'].sum():,.0f} from USD)",
        fontsize=11, fontweight="bold",
    )
    ax.set_ylabel("€ / month")
    ax.tick_params(axis="x", labelrotation=45, labelsize=7)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    ax.legend(fontsize=8, loc="upper left")

    # Cumulative dividends on a secondary axis.
    ax2 = ax.twinx()
    ax2.plot(x, d["total"].cumsum(), color=GREEN, linewidth=1.8, marker="o",
             markersize=3, label="Cumulative")
    ax2.set_ylabel("Cumulative €", color=GREEN)
    ax2.tick_params(axis="y", labelcolor=GREEN)


def dividends_by_stock_panel(ax, by_stock: pd.DataFrame, div_total: float) -> None:
    """Horizontal bar of total dividends earned per stock (EUR), coloured by source
    currency, labelled with amount and payment count."""
    if by_stock.empty:
        ax.axis("off")
        ax.text(0.5, 0.5, "No per-stock dividend data", ha="center", va="center")
        return
    d = by_stock.sort_values("eur")  # ascending so largest ends on top
    y = np.arange(len(d))
    colors = [BLUE if c == "EUR" else "#e0a96d" for c in d["currency"]]
    ax.barh(y, d["eur"], color=colors)
    ax.set_yticks(y)
    ax.set_yticklabels(d["ticker"], fontsize=9)
    ax.set_xlabel("Total dividends (€)")
    ax.set_title("Dividends by Stock (top earners)", fontsize=12, fontweight="bold")
    ax.grid(axis="x", linestyle=":", alpha=0.4)
    span = max(d["eur"].max(), 1.0)
    for yi, val, n in zip(y, d["eur"], d["n"]):
        ax.text(val + span * 0.01, yi, f"{fmt_eur(val)}  ({int(n)}x)",
                va="center", fontsize=8, color="#333")
    ax.set_xlim(0, span * 1.25)
    # Legend for the two currency colours.
    from matplotlib.patches import Patch
    ax.legend(
        handles=[Patch(color=BLUE, label="EUR-paid"),
                 Patch(color="#e0a96d", label="USD-paid (→EUR @ latest FX)")],
        fontsize=8, loc="lower right",
    )


def build_dividends_visual(div_months: pd.DataFrame, by_stock: pd.DataFrame, div_total: float) -> None:
    """Standalone dividends visual: monthly income (top) + per-stock totals (bottom)."""
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 11))
    fig.suptitle("Portfolio Dividends", fontsize=16, fontweight="bold")
    dividends_panel(ax1, div_months, div_total)
    dividends_by_stock_panel(ax2, by_stock, div_total)
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    out = OUTPUT_DIR / "visual_dividends.png"
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved: {out}")


# --------------------------------------------------------------------------- #
# Figure: analytics (risk, sleeves, dividend yield, concentration)
# --------------------------------------------------------------------------- #
# Fixed-rate benchmark assumptions (annual nominal). Edit to taste.
# Rough period averages for 2020-2026; constant-rate assumptions, edit to taste.
# Not used any more: every benchmark is a real accumulating fund (settings.INDEX_BENCHMARKS).
RATE_BENCHMARKS: dict[str, float] = {}
# Yahoo index symbols (EUR target). IWDA.AS is EUR-listed MSCI World; ^GSPC is USD.
INDEX_BENCHMARKS = dict(settings.INDEX_BENCHMARKS)
INDEX_USD: set[str] = set()  # all benchmark funds are quoted in EUR
# Benchmarks built from several price series (see _derived_benchmarks)
PORTFOLIO_LABEL = "Model portfolio"
SIXTY_FORTY = "60/40 World stocks / bonds"
BUY_AND_HOLD = "Same mix, never rebalanced"
BROWNE = settings.BROWNE_LABEL
DERIVED_BENCHMARKS = [SIXTY_FORTY, BUY_AND_HOLD, BROWNE]


def index_closes(symbols: list[str], start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Daily closes (columns = Yahoo symbols) from the local cache, or from Yahoo
    when there is no cache or LIVE_DATA is set. Missing symbols are absent."""
    if settings.PRICE_CACHE.exists() and not LIVE_DATA:
        raw = pd.read_csv(settings.PRICE_CACHE, parse_dates=["date"])
        raw = raw[raw["yahoo_ticker"].isin(symbols)]
        close = raw.pivot_table(index="date", columns="yahoo_ticker", values="close")
    else:
        import yfinance as yf
        raw = yf.download(symbols, start=start.strftime("%Y-%m-%d"),
                          end=(end + pd.Timedelta(days=2)).strftime("%Y-%m-%d"),
                          interval="1d", auto_adjust=False, progress=False)
        close = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw[["Close"]].set_axis(symbols, axis=1)
    close.index = pd.to_datetime(close.index).tz_localize(None)
    return close.sort_index()


def _derived_benchmarks(days: pd.DatetimeIndex) -> dict[str, pd.Series]:
    """60/40 (daily-rebalanced MSCI World + EUR-hedged global bonds) and the same
    holdings bought on day one and never rebalanced (distributions kept as cash),
    and Browne's permanent portfolio. Unit price starts at 1."""
    out: dict[str, pd.Series] = {}
    syms = ["IWDA.AS"] + settings.BOND_BENCHMARK_CANDIDATES
    close = index_closes(syms, days[0], days[-1])
    if not close.empty:
        close = close.reindex(close.index.union(days)).sort_index().ffill().loc[days].bfill()
        bond = next((b for b in settings.BOND_BENCHMARK_CANDIDATES if b in close and close[b].notna().any()), None)
        if bond and "IWDA.AS" in close:
            r = 0.6 * close["IWDA.AS"].pct_change() + 0.4 * close[bond].pct_change()
            out[SIXTY_FORTY] = (1 + r.fillna(0)).cumprod()

    if settings.PRICE_CACHE.exists():
        import generate_model_orders as gmo
        *_, value = gmo.simulate(gmo.load_prices(), gmo.load_distributions(), rebalance=False)
        unit = value / settings.INITIAL_DEPOSIT_EUR
        out[BUY_AND_HOLD] = unit.reindex(unit.index.union(days)).sort_index().ffill().loc[days].bfill()
        import browne
        *_, value = browne.simulate()
        unit = value / settings.INITIAL_DEPOSIT_EUR
        out[BROWNE] = unit.reindex(unit.index.union(days)).sort_index().ffill().loc[days].bfill()
    return out


def _deposit_schedule(orders: pd.DataFrame) -> pd.Series:
    """Your actual EUR cash contributions by date (DEP rows, USD@~0.9). Index =
    deposit date, value = EUR added. This is the cashflow we feed every benchmark."""
    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["currency"] = o["currency"].astype(str).str.upper()
    o["ticker"] = o["ticker"].astype(str).str.upper()
    dep = o[(o["action"] == "DEP") & (o["ticker"].isin(["EUR", "USD"]))].copy()
    dep["eur"] = np.where(dep["currency"].eq("EUR"), dep["quantity"], dep["quantity"] * 0.9)
    return dep.groupby("order_date")["eur"].sum().sort_index()


def _dca_value_path(unit_price: pd.Series, deposits: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Invest each deposit into an asset (priced by `unit_price`) on its date and
    track daily portfolio value and cumulative invested. Returns (value, invested)."""
    days = unit_price.index
    units = 0.0
    value = pd.Series(index=days, dtype=float)
    invested = pd.Series(index=days, dtype=float)
    cum_inv = 0.0
    dep_by_day = deposits.reindex(days, fill_value=0.0)
    for d in days:
        amt = float(dep_by_day.loc[d])
        if amt > 0 and unit_price.loc[d] > 0:
            units += amt / unit_price.loc[d]
            cum_inv += amt
        value.loc[d] = units * unit_price.loc[d]
        invested.loc[d] = cum_inv
    return value, invested


def benchmark_growth(pnl_series: pd.DataFrame, orders: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Apples-to-apples: feed every benchmark the SAME deposit schedule as the real
    portfolio (dollar-cost averaged), so each answers 'what if I'd put my actual
    contributions, on the same dates, into X instead?'.

    Returns (curves_df of cumulative RETURN % per option incl. the portfolio,
    end_returns dict). Return % = value/invested − 1 at each date (money-weighted,
    directly comparable to the portfolio's deposit-based ROI)."""
    s = pnl_series.dropna(subset=["roi"]).copy()
    deposits = _deposit_schedule(orders)
    # The window starts at the first deposit (not the first month-end), so a
    # deposit made before the first month-end still goes into every benchmark.
    start = min(s["date"].iloc[0], deposits.index.min()) if len(deposits) else s["date"].iloc[0]
    end = s["date"].iloc[-1]
    days = pd.date_range(start, end, freq="D")
    deposits = deposits[(deposits.index >= start) & (deposits.index <= end)]

    curves = pd.DataFrame(index=days)
    # Portfolio: its own deposit-based ROI path (already money-weighted), 0% on day one.
    roi = s.set_index("date")["roi"]
    if start < roi.index[0]:
        roi = pd.concat([pd.Series({start: 0.0}), roi])
    curves[PORTFOLIO_LABEL] = roi.reindex(days).interpolate().ffill().bfill() * 100

    # Build a unit-price series per benchmark, then DCA the same deposits in.
    price_series: dict[str, pd.Series] = {}
    # Fixed-rate options: a synthetic unit price that grows at the annual rate.
    yrs = pd.Series((days - start).days / 365.25, index=days)
    for name, rate in RATE_BENCHMARKS.items():
        price_series[name] = (1 + rate) ** yrs

    # Index options (EUR), from the local cache or Yahoo.
    try:
        syms = list(INDEX_BENCHMARKS.values()) + ["EURUSD=X"]
        close = index_closes(syms, start, end)
        close = close.reindex(close.index.union(days)).sort_index().ffill().loc[days].bfill()
        eurusd = close.get("EURUSD=X")
        for name, sym in INDEX_BENCHMARKS.items():
            if sym not in close:
                continue
            px = close[sym].astype(float)
            if name in INDEX_USD and eurusd is not None:
                px = px / eurusd
            price_series[name] = px.ffill().bfill()
        price_series.update(_derived_benchmarks(days))
    except Exception as e:
        print(f"  (benchmark indices unavailable: {e})")

    if deposits.empty:
        deposits = pd.Series({start: 1.0})  # degenerate guard
    for name, px in price_series.items():
        value, invested = _dca_value_path(px, deposits)
        ret = (value / invested.replace(0, np.nan) - 1.0) * 100
        curves[name] = ret.ffill().fillna(0.0)

    curves = curves.dropna(how="all")
    end_returns = {c: float(curves[c].iloc[-1]) for c in curves.columns}
    return curves, end_returns


def build_analytics_visual(snap, pnl_series, divs, orders, monthly, evolution, prices, out_path=None) -> None:
    rm = risk_metrics(pnl_series)
    curves, end_returns = benchmark_growth(pnl_series, orders)
    sector = build_sector_monthly_margin(orders, evolution, prices, start=settings.CHART_START)
    infl_total = pnl_series["infl_cum"].iloc[-1] if "infl_cum" in pnl_series else np.nan

    # Per-sleeve PnL (€) for the cumulative-ROI legend.
    sleeves = sleeve_breakdown(snap, orders)
    sleeve_pnl = dict(zip(sleeves["category"].str.lower(), sleeves["pnl"]))
    pnl_eur = {
        "total": float(pnl_series["pnl_eur"].iloc[-1]),
        "defensive": sleeve_pnl.get("defensive"),
        "offensive": sleeve_pnl.get("offensive"),
    }

    fig = plt.figure(figsize=(16, 17))
    gs = fig.add_gridspec(3, 2, height_ratios=[0.30, 0.90, 0.95], hspace=0.34, wspace=0.22)
    fig.suptitle("Portfolio Analytics — Cumulative ROI & Benchmarks",
                 fontsize=17, fontweight="bold", y=0.99)

    # --- Compact stats strip (top, full width) ---
    ax_r = fig.add_subplot(gs[0, :])
    ax_r.axis("off")
    cards = [
        ("Total ROI", f"{rm.get('total_roi', 0):+.1f}%", BLUE),
        ("Annualized", f"{rm.get('ann_return', 0):+.1f}%/yr", BLUE),
        ("Max Drawdown", f"{rm.get('max_dd', 0):.1f}%", RED),
        ("Positive Months", f"{rm.get('pct_positive', 0):.0f}%", GREEN),
    ]
    for i, (label, value, color) in enumerate(cards):
        x = 0.14 + i * 0.24
        ax_r.text(x, 0.60, value, ha="center", va="center", fontsize=20,
                  fontweight="bold", color=color, transform=ax_r.transAxes)
        ax_r.text(x, 0.18, label, ha="center", va="center", fontsize=11,
                  color="#555", transform=ax_r.transAxes)

    # --- Row 2: cumulative ROI lines — total/def/off (left) and by sector (right) ---
    _cum_roi_sleeves_panel(fig.add_subplot(gs[1, 0]), monthly, pnl_eur)
    _cum_roi_sector_panel(fig.add_subplot(gs[1, 1]), sector)

    # --- Row 3: benchmark comparison (DCA growth line + DCA return bar) ---
    _benchmark_growth_panel(fig.add_subplot(gs[2, 0]), curves)
    _benchmark_bar_panel(fig.add_subplot(gs[2, 1]), end_returns, infl_total)

    out = out_path or (OUTPUT_DIR / "visual_analytics.png")
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved: {out}")


def _cum_roi_sleeves_panel(ax, monthly: pd.DataFrame, pnl_eur: dict) -> None:
    """Cumulative (since-inception) nominal ROI: total, defensive, offensive. Legend
    shows each line's latest ROI% and PnL€."""
    m = monthly.copy()
    m["date"] = pd.to_datetime(m["date"])
    series = [
        ("total_margin", BLUE, "Total", 2.4, pnl_eur.get("total")),
        ("def_margin", GREEN, "Defensive", 1.8, pnl_eur.get("defensive")),
        ("off_margin", RED, "Offensive", 1.8, pnl_eur.get("offensive")),
    ]
    for col, color, name, lw, pnl in series:
        roi = m[col].iloc[-1] * 100
        pnl_str = f" / {fmt_eur(pnl)}" if pnl is not None else ""
        ax.plot(m["date"], m[col] * 100, color=color, linewidth=lw,
                label=f"{name}  {roi:+.1f}%{pnl_str}")
    ax.axhline(0, color="black", linewidth=0.6)
    ax.set_ylabel("Cumulative ROI (%)")
    ax.set_title("Cumulative Nominal ROI — Total / Defensive / Offensive", fontsize=12, fontweight="bold")
    ax.grid(linestyle=":", alpha=0.4)
    for col, color, *_ in series:
        ax.annotate(f"{m[col].iloc[-1] * 100:+.1f}%", (m["date"].iloc[-1], m[col].iloc[-1] * 100),
                    textcoords="offset points", xytext=(4, 0), fontsize=8, color=color, fontweight="bold")
    ax.legend(fontsize=8.5, loc="upper left")


def _cum_roi_sector_panel(ax, sector: pd.DataFrame) -> None:
    """Cumulative (since-inception) nominal ROI by sector. Lines STOP once a sector
    has no holdings left (fully sold) instead of flatlining to the chart end. Legend
    shows each sector's latest ROI% and PnL€."""
    if sector.empty:
        ax.axis("off"); ax.text(0.5, 0.5, "No sector data", ha="center"); return
    cmap = plt.get_cmap("tab10")
    sec = sector.copy()
    sec["pnl"] = sec["value_eur"] + sec["cum_sell_eur"] - sec["cum_buy_eur"]
    sectors = sorted(sec["sector"].dropna().unique())
    for i, s in enumerate(sectors):
        d = sec[sec["sector"] == s].sort_values("month")
        d = d[d["margin"].notna()]
        if d.empty:
            continue
        # Truncate the line at the last month the sector still held value (>€1).
        held = d[d["value_eur"] > 1.0]
        if held.empty:
            continue
        last_held_month = held["month"].max()
        d = d[d["month"] <= last_held_month]
        # ROI/PnL as of that last-held month (a closed sector shows its exit result).
        roi = d["margin"].iloc[-1] * 100
        pnl = d["pnl"].iloc[-1]
        closed = "" if last_held_month == sec["month"].max() else " ·closed"
        ax.plot(d["month"], d["margin"] * 100, color=cmap(i % 10), linewidth=1.7,
                label=f"{str(s).title()}  {roi:+.0f}% / {fmt_eur(pnl)}{closed}")
        # Buy (green ▲) / sell (red ▼) markers on the line at each trade month.
        buys = d[d["buy_eur"] > 0.0]
        sells = d[d["sell_eur"] > 0.0]
        ax.scatter(buys["month"], buys["margin"] * 100, marker="^", s=34,
                   color=GREEN, edgecolor="white", linewidth=0.5, zorder=6)
        ax.scatter(sells["month"], sells["margin"] * 100, marker="v", s=34,
                   color=RED, edgecolor="white", linewidth=0.5, zorder=6)
    ax.axhline(0, color="black", linewidth=0.6)
    ax.set_ylabel("Cumulative ROI (%)")
    ax.set_title("Cumulative Nominal ROI — by Sector  (▲ buy  ▼ sell)", fontsize=12, fontweight="bold")
    ax.grid(linestyle=":", alpha=0.4)
    # Append buy/sell marker explanation to the legend.
    from matplotlib.lines import Line2D
    handles, labels = ax.get_legend_handles_labels()
    handles += [Line2D([0], [0], marker="^", color="w", markerfacecolor=GREEN, markersize=8, label="buy"),
                Line2D([0], [0], marker="v", color="w", markerfacecolor=RED, markersize=8, label="sell")]
    ax.legend(handles=handles, fontsize=7, ncol=2, loc="best")


# Colour map for benchmark options.
_BM_COLORS = {
    PORTFOLIO_LABEL: BLUE,
    "S&P 500": "#8854d0", "MSCI World": "#2d98da",
    SIXTY_FORTY: "#20bf6b", BUY_AND_HOLD: "#e17055", BROWNE: "#eb6834",
    "Euro government bonds": "#f7b731", "Cash (money market)": GREY,
}
BENCHMARK_ORDER = [PORTFOLIO_LABEL, BROWNE, BUY_AND_HOLD, "MSCI World", "S&P 500", SIXTY_FORTY,
                   "Euro government bonds", "Cash (money market)"]


def _bm_color(name: str) -> str:
    return _BM_COLORS.get(name, "#888")


def _benchmark_growth_panel(ax, curves: pd.DataFrame) -> None:
    if curves.empty:
        ax.axis("off"); ax.text(0.5, 0.5, "No benchmark data", ha="center"); return
    order = BENCHMARK_ORDER
    for name in [c for c in order if c in curves.columns] + [c for c in curves.columns if c not in order]:
        lw = 2.6 if name == PORTFOLIO_LABEL else 1.5
        ls = "-" if name == PORTFOLIO_LABEL or name in INDEX_BENCHMARKS or name in DERIVED_BENCHMARKS else "--"
        ax.plot(curves.index, curves[name], color=_bm_color(name),
                linewidth=lw, linestyle=ls, label=f"{name}  {curves[name].iloc[-1]:+.1f}%")
    ax.axhline(0, color="black", linewidth=0.6)
    ax.set_ylabel("Cumulative return (%)")
    ax.set_title("How would each option have done with the same money & dates?",
                 fontsize=12, fontweight="bold")
    ax.text(0.5, 1.015,
            "each benchmark gets the same deposits on the same dates as the portfolio",
            transform=ax.transAxes, ha="center", va="bottom", fontsize=8, color="#777", style="italic")
    ax.grid(linestyle=":", alpha=0.4)
    ax.legend(fontsize=8, loc="upper left", ncol=2)


def _benchmark_bar_panel(ax, end_returns: dict, infl_total: float) -> None:
    if not end_returns:
        ax.axis("off"); ax.text(0.5, 0.5, "No benchmark data", ha="center"); return
    items = sorted(end_returns.items(), key=lambda kv: kv[1])
    y = np.arange(len(items))
    names = [k for k, _ in items]
    vals = [v for _, v in items]
    import matplotlib.colors as mcolors
    bar_colors = [mcolors.to_rgba(_bm_color(n), 1.0 if n == PORTFOLIO_LABEL else 0.7) for n in names]
    ax.barh(y, vals, color=bar_colors)
    ax.set_yticks(y)
    ax.set_yticklabels(names, fontsize=9)
    for tick, n in zip(ax.get_yticklabels(), names):
        if n == PORTFOLIO_LABEL:
            tick.set_fontweight("bold")
    span = max(max(vals), 1.0)
    for yi, v in zip(y, vals):
        ax.text(v + span * 0.01, yi, f"{v:+.1f}%", va="center", fontsize=8,
                fontweight="bold" if names[yi] == PORTFOLIO_LABEL else "normal")
    # Inflation breakeven marker.
    if not np.isnan(infl_total):
        ax.axvline(infl_total * 100, color=RED, linewidth=1.4, linestyle=":")
        ax.text(infl_total * 100, len(items) - 0.4, f" inflation {infl_total*100:.1f}%\n (real-return line)",
                color=RED, fontsize=8, va="top")
    ax.set_xlim(min(0, min(vals)) * 1.1, span * 1.22)
    ax.set_xlabel("Return on the same money, same dates (%)")
    ax.set_title("Final Return — portfolio vs each benchmark, on identical contributions",
                 fontsize=12, fontweight="bold")
    ax.grid(axis="x", linestyle=":", alpha=0.4)


# --------------------------------------------------------------------------- #
# Figure 3: evolution
# --------------------------------------------------------------------------- #
def build_sector_monthly_margin(
    orders: pd.DataFrame, evolution: pd.DataFrame, prices: pd.DataFrame, start: str,
    group_col: str = "sector",
) -> pd.DataFrame:
    """Month-end profit margin per group: (value - cumulative buy cost) / buy cost.

    `group_col` is the dimension to break down by ("sector" by default, but also
    "category", "country", or "asset_type" — any per-ticker column in `orders`).
    The returned frame's grouping column is always named `group_col`."""
    fx = _usd_eur_timeseries(prices)

    ev = evolution.copy()
    ev["date"] = pd.to_datetime(ev["date"])
    ev["ticker"] = ev["ticker"].astype(str).str.upper()
    ev = ev.merge(fx, on="date", how="left")
    ev["usd_in_eur"] = ev["usd_in_eur"].ffill().bfill()
    ev["value_eur"] = np.where(
        ev["order_currency"].astype(str).str.upper().eq("EUR"),
        ev["market_value_order_currency"],
        ev["market_value_order_currency"] * ev["usd_in_eur"],
    )

    # Map ticker -> its group + category (category is needed to drop ledger-cash
    # rows). "ticker" is always the merge key; skip it and any duplicate so
    # group_col="ticker" (or "category") doesn't select the same column twice.
    extra_cols = [c for c in (group_col, "category") if c != "ticker"]
    extra_cols = list(dict.fromkeys(extra_cols))  # dedupe, preserve order
    tmap = (
        orders[["ticker", *extra_cols]]
        .assign(ticker=lambda d: d["ticker"].astype(str).str.upper())
        .drop_duplicates("ticker")
    )
    ev = ev.merge(tmap, on="ticker", how="left")
    ev = ev[~ev["category"].astype(str).str.lower().isin(NON_POSITION_CATEGORIES)]

    # Month-end portfolio value per group.
    ev["month"] = ev["date"].dt.to_period("M").dt.to_timestamp("M")
    last_day = ev.groupby([group_col, "month"])["date"].transform("max")
    month_end = ev[ev["date"] == last_day]
    val = month_end.groupby([group_col, "month"], as_index=False)["value_eur"].sum()

    # Cumulative buy cost per sector by month.
    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["ticker"] = o["ticker"].astype(str).str.upper()
    o["currency"] = o["currency"].astype(str).str.upper()
    o = o.merge(fx, left_on="order_date", right_on="date", how="left")
    o["usd_in_eur"] = o["usd_in_eur"].ffill().bfill()
    o["order_cost_eur"] = np.where(
        o["currency"].eq("EUR"), o["order_cost"], o["order_cost"] * o["usd_in_eur"]
    )
    o = o[~o["category"].astype(str).str.lower().isin(NON_POSITION_CATEGORIES)]
    o["buy_eur"] = np.where(o["action"].eq("B"), o["order_cost_eur"], 0.0)
    # Sells carry negative order_cost; flip to positive proceeds.
    o["sell_eur"] = np.where(o["action"].eq("S"), -o["order_cost_eur"], 0.0)
    o["month"] = o["order_date"].dt.to_period("M").dt.to_timestamp("M")
    flows = o.groupby([group_col, "month"], as_index=False)[["buy_eur", "sell_eur"]].sum()

    # Build a full group x month grid covering ALL history (from the first order),
    # so cumulative buys include purchases made before the display window. We slice
    # to `start` only at the end — truncating earlier would understate cost basis.
    first_month = min(o["month"].min(), val["month"].min())
    last_month = max(val["month"].max(), o["month"].max())
    months = pd.period_range(
        first_month.to_period("M"), last_month.to_period("M"), freq="M"
    ).to_timestamp("M")
    groups = sorted(val[group_col].dropna().unique())
    grid = pd.MultiIndex.from_product([groups, months], names=[group_col, "month"]).to_frame(index=False)

    grid = grid.merge(flows, on=[group_col, "month"], how="left")
    grid[["buy_eur", "sell_eur"]] = grid[["buy_eur", "sell_eur"]].fillna(0.0)
    grid["cum_buy_eur"] = grid.groupby(group_col)["buy_eur"].cumsum()
    grid["cum_sell_eur"] = grid.groupby(group_col)["sell_eur"].cumsum()

    grid = grid.merge(val, on=[group_col, "month"], how="left")
    grid["value_eur"] = grid.groupby(group_col)["value_eur"].ffill().fillna(0.0)
    # margin = (current value + realized proceeds - buy cost) / buy cost
    grid["margin"] = (
        grid["value_eur"] + grid["cum_sell_eur"] - grid["cum_buy_eur"]
    ) / grid["cum_buy_eur"].replace(0, np.nan)
    grid = grid[grid["month"] >= pd.to_datetime(start)]
    # Relabel the current (incomplete) month from its future month-END to the real
    # last data date, so the sector lines end where the data does — consistent with
    # monthly_pnl_series / monthly_profit_margin (avoids an early-July point plotting
    # at 07-31). Only the label moves; the values already reflect the last real day.
    last_data_date = ev["date"].max()
    grid_last_month = grid["month"].max()
    if pd.notna(last_data_date) and pd.notna(grid_last_month) and grid_last_month > last_data_date:
        grid.loc[grid["month"] == grid_last_month, "month"] = last_data_date
    return grid


def build_group_twr(orders: pd.DataFrame, evolution: pd.DataFrame, prices: pd.DataFrame,
                    group_col: str) -> pd.DataFrame:
    """Daily time-weighted return per group, in % since the group was first bought.

    Each day's return is (value today - money put in today) / value yesterday - 1,
    so rebalancing trades move money between groups without counting as gains or
    new capital. With one deposit and no withdrawals, the whole portfolio's
    time-weighted return equals value / deposit - 1, the headline return.
    Price only: distributions are not part of a group's value."""
    fx = _usd_eur_timeseries(prices)
    ev = evolution.copy()
    ev["date"] = pd.to_datetime(ev["date"])
    ev["ticker"] = ev["ticker"].astype(str).str.upper()
    ev = ev.merge(fx, on="date", how="left")
    ev["usd_in_eur"] = ev["usd_in_eur"].ffill().bfill()
    ev["value_eur"] = np.where(ev["order_currency"].astype(str).str.upper().eq("EUR"),
                               ev["market_value_order_currency"],
                               ev["market_value_order_currency"] * ev["usd_in_eur"])
    cols = list(dict.fromkeys(c for c in (group_col, "category") if c != "ticker"))
    tmap = (orders[["ticker", *cols]].assign(ticker=lambda d: d["ticker"].astype(str).str.upper())
            .drop_duplicates("ticker"))
    ev = ev.merge(tmap, on="ticker", how="left")
    ev = ev[~ev["category"].astype(str).str.lower().isin(NON_POSITION_CATEGORIES)]
    value = ev.pivot_table(index="date", columns=group_col, values="value_eur", aggfunc="sum").fillna(0.0)

    o = orders.copy()
    o["order_date"] = pd.to_datetime(o["order_date"])
    o["ticker"] = o["ticker"].astype(str).str.upper()
    o = o[o["action"].isin(["B", "S"]) & ~o["category"].astype(str).str.lower().isin(NON_POSITION_CATEGORIES)]
    o = o.merge(fx, left_on="order_date", right_on="date", how="left")
    o["usd_in_eur"] = o["usd_in_eur"].ffill().bfill()
    o["flow_eur"] = np.where(o["currency"].astype(str).str.upper().eq("EUR"), o["order_cost"],
                             o["order_cost"] * o["usd_in_eur"])   # buys +, sells - (order_cost sign)
    flow = (o.pivot_table(index="order_date", columns=group_col, values="flow_eur", aggfunc="sum")
            .reindex(value.index).fillna(0.0).reindex(columns=value.columns, fill_value=0.0))

    prev = value.shift(1).fillna(0.0)
    growth = (value - flow) / prev.where(prev > 1.0)
    first = (prev <= 1.0) & (value > 1.0)                       # the day a group is first bought
    growth = growth.where(~first, value / flow.where(flow > 1.0))
    index = growth.fillna(1.0).cumprod()
    held = (value > 1.0) | (prev > 1.0)
    return ((index - 1) * 100).where(held.cummax())


def build_evolution(orders, evolution, prices, monthly, start: str) -> None:
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 11))
    fig.suptitle("Portfolio Profit Margin Evolution", fontsize=17, fontweight="bold")

    # --- Top: total / defensive / offensive (existing series) ---
    m = monthly.copy()
    m["date"] = pd.to_datetime(m["date"])
    ax1.plot(m["date"], m["total_margin"] * 100, label="Total", color=BLUE, linewidth=2.2)
    ax1.plot(m["date"], m["def_margin"] * 100, label="Defensive", color=GREEN, linewidth=1.6)
    ax1.plot(m["date"], m["off_margin"] * 100, label="Offensive", color=RED, linewidth=1.6)
    ax1.axhline(0, color="black", linewidth=0.7)
    ax1.set_title("Monthly Profit Margin — Total / Defensive / Offensive", fontsize=12, fontweight="bold")
    ax1.set_ylabel("Margin (%)")
    ax1.grid(linestyle=":", alpha=0.4)
    ax1.legend(fontsize=9)

    # --- Bottom: by sector ---
    sec = build_sector_monthly_margin(orders, evolution, prices, start)
    cmap = plt.get_cmap("tab10")
    sectors = sorted(sec["sector"].dropna().unique())
    for i, s in enumerate(sectors):
        d = sec[sec["sector"] == s].sort_values("month")
        d = d[d["margin"].notna()]
        if d.empty:
            continue
        ax2.plot(d["month"], d["margin"] * 100, label=str(s).title(),
                 color=cmap(i % 10), linewidth=1.6)
    ax2.axhline(0, color="black", linewidth=0.7)
    ax2.set_title("Monthly Profit Margin — by Sector", fontsize=12, fontweight="bold")
    ax2.set_ylabel("Margin (%)")
    ax2.grid(linestyle=":", alpha=0.4)
    ax2.legend(fontsize=8, ncol=2, loc="best")

    fig.tight_layout(rect=[0, 0, 1, 0.96])
    out = OUTPUT_DIR / "visual_evolution.png"
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved: {out}")


# --------------------------------------------------------------------------- #
def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    snapshot = pd.read_csv(CSV_DIR / "current_positions_snapshot_enriched.csv")
    orders = pd.read_csv(CSV_DIR / "orders_clean_adjusted_with_div.csv")
    prices = pd.read_csv(CSV_DIR / "daily_prices_from_orders.csv")
    evolution = pd.read_csv(CSV_DIR / "holdings_valuation_evolution.csv")
    monthly = pd.read_csv(CSV_DIR / "monthly_profit_margin.csv")
    portfolio_ts = pd.read_csv(CSV_DIR / "portfolio_value_timeseries.csv")

    usd_in_eur = latest_usd_to_eur(snapshot)
    eur_to_usd = 1.0 / usd_in_eur if usd_in_eur else 1.0

    # Tickers that exist only as settlement-cash ledgers (no real position).
    cats = orders.assign(
        ticker=lambda d: d["ticker"].astype(str).str.upper(),
        category=lambda d: d["category"].astype(str).str.lower(),
    )
    ledger_cash = set(
        cats.groupby("ticker")["category"].agg(
            lambda c: set(c).issubset(NON_POSITION_CATEGORIES)
        ).pipe(lambda s: s[s].index)
    )

    # Per-ticker value/PnL breakdown (historical FX) for the bar charts.
    cost = build_cost_basis(orders, prices, usd_in_eur, fx_neutral=False)
    snap = enrich_with_pnl(snapshot, cost, ledger_cash)
    # Dividends from the authoritative per-stock list (csv/dividends_by_ticker.csv).
    divs = load_dividends_by_ticker(usd_in_eur)
    div_months = dividends_by_month(divs)
    div_stocks = dividends_by_stock(divs)
    pnl_series = monthly_pnl_series(orders, portfolio_ts, prices, start=settings.CHART_START)
    # Inflation-adjusted (real) ROI line using Spain HICP (hardcoded + Eurostat refresh).
    hicp, hicp_last_confirmed = fetch_spain_hicp(start_month=settings.HICP_START)
    pnl_series = add_real_return(pnl_series, hicp, hicp_last_confirmed)

    summary = summarize(snapshot, orders, prices, usd_in_eur, eur_to_usd)

    build_dashboard(snap, pnl_series, summary)
    build_dividends_visual(div_months, div_stocks, summary["div_total"])
    build_analytics_visual(snap, pnl_series, divs, orders, monthly, evolution, prices)
    build_evolution(orders, evolution, prices, monthly, start=settings.CHART_START)

    # Shareable copies: same dashboards with all € amounts masked (ROI % kept).
    build_share_copies(snap, pnl_series, summary, divs, orders, monthly, evolution, prices)

    print("\nVisuals complete.")
    for line in summary["log"]:
        print(line)


def build_share_copies(snap, pnl_series, summary, divs, orders, monthly, evolution, prices) -> None:
    """Render Holdings + Analytics dashboards into output/shareable/ with every
    absolute currency amount masked (ROI %, weight % and chart shapes preserved)."""
    global SHARE_MODE
    share_dir = OUTPUT_DIR / "shareable"
    share_dir.mkdir(parents=True, exist_ok=True)
    SHARE_MODE = True
    try:
        build_dashboard(snap, pnl_series, summary,
                        out_path=share_dir / "visual_holdings_dashboard_SHARE.png")
        build_analytics_visual(snap, pnl_series, divs, orders, monthly, evolution, prices,
                               out_path=share_dir / "visual_analytics_SHARE.png")
    finally:
        SHARE_MODE = False
    print(f"Shareable copies saved to {share_dir}")


def summarize(snapshot, orders, prices, usd_in_eur, eur_to_usd) -> dict:
    """Headline ROI uses the monthly-chart definition: return on funded capital,
    ROI = (total holdings - total deposits) / total deposits. Dividends are already
    inside holdings value, so they need no separate add. Reported for both FX
    conventions on the deposit denominator (USD deposits are small, so the gap is
    minor; FX-neutral is the higher 'asset-performance' number)."""
    total_eur = snapshot["holding_value_eur"].sum()

    def stats(fx_neutral):
        deposits = total_deposits_eur(orders, prices, usd_in_eur, fx_neutral)
        pnl = total_eur - deposits
        roi = (pnl / deposits * 100.0) if deposits else 0.0
        return deposits, pnl, roi

    dep_h, pnl_h, roi_h = stats(False)
    dep_n, pnl_n, roi_n = stats(True)
    # Dividends from the authoritative per-stock list (USD @ latest FX).
    div_total = float(load_dividends_by_ticker(usd_in_eur)["eur"].sum())
    return {
        "total_eur": total_eur,
        "div_total": div_total,
        "hist": {"base": dep_h, "pnl_eur": pnl_h, "pnl_usd": pnl_h * eur_to_usd, "roi": roi_h},
        "neutral": {"base": dep_n, "pnl_eur": pnl_n, "pnl_usd": pnl_n * eur_to_usd, "roi": roi_n},
        "log": [
            f"Holdings: {fmt_eur(total_eur)} | dividends earned {fmt_eur(div_total)}",
            f"Deposit-based ROI (return on funded capital):",
            f"  Historical FX : ROI {roi_h:+.2f}%  PnL {fmt_eur(pnl_h)} / {fmt_usd(pnl_h * eur_to_usd)}  (deposits {fmt_eur(dep_h)})",
            f"  FX-neutral    : ROI {roi_n:+.2f}%  PnL {fmt_eur(pnl_n)} / {fmt_usd(pnl_n * eur_to_usd)}  (deposits {fmt_eur(dep_n)})",
        ],
    }


if __name__ == "__main__":
    main()
