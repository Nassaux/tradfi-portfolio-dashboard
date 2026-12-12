#!/usr/bin/env python3
"""
Run full daily portfolio pipeline in one command:
1) Pull prices (from the local cache in data/raw/, or Yahoo Finance with --live)
2) Rebuild holdings evolution/snapshot
3) Export analysis tables and charts
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import settings


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--orders-file", default="csv/orders_clean_adjusted_with_div.csv")
    p.add_argument("--prices-file", default="csv/daily_prices_from_orders.csv")
    p.add_argument("--unresolved-file", default="csv/unresolved_tickers.csv")
    p.add_argument("--holdings-evolution-file", default="csv/holdings_valuation_evolution.csv")
    p.add_argument("--holdings-snapshot-file", default="csv/holdings_snapshot_latest.csv")
    p.add_argument("--portfolio-ts-file", default="csv/portfolio_value_timeseries.csv")
    # Generated tables (CSV) go in csv/; charts (PNG) go in output/.
    p.add_argument("--csv-dir", default="csv")
    p.add_argument("--output-dir", default="output")
    p.add_argument("--chart-start", default=settings.CHART_START)
    p.add_argument("--live", action="store_true",
                   help="Re-download prices from Yahoo instead of using the local cache.")
    p.add_argument("--png", action="store_true",
                   help="Also rebuild the matplotlib PNG reports in output/ (the web dashboard doesn't need them).")
    p.add_argument("--no-visuals", action="store_true",
                   help="Kept for compatibility: PNG reports are skipped unless --png is given.")
    return p.parse_args()


SCRIPT_DIR = Path(__file__).parent
PROJECT_DIR = SCRIPT_DIR.parent


def run_step(cmd: list[str]) -> None:
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=PROJECT_DIR)


def load_csv(path: Path, date_cols: list[str] | None = None) -> pd.DataFrame:
    df = pd.read_csv(path)
    if date_cols:
        for c in date_cols:
            if c in df.columns:
                df[c] = pd.to_datetime(df[c])
    return df


def to_upper_str(df: pd.DataFrame, cols: list[str]) -> None:
    for c in cols:
        if c in df.columns:
            df[c] = df[c].astype(str).str.strip().str.upper()


def usd_eur_series(prices: pd.DataFrame) -> pd.DataFrame:
    """Daily 1 USD in EUR, recovered from any USD-quoted asset stored in EUR
    (price_order_currency / price_quote_ccy). Columns: date, usd_in_eur.

    The price file has no explicit USD->EUR row (USD cash is stored in USD at 1.0),
    so without this the USD positions would get a missing FX rate and silently
    drop out of the EUR totals."""
    df = prices.copy()
    df["date"] = pd.to_datetime(df["date"])
    mask = (
        (df["quote_currency"].astype(str).str.upper() == "USD")
        & (df["order_currency"].astype(str).str.upper() == "EUR")
        & (pd.to_numeric(df["price_quote_ccy"], errors="coerce").abs() > 1e-9)
    )
    fx = df[mask].copy()
    fx["usd_in_eur"] = fx["price_order_currency"] / fx["price_quote_ccy"]
    return fx.groupby("date", as_index=False)["usd_in_eur"].median().sort_values("date")


def get_usd_to_eur(prices: pd.DataFrame) -> float:
    fx = usd_eur_series(prices)
    if fx.empty:
        raise RuntimeError("No USD-quoted asset priced in EUR found to derive USD->EUR.")
    return float(fx["usd_in_eur"].iloc[-1])


def build_enriched_snapshot(
    orders: pd.DataFrame, prices: pd.DataFrame, usd_to_eur: float
) -> pd.DataFrame:
    def signed_qty(row: pd.Series) -> float:
        a = row["action"]
        q = float(row["quantity"])
        if a in {"B", "DEP", "DIV"}:
            return q
        if a == "S":
            return -q
        return 0.0

    o = orders.copy()
    o["signed_qty"] = o.apply(signed_qty, axis=1)

    positions = (
        o.groupby(["ticker", "currency"], as_index=False)["signed_qty"]
        .sum()
        .rename(columns={"currency": "order_currency", "signed_qty": "position_qty"})
    )
    positions = positions[positions["position_qty"].abs() > 1e-12].copy()

    latest_prices = (
        prices.sort_values("date")
        .groupby(["ticker", "order_currency"], as_index=False)
        .last()[["ticker", "order_currency", "date", "price_order_currency"]]
        .rename(columns={"date": "price_date_used", "price_order_currency": "latest_price"})
    )

    snap = positions.merge(latest_prices, on=["ticker", "order_currency"], how="left")
    if snap["latest_price"].isna().any():
        missing = snap[snap["latest_price"].isna()][["ticker", "order_currency"]]
        raise RuntimeError(
            "Missing prices for positions:\n" + missing.to_string(index=False)
        )

    snap["holding_value_order_ccy"] = snap["position_qty"] * snap["latest_price"]
    snap["holding_value_eur"] = np.where(
        snap["order_currency"].eq("EUR"),
        snap["holding_value_order_ccy"],
        snap["holding_value_order_ccy"] * usd_to_eur,
    )

    meta = (
        o.sort_values("order_date")
        .drop_duplicates("ticker", keep="last")[
            ["ticker", "category", "asset_type", "country", "sector"]
        ]
    )
    snap = snap.merge(meta, on="ticker", how="left")

    # User rule for EUR/USD classification.
    snap.loc[snap["ticker"].eq("EUR"), ["category", "asset_type", "country", "sector"]] = [
        "DEFENSIVE",
        "CASH",
        "EUROPE",
        "CASH",
    ]
    snap.loc[snap["ticker"].eq("USD"), ["category", "asset_type", "country", "sector"]] = [
        "DEFENSIVE",
        "CASH",
        "USA",
        "CASH",
    ]

    for c in ["category", "asset_type", "country", "sector"]:
        snap[c] = snap[c].replace("", np.nan).fillna("UNKNOWN")

    total = float(snap["holding_value_eur"].sum())
    snap["weight_pct"] = np.where(total != 0.0, 100.0 * snap["holding_value_eur"] / total, 0.0)
    return snap.sort_values("holding_value_eur", ascending=False).reset_index(drop=True)


def save_group_tables(snapshot: pd.DataFrame, out_dir: Path) -> None:
    for c in ["category", "asset_type", "sector", "country"]:
        g = (
            snapshot.groupby(c, as_index=False)["holding_value_eur"]
            .sum()
            .sort_values("holding_value_eur", ascending=False)
        )
        total = g["holding_value_eur"].sum()
        g["weight_pct"] = np.where(total != 0.0, 100.0 * g["holding_value_eur"] / total, 0.0)
        g.to_csv(out_dir / f"current_positions_by_{c}.csv", index=False)


def build_monthly_margin(
    orders: pd.DataFrame, holdings_evo: pd.DataFrame, prices: pd.DataFrame, chart_start: str
) -> pd.DataFrame:
    o = orders.copy()
    p = prices.copy()

    o["order_date"] = pd.to_datetime(o["order_date"])
    p["date"] = pd.to_datetime(p["date"])

    # match notebook behavior
    for c in ["ticker", "currency", "action", "category"]:
        if c in o.columns:
            o[c] = o[c].astype(str).str.strip()
    o["ticker"] = o["ticker"].str.upper()
    o["currency"] = o["currency"].str.upper()
    o["action"] = o["action"].str.upper()
    o["category"] = o["category"].str.title()

    p["ticker"] = p["ticker"].astype(str).str.strip().str.upper()
    p["order_currency"] = p["order_currency"].astype(str).str.strip().str.upper()

    def signed_qty(row: pd.Series) -> float:
        a = row["action"]
        q = float(row["quantity"])
        if a in ["B", "DEP", "DIV"]:
            return q
        if a == "S":
            return -q
        return 0.0

    o["signed_qty"] = o.apply(signed_qty, axis=1)

    daily_flows = (
        o.groupby(["order_date", "ticker", "currency"], as_index=False)["signed_qty"]
        .sum()
        .rename(columns={"order_date": "date", "currency": "order_currency"})
    )

    start_date = min(daily_flows["date"].min(), p["date"].min())
    end_date = p["date"].max()
    all_dates = pd.date_range(start_date, end_date, freq="D")

    pairs = daily_flows[["ticker", "order_currency"]].drop_duplicates().copy()
    base = pairs.assign(_k=1).merge(pd.DataFrame({"date": all_dates, "_k": 1}), on="_k").drop(columns="_k")

    positions_daily = (
        base.merge(daily_flows, on=["date", "ticker", "order_currency"], how="left")
        .fillna({"signed_qty": 0.0})
        .sort_values(["ticker", "order_currency", "date"])
    )
    positions_daily["position_qty"] = positions_daily.groupby(["ticker", "order_currency"])["signed_qty"].cumsum()
    positions_daily = positions_daily[positions_daily["position_qty"].abs() > 1e-12].copy()

    px = p[["date", "ticker", "order_currency", "price_order_currency"]].copy()
    px = px.sort_values(["ticker", "order_currency", "date"])

    valued = (
        positions_daily.merge(px, on=["date", "ticker", "order_currency"], how="left")
        .sort_values(["ticker", "order_currency", "date"])
    )
    valued["price_order_currency"] = valued.groupby(["ticker", "order_currency"])["price_order_currency"].ffill()

    fx_usd_eur = usd_eur_series(p)
    # daily calendar so weekend rows also get the last known rate
    fx_usd_eur = (
        pd.DataFrame({"date": pd.date_range(fx_usd_eur["date"].min(), p["date"].max(), freq="D")})
        .merge(fx_usd_eur, on="date", how="left")
        .ffill()
    )

    valued = valued.merge(fx_usd_eur, on="date", how="left").sort_values(["ticker", "order_currency", "date"])
    valued["usd_in_eur"] = valued["usd_in_eur"].ffill()

    valued["holding_value_order_ccy"] = valued["position_qty"] * valued["price_order_currency"]
    valued["holding_value_eur"] = np.where(
        valued["order_currency"].eq("EUR"),
        valued["holding_value_order_ccy"],
        valued["holding_value_order_ccy"] * valued["usd_in_eur"],
    )

    meta = (
        o.sort_values("order_date")
        .drop_duplicates("ticker", keep="last")[["ticker", "category"]]
        .copy()
    )
    valued = valued.merge(meta, on="ticker", how="left")
    valued["category"] = valued["category"].fillna("Unknown")

    # requested rule
    valued.loc[valued["ticker"].isin(["EUR", "USD"]), "category"] = "Defensive"

    daily_total = valued.groupby("date", as_index=False)["holding_value_eur"].sum().rename(columns={"holding_value_eur": "portfolio_value_eur"})
    daily_def = valued[valued["category"].eq("Defensive")].groupby("date", as_index=False)["holding_value_eur"].sum().rename(columns={"holding_value_eur": "defensive_value_eur"})
    daily_off = valued[valued["category"].eq("Offensive")].groupby("date", as_index=False)["holding_value_eur"].sum().rename(columns={"holding_value_eur": "offensive_value_eur"})

    daily_values = (
        daily_total.merge(daily_def, on="date", how="left")
        .merge(daily_off, on="date", how="left")
        .fillna(0)
        .sort_values("date")
    )

    orders_fx = o.merge(fx_usd_eur, left_on="order_date", right_on="date", how="left")
    orders_fx["usd_in_eur"] = orders_fx["usd_in_eur"].ffill().bfill()
    orders_fx["order_cost_eur"] = np.where(
        orders_fx["currency"].eq("EUR"),
        orders_fx["order_cost"],
        orders_fx["order_cost"] * orders_fx["usd_in_eur"],
    )

    dep = orders_fx[(orders_fx["action"].eq("DEP")) & (orders_fx["ticker"].isin(["EUR", "USD"]))].copy()
    dep["invested_eur"] = np.where(dep["currency"].eq("EUR"), dep["quantity"], dep["quantity"] * dep["usd_in_eur"])
    daily_invest_total = dep.groupby("order_date", as_index=False)["invested_eur"].sum().rename(columns={"order_date": "date"})

    tr = orders_fx[
        orders_fx["action"].isin(["B", "S"]) &
        orders_fx["category"].isin(["Defensive", "Offensive"])
    ].copy()

    tr["buy_eur"] = np.where(tr["action"].eq("B"), tr["order_cost_eur"], 0.0)
    tr["sell_eur"] = np.where(tr["action"].eq("S"), -tr["order_cost_eur"], 0.0)

    daily_def_buy = tr[tr["category"].eq("Defensive")].groupby("order_date", as_index=False)["buy_eur"].sum().rename(columns={"order_date": "date", "buy_eur": "def_buy_eur"})
    daily_def_sell = tr[tr["category"].eq("Defensive")].groupby("order_date", as_index=False)["sell_eur"].sum().rename(columns={"order_date": "date", "sell_eur": "def_sell_eur"})
    daily_off_buy = tr[tr["category"].eq("Offensive")].groupby("order_date", as_index=False)["buy_eur"].sum().rename(columns={"order_date": "date", "buy_eur": "off_buy_eur"})
    daily_off_sell = tr[tr["category"].eq("Offensive")].groupby("order_date", as_index=False)["sell_eur"].sum().rename(columns={"order_date": "date", "sell_eur": "off_sell_eur"})

    calendar = pd.DataFrame({"date": all_dates})
    daily_invest = (
        calendar.merge(daily_invest_total, on="date", how="left")
        .merge(daily_def_buy, on="date", how="left")
        .merge(daily_def_sell, on="date", how="left")
        .merge(daily_off_buy, on="date", how="left")
        .merge(daily_off_sell, on="date", how="left")
        .fillna(0)
        .sort_values("date")
    )

    daily_invest["invested_eur"] = daily_invest["invested_eur"].cumsum()
    daily_invest["def_buy_eur"] = daily_invest["def_buy_eur"].cumsum()
    daily_invest["def_sell_eur"] = daily_invest["def_sell_eur"].cumsum()
    daily_invest["off_buy_eur"] = daily_invest["off_buy_eur"].cumsum()
    daily_invest["off_sell_eur"] = daily_invest["off_sell_eur"].cumsum()

    perf = daily_values.merge(
        daily_invest[["date", "invested_eur", "def_buy_eur", "def_sell_eur", "off_buy_eur", "off_sell_eur"]],
        on="date",
        how="left",
    ).sort_values("date").ffill().fillna(0)

    perf["total_margin"] = (perf["portfolio_value_eur"] - perf["invested_eur"]) / perf["invested_eur"].replace(0, np.nan)
    perf["def_wealth"] = perf["defensive_value_eur"] + perf["def_sell_eur"]
    perf["def_margin"] = (perf["def_wealth"] - perf["def_buy_eur"]) / perf["def_buy_eur"].replace(0, np.nan)
    perf["off_wealth"] = perf["offensive_value_eur"] + perf["off_sell_eur"]
    perf["off_margin"] = (perf["off_wealth"] - perf["off_buy_eur"]) / perf["off_buy_eur"].replace(0, np.nan)

    monthly = (
        perf.set_index("date")[["total_margin", "def_margin", "off_margin"]]
        .resample("ME")
        .last()
        .reset_index()
        .sort_values("date")
    )
    # Current (incomplete) month: resample("ME") stamps its point at the future
    # month-END even though data only runs to the last real day. Clamp the final
    # label to the actual last data date so the line ends where the data does
    # (otherwise an early-July point plots as 07-31 — see build_visuals note).
    last_data_date = perf["date"].max()
    if not monthly.empty and monthly["date"].iloc[-1] > last_data_date:
        monthly.iloc[-1, monthly.columns.get_loc("date")] = last_data_date
    return monthly[monthly["date"] >= pd.to_datetime(chart_start)].copy()


def save_monthly_margin_plot(monthly: pd.DataFrame, out_png: Path) -> None:
    x = monthly["date"]
    total = monthly["total_margin"] * 100.0
    deff = monthly["def_margin"] * 100.0
    off = monthly["off_margin"] * 100.0

    fig, ax = plt.subplots(figsize=(13, 6))
    ax.plot(x, total, marker="o", linewidth=2, color="#1f77b4", label="Total")
    ax.plot(x, deff, marker="o", linewidth=2, color="#2ca02c", label="Defensive")
    ax.plot(x, off, marker="o", linewidth=2, color="#d62728", label="Offensive")
    ax.axhline(0, color="black", linewidth=1, alpha=0.6)
    ax.set_title("Monthly Profit Margin (%) - Total vs Defensive vs Offensive")
    ax.set_xlabel("Month")
    ax.set_ylabel("Profit Margin (%)")
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend()

    for series in [total, deff, off]:
        for xi, yi in zip(x, series):
            if pd.notna(yi):
                ax.annotate(f"{yi:.1f}%", (xi, yi), textcoords="offset points", xytext=(0, 7), ha="center", fontsize=7)

    plt.tight_layout()
    fig.savefig(out_png, dpi=140)
    plt.close(fig)


def resolve(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else PROJECT_DIR / path


def main() -> None:
    args = parse_args()
    orders_file = resolve(args.orders_file)
    prices_file = resolve(args.prices_file)
    unresolved_file = resolve(args.unresolved_file)
    holdings_evolution_file = resolve(args.holdings_evolution_file)
    holdings_snapshot_file = resolve(args.holdings_snapshot_file)
    portfolio_ts_file = resolve(args.portfolio_ts_file)
    csv_dir = resolve(args.csv_dir)
    out_dir = resolve(args.output_dir)
    csv_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: pull prices
    run_step(
        [
            sys.executable,
            str(SCRIPT_DIR / "download_prices_from_orders.py"),
            "--orders-file", str(orders_file),
            "--output-file", str(prices_file),
            "--unresolved-file", str(unresolved_file),
        ] + (["--live"] if args.live else [])
    )

    # Step 2: holdings evolution
    run_step(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_holdings_evolution.py"),
            "--orders-file", str(orders_file),
            "--prices-file", str(prices_file),
            "--evolution-out", str(holdings_evolution_file),
            "--snapshot-out", str(holdings_snapshot_file),
            "--portfolio-out", str(portfolio_ts_file),
        ]
    )

    orders = load_csv(orders_file, date_cols=["order_date"])
    prices = load_csv(prices_file, date_cols=["date"])
    holdings_evo = load_csv(holdings_evolution_file, date_cols=["date"])

    to_upper_str(orders, ["ticker", "currency", "action", "category", "asset_type", "country", "sector"])
    to_upper_str(prices, ["ticker", "order_currency"])
    to_upper_str(holdings_evo, ["ticker", "order_currency"])

    usd_to_eur = get_usd_to_eur(prices)
    snapshot = build_enriched_snapshot(orders, prices, usd_to_eur)
    snapshot.to_csv(csv_dir / "current_positions_snapshot_enriched.csv", index=False)
    save_group_tables(snapshot, csv_dir)

    # monthly_profit_margin.csv is a required input for build_visuals.py; the line
    # chart is the one legacy chart we keep (the bar_positions_*.png are superseded
    # by the dashboards and no longer generated).
    monthly = build_monthly_margin(orders, holdings_evo, prices, args.chart_start)
    monthly.to_csv(csv_dir / "monthly_profit_margin.csv", index=False)
    save_monthly_margin_plot(monthly, out_dir / "line_monthly_profit_margin_total_def_off.png")

    # Spanish income tax on the rebalancing sales and dividends
    run_step([sys.executable, str(SCRIPT_DIR / "spanish_tax.py")])
    # Rebalancing rules and benchmarks: return, risk, tax
    run_step([sys.executable, str(SCRIPT_DIR / "strategy_comparison.py")])

    print("\nData pipeline complete. CSVs refreshed in:", csv_dir.resolve())

    # Optional: matplotlib PNG reports (the web dashboard draws its own charts).
    if args.png and not args.no_visuals:
        print("\nRebuilding dashboards...")
        run_step([sys.executable, str(SCRIPT_DIR / "run_visuals.py")])

    print("\nFull update complete.")


if __name__ == "__main__":
    main()
