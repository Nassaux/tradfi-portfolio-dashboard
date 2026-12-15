#!/usr/bin/env python3
"""
Compute the full dashboard payload (one JSON dict) from the pipeline CSVs.

This is the data layer for the local web dashboard. It REUSES the tested
functions in scripts/build_visuals.py (cost basis, PnL, dividends, benchmarks,
inflation, risk metrics) so the numbers match the matplotlib PNGs exactly, but
emits plain Python structures instead of drawing charts.

No files are written; call build_payload() and serialize the result.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

# Make scripts/ importable so we can reuse the vetted pipeline functions.
import sys

DASHBOARD_DIR = Path(__file__).parent
PROJECT_DIR = DASHBOARD_DIR.parent
SCRIPTS_DIR = PROJECT_DIR / "scripts"
CSV_DIR = PROJECT_DIR / "csv"
sys.path.insert(0, str(SCRIPTS_DIR))

import build_visuals as bv  # noqa: E402  (path set above)
import settings  # noqa: E402


# --------------------------------------------------------------------------- #
# Friendly ticker names (editable dashboard/names.csv)
# --------------------------------------------------------------------------- #
def load_names() -> dict[str, str]:
    path = DASHBOARD_DIR / "names.csv"
    if not path.exists():
        return {}
    d = pd.read_csv(path)
    d["ticker"] = d["ticker"].astype(str).str.strip().str.upper()
    return dict(zip(d["ticker"], d["name"].astype(str)))


def _clean(obj):
    """Recursively replace NaN/inf with None so the result is valid JSON."""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, pd.Timestamp):
        return obj.strftime("%Y-%m-%d")
    return obj


def _series(df: pd.DataFrame, col: str) -> list:
    return df[col].tolist()


def _dates(s: pd.Series) -> list[str]:
    return pd.to_datetime(s).dt.strftime("%Y-%m-%d").tolist()


# --------------------------------------------------------------------------- #
# Main payload
# --------------------------------------------------------------------------- #
def build_payload() -> dict:
    names = load_names()

    snapshot = pd.read_csv(CSV_DIR / "current_positions_snapshot_enriched.csv")
    orders = pd.read_csv(CSV_DIR / "orders_clean_adjusted_with_div.csv")
    prices = pd.read_csv(CSV_DIR / "daily_prices_from_orders.csv")
    evolution = pd.read_csv(CSV_DIR / "holdings_valuation_evolution.csv")
    monthly = pd.read_csv(CSV_DIR / "monthly_profit_margin.csv")
    portfolio_ts = pd.read_csv(CSV_DIR / "portfolio_value_timeseries.csv")

    usd_in_eur = bv.latest_usd_to_eur(snapshot)
    eur_to_usd = 1.0 / usd_in_eur if usd_in_eur else 1.0

    # Ledger-cash tickers (settlement balances, not real positions).
    cats = orders.assign(
        ticker=lambda d: d["ticker"].astype(str).str.upper(),
        category=lambda d: d["category"].astype(str).str.lower(),
    )
    ledger_cash = set(
        cats.groupby("ticker")["category"]
        .agg(lambda c: set(c).issubset(bv.NON_POSITION_CATEGORIES))
        .pipe(lambda s: s[s].index)
    )

    cost = bv.build_cost_basis(orders, prices, usd_in_eur, fx_neutral=False)
    snap = bv.enrich_with_pnl(snapshot, cost, ledger_cash)

    divs = bv.load_dividends_by_ticker(usd_in_eur)
    div_months = bv.dividends_by_month(divs)
    div_stocks = bv.dividends_by_stock(divs)

    pnl_series = bv.monthly_pnl_series(orders, portfolio_ts, prices, start=settings.CHART_START)
    hicp, hicp_last = bv.fetch_spain_hicp(start_month=settings.HICP_START)
    pnl_series = bv.add_real_return(pnl_series, hicp, hicp_last)

    summary = bv.summarize(snapshot, orders, prices, usd_in_eur, eur_to_usd)
    rm = bv.risk_metrics(pnl_series)
    curves, end_returns = bv.benchmark_growth(pnl_series, orders)
    sector = bv.build_sector_monthly_margin(orders, evolution, prices, start=settings.CHART_START)

    def nm(t: str) -> str:
        return names.get(str(t).upper(), str(t).upper())

    payload = {
        "meta": _meta(pnl_series, usd_in_eur),
        "header": _header(summary, rm),
        "allocation": _allocation(snap, orders, evolution, prices),
        "holdings": _holdings_table(snap, nm, prices),
        "trades": _trades(orders, usd_in_eur, nm),
        "evolution": _evolution(pnl_series, monthly, orders, evolution, prices, snap, nm),
        "returns_heatmap": _returns_heatmap(pnl_series, sector),
        "sectors": _sector_charts(sector),
        "sector_positions": _sector_positions(snap, nm),
        "rebalance": _rebalance(snap, nm),
        "benchmarks": _benchmarks(curves, end_returns, pnl_series),
        "dividends": _dividends(div_months, div_stocks, snap, divs, nm, summary["div_total"]),
        "month_stats": _month_stats(pnl_series, monthly, div_months),
        "cash": _cash_balances(orders),
        "entries": _tool_entries(),
        "taxes": _taxes(),
        "over_time": _over_time(orders, evolution, prices, nm),
        "strategies": _strategies(),
        "conclusions": _conclusions(),
    }
    return _clean(payload)


def _over_time(orders, evolution, prices, nm) -> dict:
    """Month-end € value and time-weighted return for each group, at three
    levels: defensive vs offensive (with the total between), asset type, holding.
    A holding that is not held shows no value; ROI stops once it is sold."""
    out = {}
    orders = orders.assign(portfolio="Total")   # one group holding everything
    for key, col in (("category", "category"), ("total", "portfolio"), ("holding", "ticker")):
        m = bv.build_sector_monthly_margin(orders, evolution, prices, start=settings.CHART_START, group_col=col)
        months = sorted(m["month"].unique())
        twr = bv.build_group_twr(orders, evolution, prices, col)
        # month-end time-weighted return, on the same month labels as the values
        twr_m = twr.groupby(twr.index.to_period("M")).last()
        series = []
        for grp, g in m.groupby(col):
            g = g.set_index("month").reindex(months)
            held = g["value_eur"].fillna(0) > 1.0
            ever = held.cumsum() > 0
            last_held = held[::-1].cumsum()[::-1] > 0          # held now or later
            value = g["value_eur"].where(held)
            keep = ever & (last_held | held.shift(1, fill_value=False))
            r = twr_m[grp] if grp in twr_m else pd.Series(dtype=float)
            roi = pd.Series([r.get(pd.Timestamp(mo).to_period("M"), np.nan) for mo in months], index=g.index).where(keep)
            label = nm(grp) if col == "ticker" else str(grp).title()
            series.append({"name": label, "value": value.round(2).tolist(),
                           "roi": roi.round(2).tolist(), "last_value": float(g["value_eur"].iloc[-1] or 0)})
        series.sort(key=lambda x: -x["last_value"])
        out[key] = {"months": _dates(pd.Series(months)), "series": series}
    # defensive, total, offensive: the total sits between its two halves
    total = out.pop("total")["series"]
    cat = out["category"]["series"]
    out["category"]["series"] = ([s for s in cat if s["name"] == "Defensive"] + total
                                 + [s for s in cat if s["name"] != "Defensive"])
    # Spanish inflation since the first month, to show real (inflation-adjusted) returns:
    # real = (1 + return) / (HICP_t / HICP_0) - 1. Months past the last published HICP
    # carry it forward and are flagged.
    hicp, last = bv.fetch_spain_hicp(start_month=settings.HICP_START)
    months = pd.to_datetime(pd.Series(out["category"]["months"]))
    if not hicp.empty:
        h = hicp.reindex(hicp.index.union(months)).sort_index().ffill()
        base = h.loc[:months.iloc[0]].iloc[-2] if len(h.loc[:months.iloc[0]]) > 1 else h.loc[months.iloc[0]]
        out["inflation"] = {"factor": [round(float(h.loc[m] / base), 5) for m in months],
                            "last_published": str(pd.Timestamp(last).date())}
    return out


def _strategies() -> dict | None:
    """Rebalancing rules and benchmarks compared on return, risk and tax
    (scripts/strategy_comparison.py)."""
    tbl_p, dd_p = CSV_DIR / "strategy_comparison.csv", CSV_DIR / "drawdowns.csv"
    if not (tbl_p.exists() and dd_p.exists()):
        return None
    tbl = pd.read_csv(tbl_p)
    dd = pd.read_csv(dd_p, parse_dates=["date"])
    return {
        "rows": tbl.to_dict(orient="records"),
        "drawdowns": {"dates": _dates(dd["date"]),
                      "series": [{"name": c, "values": dd[c].tolist()} for c in dd.columns if c != "date"]},
    }


def _conclusions() -> dict | None:
    """Year-by-year returns and where the profit came from (scripts/strategy_comparison.py)."""
    yr_p, pnl_p = CSV_DIR / "yearly_returns.csv", CSV_DIR / "pnl_by_holding.csv"
    if not (yr_p.exists() and pnl_p.exists()):
        return None
    yr = pd.read_csv(yr_p)
    days = pd.read_csv(CSV_DIR / "portfolio_value_timeseries.csv", usecols=["date"])["date"]
    return {
        "start": str(days.min())[:10], "end": str(days.max())[:10],
        "years": [int(y) for y in yr["year"]],
        "yearly": {c: yr[c].tolist() for c in yr.columns if c != "year"},
        "pnl": pd.read_csv(pnl_p).to_dict(orient="records"),
        "facts": json.loads((CSV_DIR / "conclusion_facts.json").read_text(encoding="utf-8"))
                 if (CSV_DIR / "conclusion_facts.json").exists() else {},
    }


def _taxes() -> dict | None:
    """Spanish IRPF on the rebalancing sales and dividends (scripts/spanish_tax.py)."""
    by_year_p = CSV_DIR / "tax_by_year.csv"
    summary_p = CSV_DIR / "tax_summary.json"
    gains_p = CSV_DIR / "tax_realized_gains.csv"
    if not (by_year_p.exists() and summary_p.exists() and gains_p.exists()):
        return None
    by_year = pd.read_csv(by_year_p)
    gains = pd.read_csv(gains_p)
    pivot = gains.pivot_table(index="year", columns="ticker", values="gain_eur", aggfunc="sum").fillna(0.0)
    pivot = pivot.reindex(by_year["year"]).fillna(0.0)
    return {
        "by_year": by_year.to_dict(orient="records"),
        "gains_by_holding": {"years": [int(y) for y in pivot.index],
                             "series": {tk: pivot[tk].round(2).tolist() for tk in pivot.columns}},
        "summary": json.loads(summary_p.read_text(encoding="utf-8")),
        "n_sales": int(len(gains)),
    }


def _tool_entries() -> list:
    """Hand-entered transactions this tool created (editable/deletable). Imported
    lazily so compute has no hard dependency on trade_entry."""
    try:
        import trade_entry
        return trade_entry.list_entries()
    except Exception:
        return []


def _cash_balances(orders: pd.DataFrame) -> dict:
    """Current EUR & USD cash balance implied by the ledger — for the Add-trade
    form's "available cash" hint + its from-cash funding check. Cash in = DEP/DIV
    amount + cash-movement B (sale proceeds); cash out = cash-movement S (a buy)."""
    o = orders.assign(
        ticker=lambda d: d["ticker"].astype(str).str.upper(),
        action=lambda d: d["action"].astype(str).str.upper(),
    )
    bal = {}
    for ccy in ("EUR", "USD"):
        c = o[o["ticker"] == ccy]
        inflow = c[c["action"].isin(["DEP", "DIV", "B"])]["quantity"].astype(float).sum()
        outflow = c[c["action"] == "S"]["quantity"].astype(float).sum()
        bal[ccy] = float(inflow - outflow)
    return bal


def _meta(pnl_series: pd.DataFrame, usd_in_eur: float) -> dict:
    last = pnl_series["date"].iloc[-1] if not pnl_series.empty else pd.Timestamp.now()
    return {
        "as_of": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        "data_through": pd.to_datetime(last).strftime("%b %Y"),
        "usd_in_eur": usd_in_eur,
    }


def _header(summary: dict, rm: dict) -> dict:
    h, n = summary["hist"], summary["neutral"]
    return {
        "total_eur": summary["total_eur"],
        "invested_eur": h["base"],
        "roi_pct": h["roi"],
        "roi_neutral_pct": n["roi"],
        "pnl_eur": h["pnl_eur"],
        "pnl_usd": h["pnl_usd"],
        "pnl_neutral_eur": n["pnl_eur"],
        "div_total_eur": summary["div_total"],
        "ann_return_pct": rm.get("ann_return"),
        "n_months": rm.get("n_months"),
    }


def _allocation(
    snap: pd.DataFrame,
    orders: pd.DataFrame,
    evolution: pd.DataFrame,
    prices: pd.DataFrame,
) -> dict:
    """Per-tier allocation breakdown. For each grouping dimension (asset type,
    category, country, sector) we return three views:
      - VALUE split (for the pie),
      - PnL/cost split (for the PnL bar),
      - a monthly cumulative-ROI line per group (for the ROI toggle).
    Value/PnL are aggregated from the enriched snapshot so the group PnL matches
    the holdings table and the header KPI; the ROI lines reuse the same month-end
    margin builder as the sector evolution chart.

    Ledger-cash rows (USD/EUR settlement balances) carry value but €0 PnL by the
    cost-basis convention, so they show a full pie slice and an empty PnL bar."""
    d = snap.copy()
    d = d[d["holding_value_eur"].abs() > 1e-6]
    d["pnl_eur"] = pd.to_numeric(d.get("pnl_eur"), errors="coerce").fillna(0.0)
    d["buy_cost_eur"] = pd.to_numeric(d.get("buy_cost_eur"), errors="coerce").fillna(0.0)
    total_val = d["holding_value_eur"].sum()

    out = {}
    for key in ("asset_type", "category", "country", "sector"):
        g = (
            d.groupby(d[key].astype(str))
            .agg(value=("holding_value_eur", "sum"),
                 pnl=("pnl_eur", "sum"),
                 cost=("buy_cost_eur", "sum"))
            .reset_index()
            .rename(columns={key: "label"})
        )
        # order slices/bars by value, largest first (matches the old pies)
        g = g[g["value"] > 0].sort_values("value", ascending=False)
        pnl_pct = [
            round(p / c * 100.0, 2) if abs(c) > 1e-6 else None
            for p, c in zip(g["pnl"], g["cost"])
        ]
        order = [str(x).title() for x in g["label"]]
        out[key] = {
            "labels": order,
            "values": g["value"].round(2).tolist(),
            "weights": (g["value"] / total_val * 100.0).round(2).tolist() if total_val else [],
            "pnl": g["pnl"].round(2).tolist(),
            "cost": g["cost"].round(2).tolist(),
            "pnl_pct": pnl_pct,
            "roi_series": _group_roi_series(orders, evolution, prices, key, order),
        }
    return out


def _group_roi_series(
    orders: pd.DataFrame,
    evolution: pd.DataFrame,
    prices: pd.DataFrame,
    group_col: str,
    order: list[str],
) -> dict:
    """Monthly cumulative-ROI line per group for one allocation dimension, using the
    same month-end margin logic as the sector evolution chart. Ledger-cash groups
    (no real buy cost) have no ROI and are dropped. `order` fixes the legend order to
    match the value/PnL views (largest holding first)."""
    try:
        m = bv.build_sector_monthly_margin(orders, evolution, prices,
                                           start=settings.CHART_START, group_col=group_col)
    except Exception:
        return {"series": []}
    if m.empty:
        return {"series": []}
    latest_month = m["month"].max()
    series = {}
    for grp in m[group_col].dropna().unique():
        gd = m[m[group_col] == grp].sort_values("month")
        gd = gd[gd["margin"].notna()]
        if gd.empty:
            continue
        held = gd[gd["value_eur"] > 1.0]
        if held.empty:
            continue
        # stop each line at the last month the group was actually held; if that's
        # before the latest data month, the group is fully sold ("closed").
        last_held = held["month"].max()
        gd = gd[gd["month"] <= last_held]
        series[str(grp).title()] = {
            "months": _dates(gd["month"]),
            "roi_pct": (gd["margin"] * 100).round(2).tolist(),
            "final_roi_pct": round(float(gd["margin"].iloc[-1] * 100), 2),
            "closed": bool(last_held < latest_month),
        }
    # emit in the same order as the pie/PnL views, appending any extras
    ordered = [s for s in order if s in series] + [s for s in series if s not in order]
    return {"series": [{"label": s, **series[s]} for s in ordered]}


def _price_changes(prices: pd.DataFrame) -> dict:
    """Native-currency price % change per ticker over 24h / 7d / 30d.

    Uses `price_order_currency` from the daily price file (each asset in its own
    quote currency, no FX) so the number is purely 'how did this asset move'. For
    each lookback we take the last available price on-or-before (today − N days), so
    weekend/holiday gaps don't blank a column. Returns {TICKER: {chg_1d, chg_7d,
    chg_30d}} as percentages (None where there's no comparable earlier price)."""
    if prices.empty or "date" not in prices:
        return {}
    p = prices.copy()
    p["date"] = pd.to_datetime(p["date"], errors="coerce")
    p["ticker"] = p["ticker"].astype(str).str.upper()
    p = p.dropna(subset=["date"])
    today = p["date"].max()
    out = {}
    for tk, g in p.groupby("ticker"):
        s = g.set_index("date")["price_order_currency"].sort_index()
        s = s[s > 0]
        if s.empty:
            continue
        cur = float(s.iloc[-1])

        def chg(days):
            target = today - pd.Timedelta(days=days)
            earlier = s.index[s.index <= target]
            if len(earlier) == 0:
                return None
            past = float(s.loc[earlier[-1]])
            return round((cur / past - 1.0) * 100.0, 2) if past else None

        out[tk] = {"chg_1d": chg(1), "chg_7d": chg(7), "chg_30d": chg(30)}
    return out


def _holdings_table(snap: pd.DataFrame, nm, prices: pd.DataFrame | None = None) -> list[dict]:
    """Full per-position table, colored like the Excel (value, PnL, PnL %, weight).

    Also carries each asset's native-currency price % change over 24h/7d/30d (for
    the holdings-table performance toggle). Cash-ledger tickers (EUR/USD) and any
    ticker without price history get None changes.

    Ordered by asset type (Cash, Gold, Stock — defensive sleeves first), then by
    sector, then by value. Sectors within an asset type are ranked by their total
    holding value (biggest first); rows within a sector are value-descending."""
    changes = _price_changes(prices) if prices is not None else {}
    d = snap.copy()
    d = d[d["holding_value_eur"].abs() > 1e-6].copy()
    total = d["holding_value_eur"].sum()

    # explicit asset-type order: defensive sleeves (cash, gold) together, then stock.
    # anything unlisted falls to the end (still deterministic).
    AT_ORDER = {"CASH": 0, "GOLD": 1, "COMMODITY": 1, "STOCK": 2}
    d["_at"] = d["asset_type"].astype(str).str.upper().map(AT_ORDER).fillna(99)
    # sectors ranked by total € so the largest sector leads within each asset type
    sec_rank = d.groupby("sector")["holding_value_eur"].sum().rank(ascending=False)
    d["_sec"] = d["sector"].map(sec_rank)
    d = d.sort_values(
        ["_at", "_sec", "holding_value_eur"],
        ascending=[True, True, False],
    )
    rows = []
    for _, r in d.iterrows():
        base = r.get("buy_cost_eur", 0.0) or 0.0
        pnl = r.get("pnl_eur", 0.0) or 0.0
        pnl_pct = (pnl / base * 100.0) if abs(base) > 1e-6 else None
        ch = changes.get(str(r["ticker"]).upper(), {})
        rows.append({
            "ticker": str(r["ticker"]).upper(),
            "name": nm(r["ticker"]),
            "country": str(r["country"]).title(),
            "sector": str(r["sector"]).title(),
            "category": str(r["category"]).title(),
            "qty": float(r["position_qty"]),
            "value_eur": float(r["holding_value_eur"]),
            "cost_eur": float(base),
            "pnl_eur": float(pnl),
            "pnl_pct": pnl_pct,
            "weight_pct": float(r["holding_value_eur"]) / total * 100.0 if total else 0.0,
            "chg_1d": ch.get("chg_1d"),
            "chg_7d": ch.get("chg_7d"),
            "chg_30d": ch.get("chg_30d"),
        })
    return rows


def _trades(orders: pd.DataFrame, usd_in_eur: float, nm) -> dict:
    """Executed trades on real assets, grouped for the Trades sleeve.

    A "trade" here is a Buy or Sell of an actual position — the same universe
    build_visuals uses (category NOT in NON_POSITION_CATEGORIES, so the EUR/USD
    settlement-cash legs that fund a purchase are dropped, while JPY, GOLD and
    every stock stay). `order_cost` is already signed (B>0, S<0) in its own
    `currency`; we convert USD-denominated costs to EUR so every value is EUR.

    Returns a per-ticker map (for the dropdown) plus a flat, date-sorted list, and
    a per-ticker summary (# buys/sells, gross bought/sold, net invested €)."""
    o = orders.copy()
    o["category"] = o["category"].astype(str).str.lower()
    o["action"] = o["action"].astype(str).str.upper()
    o["ticker"] = o["ticker"].astype(str).str.upper()
    o["currency"] = o["currency"].astype(str).str.upper()

    real = o[
        (~o["category"].isin(bv.NON_POSITION_CATEGORIES))
        & (o["action"].isin(["B", "S"]))
    ].copy()
    real["order_date"] = pd.to_datetime(real["order_date"], errors="coerce")
    real = real.sort_values("order_date")

    def to_eur(cost: float, ccy: str) -> float:
        return float(cost) * (usd_in_eur if ccy == "USD" else 1.0)

    # Per-ticker running average cost so each SELL carries a realized P&L (proceeds
    # minus the average cost of the shares sold). Buys carry no P&L (capital just
    # deployed) — they render neutral; sells render green/red on realized_pnl.
    # State is kept in the trade's native currency; realized_pnl is converted to €.
    held_qty: dict[str, float] = {}
    held_cost: dict[str, float] = {}   # native ccy

    rows = []
    for _, r in real.iterrows():
        cost_native = float(r["order_cost"])          # signed: B>0, S<0
        ccy = str(r["currency"]).upper()
        cost_eur = to_eur(cost_native, ccy)
        tk = str(r["ticker"]).upper()
        qty = float(r["quantity"])
        px = float(r["share_price"])

        realized_eur = None
        realized_pct = None
        basis_eur = None
        if r["action"] == "B":
            held_qty[tk] = held_qty.get(tk, 0.0) + qty
            held_cost[tk] = held_cost.get(tk, 0.0) + qty * px
        else:  # Sell — realize P&L against running average cost
            hq = held_qty.get(tk, 0.0)
            avg = (held_cost.get(tk, 0.0) / hq) if hq > 1e-9 else px
            basis_native = qty * avg
            realized_native = qty * px - basis_native
            realized_eur = to_eur(realized_native, ccy)
            basis_eur = to_eur(basis_native, ccy)
            # % return on the cost basis of the shares sold (ccy-independent ratio)
            realized_pct = (realized_native / basis_native * 100.0) if abs(basis_native) > 1e-9 else None
            held_qty[tk] = hq - qty
            held_cost[tk] = held_cost.get(tk, 0.0) - basis_native

        rows.append({
            "date": r["order_date"].strftime("%Y-%m-%d") if pd.notna(r["order_date"]) else "",
            "ticker": tk,
            "name": nm(r["ticker"]),
            "action": str(r["action"]).upper(),          # B / S
            "side": "Buy" if r["action"] == "B" else "Sell",
            "qty": qty,
            "price": px,
            "currency": ccy,
            "sector": str(r["sector"]).title(),
            "country": str(r["country"]).title(),
            "category": str(r["category"]).title(),
            "platform": str(r["platform"]).title(),
            "value_native": abs(cost_native),            # unsigned trade size in its ccy
            "value_eur": cost_eur,                        # signed € (B>0 out, S<0 in)
            "abs_value_eur": abs(cost_eur),
            "realized_eur": round(realized_eur, 2) if realized_eur is not None else None,
            "realized_pct": round(realized_pct, 2) if realized_pct is not None else None,
            "basis_eur": round(basis_eur, 2) if basis_eur is not None else None,
        })

    # Per-ticker grouping + summary. Order tickers by trade count then recency.
    by_ticker: dict[str, list] = {}
    for t in rows:
        by_ticker.setdefault(t["ticker"], []).append(t)

    summary = []
    for tk, trs in by_ticker.items():
        buys = [t for t in trs if t["action"] == "B"]
        sells = [t for t in trs if t["action"] == "S"]
        bought = sum(t["abs_value_eur"] for t in buys)
        sold = sum(t["abs_value_eur"] for t in sells)
        realized = sum(t["realized_eur"] or 0.0 for t in sells)
        # capital-weighted % = total realized P&L / total cost basis of shares sold
        # (NOT an average of per-sell %s — bigger sells should count more)
        basis_sold = sum(t["basis_eur"] or 0.0 for t in sells)
        realized_pct = (realized / basis_sold * 100.0) if abs(basis_sold) > 1e-9 else None
        summary.append({
            "ticker": tk,
            "name": nm(tk),
            "n_trades": len(trs),
            "n_buys": len(buys),
            "n_sells": len(sells),
            "bought_eur": round(bought, 2),
            "sold_eur": round(sold, 2),
            "realized_eur": round(realized, 2) if sells else None,   # realized P&L on sells
            "realized_pct": round(realized_pct, 2) if realized_pct is not None else None,
            "net_invested_eur": round(bought - sold, 2),   # net € still committed
            "first_date": min(t["date"] for t in trs if t["date"]) if any(t["date"] for t in trs) else "",
            "last_date": max(t["date"] for t in trs if t["date"]) if any(t["date"] for t in trs) else "",
        })
    # most-traded first, then alphabetical — the dropdown order
    summary.sort(key=lambda s: (-s["n_trades"], s["ticker"]))
    ticker_order = [s["ticker"] for s in summary]

    return {
        "all": rows,                     # flat, date-ascending
        "by_ticker": by_ticker,          # ticker -> [trades]
        "summary": summary,              # per-ticker rollup
        "ticker_order": ticker_order,    # dropdown order (most-traded first)
        "n_total": len(rows),
    }


def _evolution(
    pnl_series: pd.DataFrame,
    monthly: pd.DataFrame,
    orders: pd.DataFrame,
    evolution: pd.DataFrame,
    prices: pd.DataFrame,
    snap: pd.DataFrame,
    nm,
) -> dict:
    """Profit-evolution data for the three toggle-driven charts:
      1) MAIN sleeves — Total / Defensive / Offensive, each with cumulative ROI%,
         real (inflation-adjusted) ROI%, and cumulative PnL€, so the chart can
         toggle ROI⇄PnL and Nominal⇄Real.
      2) BY SECTOR — cumulative ROI% + PnL€ per sector (built by _sector_charts;
         we add PnL€ here so it follows the same ROI⇄PnL toggle).
      3) BY TICKER — per-ticker cumulative ROI% + PnL€, grouped by sector, so the
         third chart can switch sectors and follow the metric toggle.

    Real ROI reuses the cumulative-inflation factor from `pnl_series` (Spain HICP):
        real = (1 + nominal) / (1 + infl_cum) - 1, applied per sleeve by month."""
    s = pnl_series.copy()
    s["date"] = pd.to_datetime(s["date"])

    # cumulative-inflation factor per month-end (1 + infl_cum), keyed by month start
    infl = pd.Series(dtype=float)
    if "infl_cum" in s:
        infl = (1.0 + s["infl_cum"]).set_axis(
            s["date"].dt.to_period("M").dt.to_timestamp("M")
        )
    est_by_month = {}
    if "infl_estimated" in s:
        est_by_month = dict(zip(
            s["date"].dt.to_period("M").dt.to_timestamp("M"), s["infl_estimated"]
        ))

    def real_of(months, roi_pct):
        """Deflate a nominal ROI% path by cumulative inflation, month-aligned."""
        out, est = [], []
        for mth, r in zip(months, roi_pct):
            ts = pd.to_datetime(mth)
            key = ts.to_period("M").to_timestamp("M")
            f = infl.get(key, np.nan) if not infl.empty else np.nan
            out.append(round((1 + r / 100.0) / f - 1.0, 4) * 100 if pd.notna(f) else None)
            est.append(bool(est_by_month.get(key, False)))
        return out, est

    # --- 1) MAIN sleeves: Total / Defensive / Offensive ---
    cat = bv.build_sector_monthly_margin(orders, evolution, prices,
                                         start=settings.CHART_START, group_col="category")
    sleeves = _sleeve_series(cat, real_of, monthly, pnl_series)

    # --- 3) BY TICKER, grouped by sector ---
    by_ticker = _ticker_series_by_sector(orders, evolution, prices, snap, nm)

    return {
        "dates": _dates(s["date"]),
        "sleeves": sleeves,                 # {dates, series:[{key,label,roi_pct,real_roi_pct,real_estimated,pnl_eur,final_*}]}
        "by_ticker": by_ticker,             # {sectors:[...], default, byname:{sector:{series:[...]}}}
    }


def _sleeve_series(cat: pd.DataFrame, real_of, monthly=None, pnl_series=None) -> dict:
    """Total / Defensive / Offensive monthly ROI%, real ROI% and PnL€ — built on a
    single DEPOSIT-BASED valuation so all three lines reconcile EXACTLY with the
    header KPI (Total) and sum correctly (Def + Off = Total) at every month.

    The trick that makes it consistent (2026-07-28): deposits have no sleeve tag and
    dividends/parked cash land in cash ledgers, so a naive per-sleeve buy-cost ROI
    neither matches the header nor sums. Instead we anchor to two things we DO trust:
      • Total value & deposits per month come from `pnl_series` (= the header path).
      • Offensive is fully invested in assets (no parked offensive cash), so its base
        is its net-invested (cum_buy − cum_sell) and its value comes from the grid.
    Then everything else is defined by difference so the identity holds:
        base_total      = deposits                         (funded capital = header base)
        base_offensive  = offensive net-invested
        base_defensive  = base_total − base_offensive      (absorbs parked cash + divs)
        value_total     = portfolio value                  (from pnl_series)
        value_offensive = offensive grid value
        value_defensive = value_total − value_offensive
        pnl_sleeve      = value_sleeve − base_sleeve        (⇒ Σ pnl = header pnl)
        roi_sleeve      = pnl_sleeve / base_sleeve
    Dividends (all effectively Offensive here) and parked cash (Defensive) fall out
    correctly because they're inside value_total but not in the buy/sell flows.
    Falls back to the old grid margin only if pnl_series is unavailable."""
    if cat.empty:
        return {"series": []}
    cat = cat.copy()
    cat["cat"] = cat["category"].astype(str).str.lower()
    cat = cat.sort_values("month")

    # per-month offensive net-invested + grid value, keyed by month-end timestamp
    def _keyed(df, col):
        d = df.copy()
        d["me"] = pd.to_datetime(d["month"]).dt.to_period("M").dt.to_timestamp("M")
        return dict(zip(d["me"], d[col]))

    off = cat[cat["cat"] == "offensive"].copy()
    off["netinv"] = off["cum_buy_eur"] - off["cum_sell_eur"]
    off_netinv = _keyed(off, "netinv")
    off_value = _keyed(off, "value_eur")

    # authoritative total value + deposits per month-end from the header path
    tv, dep = {}, {}
    if pnl_series is not None and not pnl_series.empty:
        p = pnl_series.copy()
        p["me"] = pd.to_datetime(p["date"]).dt.to_period("M").dt.to_timestamp("M")
        tv = dict(zip(p["me"], p["total_eur"]))
        dep = dict(zip(p["me"], p["invested_eur"]))

    # month-end axis = union of the grid months (keeps the same x as before)
    month_vals = sorted(off["month"].unique()) if not off.empty else sorted(cat["month"].unique())
    months = _dates(pd.Series(month_vals))

    # grid fallback margin (pnl/cum_buy) if we ever lack the header path
    grid_pnl = {}
    if not tv:
        g = cat.copy()
        g["pnl"] = g["value_eur"] + g["cum_sell_eur"] - g["cum_buy_eur"]

    def me_of(mth):
        return pd.to_datetime(mth).to_period("M").to_timestamp("M")

    def build(key):
        roi, pnl = [], []
        for mth in months:
            me = me_of(mth)
            base_off = off_netinv.get(me, np.nan)
            val_off = off_value.get(me, np.nan)
            base_tot = dep.get(me, np.nan)
            val_tot = tv.get(me, np.nan)
            if key == "total":
                base, val = base_tot, val_tot
            elif key == "offensive":
                base, val = base_off, val_off
            else:  # defensive = total − offensive
                base = base_tot - base_off if pd.notna(base_tot) and pd.notna(base_off) else np.nan
                val = val_tot - val_off if pd.notna(val_tot) and pd.notna(val_off) else np.nan
            if pd.notna(base) and abs(base) > 1e-9 and pd.notna(val):
                p_eur = val - base
                pnl.append(round(float(p_eur), 2))
                roi.append(round(p_eur / base * 100, 3))
            else:
                pnl.append(None)
                roi.append(None)
        return roi, pnl

    def pack(key, label):
        roi, pnl = build(key)
        if all(r is None for r in roi):
            return None
        real, est = real_of(months, [r if r is not None else 0.0 for r in roi])
        # blank real where nominal is missing
        real = [rr if roi[i] is not None else None for i, rr in enumerate(real)]
        final_roi = next((r for r in reversed(roi) if r is not None), None)
        final_pnl = next((p for p in reversed(pnl) if p is not None), None)
        return {
            "key": key, "label": label,
            "months": months,
            "roi_pct": roi,
            "real_roi_pct": real,
            "real_estimated": est,
            "pnl_eur": pnl,
            "final_roi_pct": round(float(final_roi), 2) if final_roi is not None else None,
            "final_pnl_eur": round(float(final_pnl), 2) if final_pnl is not None else None,
        }

    series = [x for x in (pack("total", "Total"),
                          pack("defensive", "Defensive"),
                          pack("offensive", "Offensive")) if x]
    dates = series[0]["months"] if series else []
    return {"dates": dates, "series": series}


def _ticker_series_by_sector(orders, evolution, prices, snap, nm) -> dict:
    """Per-ticker cumulative ROI% + PnL€ over time, grouped by the ticker's sector.
    Ledger-cash tickers (settlement balances) are excluded. The default sector is
    Emerging Markets when present, else the largest currently-held sector."""
    tk = bv.build_sector_monthly_margin(orders, evolution, prices,
                                        start=settings.CHART_START, group_col="ticker")
    if tk.empty:
        return {"sectors": [], "default": None, "byname": {}}
    tk = tk.copy()
    tk["pnl_eur"] = tk["value_eur"] + tk["cum_sell_eur"] - tk["cum_buy_eur"]
    tk["ticker"] = tk["ticker"].astype(str).str.upper()

    # ticker -> sector map (from orders); drop ledger-cash tickers
    tmap = (
        orders.assign(ticker=lambda d: d["ticker"].astype(str).str.upper(),
                      category=lambda d: d["category"].astype(str).str.lower())
    )
    ledger = set(
        tmap.groupby("ticker")["category"]
        .agg(lambda c: set(c).issubset(bv.NON_POSITION_CATEGORIES))
        .pipe(lambda x: x[x].index)
    )
    sec_of = (
        tmap[["ticker", "sector"]].drop_duplicates("ticker")
        .set_index("ticker")["sector"].map(lambda x: str(x).title()).to_dict()
    )

    latest_month = tk["month"].max()
    # current value per held sector (for default + ordering)
    held = snap.copy()
    held = held[held["holding_value_eur"].abs() > 1e-6]
    sec_value = held.groupby(held["sector"].map(lambda x: str(x).title()))["holding_value_eur"].sum()

    byname: dict = {}
    for tkr in tk["ticker"].unique():
        if tkr in ledger:
            continue
        sector = sec_of.get(tkr)
        if not sector or sector.lower() == "cash":
            continue
        gd = tk[tk["ticker"] == tkr].sort_values("month")
        gd = gd[gd["margin"].notna()]
        if gd.empty:
            continue
        h = gd[gd["value_eur"] > 1.0]
        if h.empty:
            continue
        last_held = h["month"].max()
        gd = gd[gd["month"] <= last_held]
        months = _dates(gd["month"])
        entry = {
            "ticker": tkr,
            "label": nm(tkr),
            "months": months,
            "roi_pct": (gd["margin"] * 100).round(2).tolist(),
            "pnl_eur": gd["pnl_eur"].round(2).tolist(),
            "final_roi_pct": round(float(gd["margin"].iloc[-1] * 100), 2),
            "final_pnl_eur": round(float(gd["pnl_eur"].iloc[-1]), 2),
            "closed": bool(last_held < latest_month),
        }
        byname.setdefault(sector, {"series": []})["series"].append(entry)

    # order tickers within each sector by |final PnL| desc for a stable legend
    for sec in byname:
        byname[sec]["series"].sort(key=lambda e: -abs(e["final_pnl_eur"]))

    # sector list ordered by current holding value (largest first)
    sectors = sorted(byname.keys(), key=lambda sname: -float(sec_value.get(sname, 0.0)))
    default = "Emerging Markets" if "Emerging Markets" in sectors else (sectors[0] if sectors else None)
    return {"sectors": sectors, "default": default, "byname": byname}


def _sector_charts(sector: pd.DataFrame) -> dict:
    """Cumulative ROI line per sector (for the 'by sector' evolution chart), plus
    buy/sell trade markers."""
    if sector.empty:
        return {"series": []}
    sec = sector.copy()
    sec["pnl"] = sec["value_eur"] + sec["cum_sell_eur"] - sec["cum_buy_eur"]
    out = []
    for s in sorted(sec["sector"].dropna().unique()):
        d = sec[sec["sector"] == s].sort_values("month")
        d = d[d["margin"].notna()]
        if d.empty:
            continue
        held = d[d["value_eur"] > 1.0]
        if held.empty:
            continue
        last_held = held["month"].max()
        d = d[d["month"] <= last_held]
        buys = d[d["buy_eur"] > 0.0]
        sells = d[d["sell_eur"] > 0.0]
        out.append({
            "sector": str(s).title(),
            "months": _dates(d["month"]),
            "roi_pct": (d["margin"] * 100).round(2).tolist(),
            "pnl_eur": d["pnl"].round(2).tolist(),
            "final_roi_pct": float(d["margin"].iloc[-1] * 100),
            "final_pnl_eur": float(d["pnl"].iloc[-1]),
            "closed": bool(last_held != sec["month"].max()),
            # trade markers carry both metrics so they sit on whichever line is shown
            "buys": {"months": _dates(buys["month"]),
                     "roi_pct": (buys["margin"] * 100).round(2).tolist(),
                     "pnl_eur": buys["pnl"].round(2).tolist()},
            "sells": {"months": _dates(sells["month"]),
                      "roi_pct": (sells["margin"] * 100).round(2).tolist(),
                      "pnl_eur": sells["pnl"].round(2).tolist()},
        })
    return {"series": out}


# One small comparison chart per sector (Cash, Emerging Markets, Energy, Industry):
# the current positions inside that sector, their value & PnL.
def _sector_positions(snap: pd.DataFrame, nm) -> dict:
    d = snap.copy()
    d = d[d["holding_value_eur"].abs() > 1e-6]
    out = {}
    for sec in sorted(d["sector"].dropna().unique()):
        sd = d[d["sector"] == sec].sort_values("holding_value_eur", ascending=True)
        out[str(sec).title()] = {
            "tickers": [str(t).upper() for t in sd["ticker"]],
            "names": [nm(t) for t in sd["ticker"]],
            "values": sd["holding_value_eur"].round(2).tolist(),
            "pnl": [float(x or 0.0) for x in sd.get("pnl_eur", pd.Series([0] * len(sd)))],
            "pnl_pct": [
                (float(p) / float(b) * 100.0) if b and abs(float(b)) > 1e-6 else None
                for p, b in zip(sd["pnl_eur"], sd["buy_cost_eur"])
            ],
        }
    return out


def _benchmark_index_status(pnl_series: pd.DataFrame) -> dict:
    """Probe Yahoo for the benchmark index symbols and report, per symbol, whether
    the fetch succeeded and the LAST REAL quote date (before any forward-fill).

    build_visuals.benchmark_growth() swallows Yahoo errors silently and just drops
    the index lines, so on its own the dashboard can't tell a fresh pull from a
    failed one. This gives the page an explicit freshness/failure signal so a
    refresh never shows stale index data as if it were current.
    Returns {ok, as_of (max last-quote date), symbols:{name:{symbol,ok,last_quote}}}.
    """
    start = pd.to_datetime(pnl_series["date"].iloc[0])
    end = pd.Timestamp.now().normalize()
    syms = dict(bv.INDEX_BENCHMARKS)  # name -> yahoo symbol
    syms["EUR/USD"] = "EURUSD=X"
    out = {"ok": False, "as_of": None, "error": None, "symbols": {}}
    try:
        close = bv.index_closes(list(syms.values()), start, end)
        out["source"] = "local cache (data/raw/)" if (settings.PRICE_CACHE.exists() and not bv.LIVE_DATA) else "Yahoo Finance"
        last_dates = []
        for name, sym in syms.items():
            ser = close[sym].dropna() if sym in close else pd.Series(dtype=float)
            ok = not ser.empty
            last = ser.index[-1] if ok else None
            if ok:
                last_dates.append(last)
            out["symbols"][name] = {
                "symbol": sym,
                "ok": ok,
                "last_quote": last.strftime("%Y-%m-%d") if ok else None,
            }
        # "ok" only if every priced index (not the FX helper) came back.
        idx_ok = all(out["symbols"][n]["ok"] for n in bv.INDEX_BENCHMARKS)
        out["ok"] = idx_ok
        out["as_of"] = max(last_dates).strftime("%Y-%m-%d") if last_dates else None
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def _benchmarks(curves: pd.DataFrame, end_returns: dict, pnl_series: pd.DataFrame) -> dict:
    infl_total = pnl_series["infl_cum"].iloc[-1] * 100 if "infl_cum" in pnl_series else None
    order = bv.BENCHMARK_ORDER
    cols = [c for c in order if c in curves.columns] + \
           [c for c in curves.columns if c not in order]
    series = []
    for name in cols:
        series.append({
            "name": name,
            "values": curves[name].round(3).tolist(),
            "final": float(curves[name].iloc[-1]),
        })
    bars = sorted(end_returns.items(), key=lambda kv: kv[1])
    which = set(bv.INDEX_BENCHMARKS) | set(bv.DERIVED_BENCHMARKS)  # market-data benchmarks
    for s in series:
        s["source"] = "yahoo" if s["name"] in which else (
            "portfolio" if s["name"] == bv.PORTFOLIO_LABEL else "fixed_rate")
    # weekly closes from scripts/strategy_comparison.py, when available: a finer line
    # than month-ends for the same lump sum on the same days
    wk_p = CSV_DIR / "benchmark_curves_weekly.csv"
    dates = _dates(pd.Series(curves.index))
    if wk_p.exists():
        wk = pd.read_csv(wk_p, parse_dates=["date"]).set_index("date")
        if bv.PORTFOLIO_LABEL in wk:
            dates = _dates(pd.Series(wk.index))
            series = [{**s, "values": wk[s["name"]].round(3).tolist(), "final": float(wk[s["name"]].iloc[-1])}
                      for s in series if s["name"] in wk]
    return {
        "dates": dates,
        "series": series,
        "bars": {"names": [k for k, _ in bars], "values": [round(v, 3) for _, v in bars]},
        "inflation_pct": infl_total,
        "index_status": _benchmark_index_status(pnl_series),
    }


def _dividends(div_months, div_stocks, snap, divs, nm, div_total) -> dict:
    dm = div_months.copy()
    yoc = bv.dividend_yield_on_cost(divs, snap)
    return {
        "total_eur": div_total,
        "monthly": {
            "months": _dates(dm["month"]) if not dm.empty else [],
            "eur": dm["eur_div"].round(2).tolist() if not dm.empty else [],
            "usd_in_eur": dm["usd_div_in_eur"].round(2).tolist() if not dm.empty else [],
            "cumulative": dm["total"].cumsum().round(2).tolist() if not dm.empty else [],
        },
        "by_stock": [
            {"ticker": str(r["ticker"]).upper(), "name": nm(r["ticker"]),
             "eur": float(r["eur"]), "currency": str(r["currency"]), "n": int(r["n"])}
            for _, r in div_stocks.sort_values("eur", ascending=False).iterrows()
        ],
        "yield_on_cost": [
            {"ticker": str(r["ticker"]).upper(), "name": nm(r["ticker"]),
             "yoc_pct": float(r["yield_on_cost"]), "eur": float(r["eur"])}
            for _, r in yoc.iterrows()
        ],
    }


# --------------------------------------------------------------------------- #
# Rebalancing — targets come from scripts/settings.py (TARGETS)
# --------------------------------------------------------------------------- #
def _rebalance(snap: pd.DataFrame, nm) -> dict:
    """Target-vs-current allocation in two tiers (sleeves, then the stocks inside
    the Stocks sleeve), with € drift and the buy/sell action that restores target.
    cur_pct / tgt_pct are % of the TOTAL portfolio so tiers are comparable."""
    d = snap.copy()
    d = d[d["holding_value_eur"].abs() > 1e-6].copy()
    d["ticker"] = d["ticker"].astype(str).str.upper()
    d["val"] = pd.to_numeric(d["holding_value_eur"], errors="coerce").fillna(0.0)
    total = float(d["val"].sum())
    if total <= 0:
        return {"total_eur": 0.0, "tiers": []}

    holdings, targets = settings.HOLDINGS, settings.CURRENT_TARGETS
    live = [tk for tk in holdings if targets[tk] > 0 or (d["ticker"] == tk).any()]
    val = {tk: float(d.loc[d["ticker"] == tk, "val"].sum()) for tk in live}
    other_cash = total - sum(val.values())  # distributions waiting for the next rebalance

    def row(label, cur_eur, tgt_eur, parent_cur=None, parent_tgt_share=None, note=""):
        drift = cur_eur - tgt_eur           # +over / -under
        r = {
            "label": label,
            "cur_eur": round(cur_eur, 2),
            "cur_pct": round(cur_eur / total * 100.0, 2),
            "tgt_eur": round(tgt_eur, 2),
            "tgt_pct": round(tgt_eur / total * 100.0, 2),
            "drift_eur": round(drift, 2),           # + = overweight
            "action_eur": round(-drift, 2),         # + = buy, - = sell
            "note": note,
        }
        if parent_cur is not None and parent_cur > 1e-6 and parent_tgt_share is not None:
            r["cur_in_parent"] = round(cur_eur / parent_cur * 100.0, 1)
            r["tgt_in_parent"] = round(parent_tgt_share * 100.0, 1)
            r["action_in_bucket_eur"] = round(parent_cur * parent_tgt_share - cur_eur, 2)
        return r

    sleeves: dict[str, list[str]] = {}
    for tk in live:
        sleeves.setdefault(holdings[tk].sleeve, []).append(tk)

    sleeve_rows = []
    for name, tks in sleeves.items():
        cur = sum(val[t] for t in tks)
        w = sum(targets[t] for t in tks)
        held = " + ".join(nm(t) for t in tks if targets[t] > 0)
        sleeve_rows.append(row(f"{name} · {held}" if held else name, cur, total * w, total, w))
    if abs(other_cash) > 1:
        sleeve_rows.append(row("Uninvested cash (distributions)", other_cash, 0.0,
                               note="reinvested at the next rebalance"))
    tiers = [{"title": "Sleeves — target ⅓ Cash / ⅓ Gold / ⅓ Stocks", "rows": sleeve_rows}]

    stocks = [t for t in sleeves.get("Stocks", []) if targets[t] > 0]
    if len(stocks) > 1:
        cur_st = sum(val[t] for t in stocks)
        w_st = sum(targets[t] for t in stocks)
        stock_rows = [row(f"{holdings[t].country} · {nm(t)}", val[t], total * targets[t],
                          cur_st, targets[t] / w_st) for t in stocks]
        split = " / ".join(f"{targets[t] / w_st:.0%} {holdings[t].country}" for t in stocks)
        tiers.append({"title": f"Inside Stocks — {split}", "rows": stock_rows})

    return {"total_eur": round(total, 2), "tiers": tiers}


_HEAT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _heat_grid_from_returns(dates: pd.Series, ret: pd.Series) -> dict:
    """Lay a per-month return series out on a year × month grid.

    `dates` are month-end timestamps and `ret` their (fractional) period returns.
    Also compounds the monthly cells into a cumulative (time-weighted) grid so the
    two views stay consistent month to month. Returns percentages rounded to 2 dp;
    no-data cells are None. Rows = years ascending, cols = Jan…Dec.
    """
    d = pd.to_datetime(pd.Series(dates)).reset_index(drop=True)
    r = pd.Series(ret).reset_index(drop=True).astype(float)
    df = pd.DataFrame({"date": d, "ret": r})
    df["cum"] = (1.0 + df["ret"].fillna(0.0)).cumprod() - 1.0
    df.loc[df["ret"].isna(), "cum"] = np.nan
    df["year"] = df["date"].dt.year
    df["mon"] = df["date"].dt.month

    years = sorted(int(y) for y in df["year"].unique())
    monthly, cumulative = [], []
    for y in years:
        mrow = [None] * 12
        crow = [None] * 12
        for _, row in df[df["year"] == y].iterrows():
            i = int(row["mon"]) - 1
            if pd.notna(row["ret"]):
                mrow[i] = round(float(row["ret"]) * 100, 2)
            if pd.notna(row["cum"]):
                crow[i] = round(float(row["cum"]) * 100, 2)
        monthly.append(mrow)
        cumulative.append(crow)
    return {
        "years": [str(y) for y in years],
        "months": list(_HEAT_MONTHS),
        "monthly": monthly,
        "cumulative": cumulative,
    }


def _sector_heat_grids(sector: pd.DataFrame) -> list[dict]:
    """One monthly-returns heatmap grid per sector.

    Uses the SAME deposit-neutral period return as the portfolio total, but the
    "deposit" for a sector is the net new capital moved into it that month:
        flow_t   = buy_eur_t − sell_eur_t
        r_t      = (value_t − value_{t-1} − flow_t) / value_{t-1}
    so a purchase (money in) or a partial sell (money out) is never mistaken for a
    gain — only genuine price movement of what was held shows up. The first month a
    sector holds anything has no prior value; its return is taken as that month's
    profit over the capital deployed so far (value + sells − buys) / buys, matching
    the sector line's margin convention. Sectors are ordered by current value (the
    biggest holdings first) so the dropdown leads with what matters.

    Each grid carries the same shape as the portfolio grid plus a `sector` label and
    a `closed` flag (True once the sector is fully sold), so the frontend can reuse
    drawHeat unchanged.
    """
    if sector is None or sector.empty:
        return []
    sec = sector.copy()
    sec["month"] = pd.to_datetime(sec["month"])
    out = []
    # order sectors by their latest month-end value (largest first)
    last_month = sec["month"].max()
    latest_val = (
        sec[sec["month"] == last_month]
        .groupby("sector")["value_eur"].sum()
        .sort_values(ascending=False)
    )
    order = list(latest_val.index) + [
        s for s in sorted(sec["sector"].dropna().unique()) if s not in latest_val.index
    ]
    for name in order:
        if pd.isna(name):
            continue
        d = sec[sec["sector"] == name].sort_values("month").reset_index(drop=True)
        # trim to the months this sector actually held something (value > €1),
        # so a fully-sold sector stops instead of trailing flat zeros.
        held = d[d["value_eur"] > 1.0]
        if held.empty:
            continue
        d = d[d["month"] <= held["month"].max()].reset_index(drop=True)
        flow = d["buy_eur"] - d["sell_eur"]
        prev_val = d["value_eur"].shift(1)
        ret = (d["value_eur"] - prev_val - flow) / prev_val
        # first month held: no prior value -> profit over capital deployed so far
        first_i = d.index[d["value_eur"] > 1.0][0]
        base0 = d["cum_buy_eur"].iloc[first_i]
        if base0 and abs(base0) > 1e-9:
            ret.iloc[first_i] = (
                d["value_eur"].iloc[first_i]
                + d["cum_sell_eur"].iloc[first_i]
                - base0
            ) / base0
        # a €0-prior-value month (re-entry after full exit) can't have a % return
        ret = ret.where(np.isfinite(ret))
        grid = _heat_grid_from_returns(d["month"], ret)
        grid["sector"] = str(name).title()
        grid["closed"] = bool(held["month"].max() < last_month)
        out.append(grid)
    return out


def _returns_heatmap(pnl_series: pd.DataFrame, sector: pd.DataFrame | None = None) -> dict:
    """Return % laid out on a year × month grid, in two views:

      - "monthly": the PERIOD return of each month (month-over-month change),
      - "cumulative": the running, compounded (time-weighted) return since inception.

    Monthly return r_t = (value_t - value_{t-1} - deposit_t) / value_{t-1}, where
    deposit_t = invested_t - invested_{t-1}. This is the SAME deposit-neutral
    definition used by risk_metrics / month_stats — a contribution is never counted
    as a gain (the money-weighted trap). The inception month has no prior value, so
    its period return is taken as that month's ROI (the gain earned since the first
    deposit).

    cumulative_t = Π_{i≤t} (1 + r_i) − 1, so the two grids are consistent month to
    month: the cumulative cell is the compounding of every monthly cell up to it.

    When `sector` (the build_sector_monthly_margin grid) is given, a `by_sector`
    list carries the SAME per-month grid for each individual sector, so a dropdown
    can switch the heatmap between the whole portfolio and one sector at a time.

    Values are percentages, rounded to 2 dp; cells with no data are None. Rows are
    years (ascending), columns are Jan…Dec.
    """
    s = pnl_series.copy().reset_index(drop=True)
    empty = {"years": [], "months": [], "monthly": [], "cumulative": [],
             "by_sector": []}
    if s.empty:
        return empty
    s["date"] = pd.to_datetime(s["date"])
    s["deposit"] = s["invested_eur"].diff()
    prev_val = s["total_eur"].shift(1)
    ret = (s["total_eur"] - prev_val - s["deposit"]) / prev_val
    # inception month has no prior value -> use that month's ROI as its period return
    if pd.notna(s["roi"].iloc[0]):
        ret.iloc[0] = s["roi"].iloc[0]

    total = _heat_grid_from_returns(s["date"], ret)
    total["by_sector"] = _sector_heat_grids(sector)
    return total


def _month_stats(pnl_series: pd.DataFrame, monthly: pd.DataFrame, div_months) -> dict:
    """Statistics for the current (latest) month vs the previous month-end."""
    s = pnl_series.copy().reset_index(drop=True)
    if len(s) < 2:
        return {}
    cur, prev = s.iloc[-1], s.iloc[-2]
    m = monthly.copy()
    m["date"] = pd.to_datetime(m["date"])
    deposit = float(cur["invested_eur"] - prev["invested_eur"])
    # Month price return, deposits removed.
    month_ret = (cur["total_eur"] - prev["total_eur"] - deposit) / prev["total_eur"] if prev["total_eur"] else 0.0
    dm = div_months.copy()
    this_month = pd.to_datetime(cur["date"]).to_period("M")
    div_this = 0.0
    if not dm.empty:
        dm["p"] = dm["month"].dt.to_period("M")
        hit = dm[dm["p"] == this_month]
        div_this = float(hit["total"].sum()) if not hit.empty else 0.0
    return {
        "month_label": pd.to_datetime(cur["date"]).strftime("%B %Y"),
        "value_eur": float(cur["total_eur"]),
        "value_change_eur": float(cur["total_eur"] - prev["total_eur"]),
        "month_return_pct": float(month_ret * 100),
        "pnl_change_eur": float(cur["pnl_eur"] - prev["pnl_eur"]),
        "roi_now_pct": float(cur["roi"] * 100),
        "roi_change_pp": float((cur["roi"] - prev["roi"]) * 100),
        "deposit_eur": deposit,
        "dividends_eur": div_this,
        "total_margin_pct": float(m["total_margin"].iloc[-1] * 100),
        "def_margin_pct": float(m["def_margin"].iloc[-1] * 100),
        "off_margin_pct": float(m["off_margin"].iloc[-1] * 100),
    }


if __name__ == "__main__":
    print(json.dumps(build_payload(), indent=2)[:2000])
