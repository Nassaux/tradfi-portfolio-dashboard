#!/usr/bin/env python3
"""Compare rebalancing rules and benchmarks on return, risk and Spanish tax.

Every strategy variant runs through the same simulation (generate_model_orders)
and the same tax engine (spanish_tax), starting with EUR 100,000 on the same day.
Benchmarks are bought once with the same EUR 100,000 (accumulating funds, so the
only tax is on the final sale).

Risk is measured on daily values over the same trading days:
  volatility   = annualised standard deviation of daily returns (x sqrt(252))
  max drawdown = largest fall from a previous peak
  Sharpe       = (annual return - cash return) / volatility

Outputs: csv/strategy_comparison.csv, csv/drawdowns.csv
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

import generate_model_orders as gmo
import settings as S
import spanish_tax as T
import build_visuals as bv
import browne
import portfolios

MODEL_LABEL = "Model: every 4 months"
VARIANTS = [
    # label, kwargs for gmo.simulate, short description, other holdings (None = the model's)
    ("Every month", dict(months=tuple(range(1, 13))), "first trading day of every month", None),
    (MODEL_LABEL, dict(), "Jan / May / Sep (the model)", None),
    ("Every 6 months", dict(months=(1, 7)), "Jan / Jul", None),
    ("Once a year", dict(months=(1,)), "January", None),
    ("Drift band ±5 pts", dict(band=0.05), "checked monthly, only when a holding is 5 points off target", None),
    ("Never rebalanced", dict(rebalance=False), "bought once, never rebalanced", None),
]


def risk_stats(value: pd.Series, cash_cagr: float | None = None) -> dict:
    value = value.dropna()
    rets = value.pct_change().dropna()
    years = (value.index[-1] - value.index[0]).days / 365.25
    total = value.iloc[-1] / value.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1
    vol = rets.std() * np.sqrt(252)
    dd = value / value.cummax() - 1
    trough = dd.idxmin()
    peak = value.loc[:trough].idxmax()
    out = {"total_return_pct": total * 100, "annual_return_pct": cagr * 100,
           "volatility_pct": vol * 100, "max_drawdown_pct": dd.min() * 100,
           "drawdown_peak": peak.date().isoformat(), "drawdown_trough": trough.date().isoformat()}
    if cash_cagr is not None:
        out["sharpe"] = (cagr - cash_cagr) / vol if vol > 0 else np.nan
    infl = inflation_per_year()
    if infl is not None:
        out["real_annual_return_pct"] = ((1 + cagr) / (1 + infl) - 1) * 100
    later = value.loc["2021":]   # worst fall leaving out the March 2020 crash
    out["max_drawdown_since_2021_pct"] = (later / later.cummax() - 1).min() * 100
    return out


def inflation_per_year() -> float | None:
    """Spanish HICP inflation per year over the months available in the cache."""
    if not S.HICP_CACHE.exists():
        return None
    h = pd.read_csv(S.HICP_CACHE)
    h = h[h["month"] >= S.HICP_START].sort_values("month")
    first, last = pd.Period(h["month"].iloc[0]), pd.Period(h["month"].iloc[-1])
    years = (last - first).n / 12
    return (h["hicp"].iloc[-1] / h["hicp"].iloc[0]) ** (1 / years) - 1 if years > 0 else None


def sale_tax_on_gain(gain: float, year: int) -> float:
    return T.savings_tax(max(gain, 0.0), year)


def pnl_by_holding(px: pd.DataFrame, log: pd.DataFrame, units: dict, dist: pd.DataFrame) -> pd.DataFrame:
    """Euro profit of each holding over the whole period: price change between
    rebalances (value before a rebalance minus value after the previous one, plus
    today's value minus the last rebalance) and the distributions it paid."""
    log = log.assign(date=pd.to_datetime(log["date"])).sort_values("date")
    dist = dist.assign(date=pd.to_datetime(dist["date"]))
    end = px.index[-1]
    names = pd.read_csv(S.PROJECT_DIR / "dashboard" / "names.csv").set_index("ticker")["name"].to_dict()
    rows = []
    for tk, h in S.HOLDINGS.items():
        price, prev = 0.0, None
        for r in log[log["ticker"] == tk].itertuples():
            if prev is not None:
                price += r.value_before_eur - prev
            prev = r.value_after_eur
        fx = px.loc[end, "USDEUR"] if h.ccy == "USD" else 1.0
        price += units[tk] * px.loc[end, tk] * fx - (prev or 0.0)
        d = dist[dist["ticker"] == tk]
        income = sum(r.amount * (px["USDEUR"].asof(r.date) if r.currency == "USD" else 1.0) for r in d.itertuples())
        rows.append({"ticker": tk, "name": names.get(tk, tk), "category": h.category,
                     "price_eur": round(price, 2), "distributions_eur": round(income, 2),
                     "total_eur": round(price + income, 2)})
    return pd.DataFrame(rows).sort_values("total_eur", ascending=False)


def yearly_returns(values: dict[str, pd.Series]) -> pd.DataFrame:
    """Calendar-year return of each option, in %. The first year starts on day one."""
    df = pd.DataFrame(values)
    ends = df.groupby(df.index.year).last()
    start = df.iloc[[0]].set_axis([ends.index[0] - 1])
    return (pd.concat([start, ends]).pct_change() * 100).dropna().round(2)


def main() -> None:
    px = gmo.load_prices()
    divs = gmo.load_distributions()
    days = px.index
    usd_eur = T.usd_in_eur_series()
    raw = pd.read_csv(S.PRICE_CACHE, parse_dates=["date"])
    wide = raw.pivot_table(index="date", columns="yahoo_ticker", values="close").sort_index().ffill()

    values: dict[str, pd.Series] = {}
    rows = []

    # ---- benchmarks (lump sum on day one, same trading days)
    def on_days(s: pd.Series) -> pd.Series:
        return s.reindex(s.index.union(days)).sort_index().ffill().loc[days]

    bench = {name: on_days(wide[sym]) for name, sym in S.INDEX_BENCHMARKS.items() if sym in wide}
    bond = next((b for b in S.BOND_BENCHMARK_CANDIDATES if b in wide), None)
    if bond:
        r = 0.6 * on_days(wide["IWDA.AS"]).pct_change() + 0.4 * on_days(wide[bond]).pct_change()
        bench[bv.SIXTY_FORTY] = (1 + r.fillna(0)).cumprod()
    cash_curve = bench.get("Cash (money market)")
    cash_cagr = None
    if cash_curve is not None:
        years = (days[-1] - days[0]).days / 365.25
        cash_cagr = (cash_curve.iloc[-1] / cash_curve.iloc[0]) ** (1 / years) - 1

    # ---- strategy variants
    for label, kw, desc, other in VARIANTS:
        if other is None:
            orders, dist, log, *_rest, value = gmo.simulate(px, divs, **kw)
            held = S.HOLDINGS
        else:
            orders, dist, log, *_rest, value = portfolios.simulate(*other, days, **kw)
            held = other[0]
        orders["order_date"] = pd.to_datetime(orders["order_date"])
        sc = (T.scenario(orders, dist, usd_eur, wide) if other is None
              else portfolios.scenario(*other, orders, dist, usd_eur, wide))
        sells = orders[(orders["action"] == "S") & orders["ticker"].isin(held)]
        values[label] = value
        if label.startswith("Model"):
            pnl_by_holding(px, log, _rest[0], dist).to_csv(S.CSV_DIR / "pnl_by_holding.csv", index=False)
        rows.append({
            "name": label, "kind": "strategy" if other is None else "variant", "description": desc,
            "value_now_eur": sc["summary"]["value_now_eur"],
            "rebalances": int(sells["order_date"].nunique()),
            "tax_paid_eur": sc["summary"]["tax_paid_through_last_year_eur"],
            "tax_all_years_eur": sc["summary"]["tax_all_years_eur"],
            "after_tax_if_sold_today_eur": sc["summary"]["after_tax_if_sold_today_eur"],
            **risk_stats(value, cash_cagr),
        })

    # ---- Browne's permanent portfolio: real yearly trades, taxed like the model
    orders, dist, log, *_rest, value = browne.simulate(days)
    orders["order_date"] = pd.to_datetime(orders["order_date"])
    sc = browne.scenario(orders, dist, usd_eur, wide)
    values[S.BROWNE_LABEL] = value
    rows.append({
        "name": S.BROWNE_LABEL, "kind": "benchmark",
        "description": "25% stocks / long bonds / cash / gold, reset each January",
        "value_now_eur": sc["summary"]["value_now_eur"],
        "rebalances": int(orders.loc[(orders["action"] == "S") & orders["ticker"].isin(S.BROWNE_HOLDINGS), "order_date"].nunique()),
        "tax_paid_eur": sc["summary"]["tax_paid_through_last_year_eur"],
        "tax_all_years_eur": sc["summary"]["tax_all_years_eur"],
        "after_tax_if_sold_today_eur": sc["summary"]["after_tax_if_sold_today_eur"],
        **risk_stats(value, cash_cagr),
    })

    for name, curve in bench.items():
        value = curve / curve.iloc[0] * S.INITIAL_DEPOSIT_EUR
        values[name] = value
        end = float(value.iloc[-1])
        rows.append({
            "name": name, "kind": "benchmark",
            "description": "bought once, accumulating fund" if name != bv.SIXTY_FORTY
            else "60% MSCI World / 40% EUR-hedged global bonds, kept at 60/40",
            "value_now_eur": round(end, 2), "rebalances": 0, "tax_paid_eur": 0.0,
            "tax_all_years_eur": 0.0,   # bought once: no tax until the final sale
            "after_tax_if_sold_today_eur": round(end - sale_tax_on_gain(end - S.INITIAL_DEPOSIT_EUR, days[-1].year), 2),
            **risk_stats(value, cash_cagr),
        })

    table = pd.DataFrame(rows)
    # tax of selling everything today, on top of what rebalancing already paid
    table["sale_tax_eur"] = table["value_now_eur"] - table["tax_all_years_eur"] - table["after_tax_if_sold_today_eur"]
    table["volatility_rank"] = table["volatility_pct"].rank().astype(int)          # 1 = calmest
    table["drawdown_rank"] = (-table["max_drawdown_pct"]).rank().astype(int)        # 1 = shallowest
    num = table.select_dtypes("number").columns
    table[num] = table[num].round(2)
    table.to_csv(S.CSV_DIR / "strategy_comparison.csv", index=False)

    # weekly drawdown paths for the chart
    dd = pd.DataFrame({k: v / v.cummax() - 1 for k, v in values.items()}) * 100
    dd.resample("W-FRI").last().round(2).to_csv(S.CSV_DIR / "drawdowns.csv", index_label="date")
    yearly_returns(values).to_csv(S.CSV_DIR / "yearly_returns.csv", index_label="year")

    # weekly cumulative return of the model and every benchmark, for the comparison chart
    rename = {MODEL_LABEL: bv.PORTFOLIO_LABEL, "Never rebalanced": bv.BUY_AND_HOLD}
    keep = [MODEL_LABEL, "Never rebalanced", S.BROWNE_LABEL, *bench]
    weekly = pd.DataFrame({rename.get(k, k): (values[k] / values[k].iloc[0] - 1) * 100 for k in keep if k in values})
    weekly = pd.concat([weekly.iloc[[0]], weekly.resample("W-FRI").last()])
    weekly = weekly[~weekly.index.duplicated()]
    weekly.round(3).to_csv(S.CSV_DIR / "benchmark_curves_weekly.csv", index_label="date")

    # facts the conclusions check the model against
    gold = (px["GOLD"] * px["USDEUR"]) if S.HOLDINGS["GOLD"].ccy == "USD" else px["GOLD"]
    infl = inflation_per_year()
    facts = {"gold_total_return_pct": round(float(gold.iloc[-1] / gold.iloc[0] - 1) * 100, 2),
             "inflation_per_year_pct": round(infl * 100, 2) if infl is not None else None,
             "start": days[0].date().isoformat(), "end": days[-1].date().isoformat()}
    (S.CSV_DIR / "conclusion_facts.json").write_text(json.dumps(facts, indent=2), encoding="utf-8")

    cols = ["name", "total_return_pct", "annual_return_pct", "volatility_pct", "max_drawdown_pct",
            "sharpe", "rebalances", "tax_all_years_eur", "after_tax_if_sold_today_eur"]
    print(table[cols].to_string(index=False))


if __name__ == "__main__":
    main()
