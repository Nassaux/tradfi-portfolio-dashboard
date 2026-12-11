#!/usr/bin/env python3
"""Generate the order history of the model portfolio.

Strategy (see settings.MODEL):
  * Deposit EUR 100,000 on the first trading day of 2020.
  * Buy 1/3 Japanese yen, 1/3 gold, 1/6 FXI (China large caps), 1/6 QDVF
    (US energy) on that day.
  * Every 4 months (first trading day of January, May and September) sell what
    is above target and buy what is below, back to the target weights.
  * FXI pays dividends in USD (QDVF accumulates them inside the fund). Dividends
    are booked as USD cash on the payment date and reinvested at the next
    rebalance. No fees or taxes are modelled.

Output, in the same format as a hand-kept ledger:
  csv/orders_clean_adjusted_with_div.csv
  csv/dividends_by_ticker.csv
  csv/rebalance_log.csv  (one row per holding per rebalance, for the README/tests)
"""

from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import settings as S

COLUMNS = ["category", "platform", "order_date", "country", "sector", "asset_type",
           "ticker", "action", "quantity", "currency", "share_price", "order_cost", "entry_id"]
PLATFORM = "Broker"


def load_prices(path) -> pd.DataFrame:
    """Daily close of every holding in its order currency, plus USD->EUR."""
    raw = pd.read_csv(path, parse_dates=["date"])
    wide = raw.pivot_table(index="date", columns="yahoo_ticker", values="close").sort_index()
    wide = wide[wide.index >= pd.Timestamp(S.START_DATE) - pd.Timedelta(days=10)].ffill()

    eurusd = wide["EURUSD=X"]
    px = pd.DataFrame(index=wide.index)
    for tk, (_, ysym, quote, order_ccy, *_rest) in S.MODEL.items():
        s = wide[ysym]
        if quote == "USD" and order_ccy == "EUR":
            s = s / eurusd
        px[tk] = s
    px["USDEUR"] = 1.0 / eurusd
    # Trade only on days every holding has a real quote (weekdays with data).
    have_all = raw.pivot_table(index="date", columns="yahoo_ticker", values="close")
    # Both stock exchanges must be open (rules out holidays like 1 January).
    stocks = [m[1] for m in S.MODEL.values() if m[5] == "Stock"]
    trade_days = have_all.index[have_all[stocks].notna().all(axis=1)]
    return px.loc[px.index.isin(trade_days) & (px.index >= pd.Timestamp(S.START_DATE))].dropna()


def rebalance_dates(days: pd.DatetimeIndex) -> list[pd.Timestamp]:
    out = []
    for year in sorted(set(days.year)):
        for month in S.REBALANCE_MONTHS:
            later = days[days >= pd.Timestamp(year=year, month=month, day=1)]
            if len(later) and later[0].month == month:
                out.append(later[0])
    first = days[0]
    return [first] + [d for d in out if d > first]


def row(**kw) -> dict:
    base = dict.fromkeys(COLUMNS, "")
    base.update(kw)
    return base


def cash_leg(date, ccy, action, amount) -> dict:
    sign = 1.0 if action == "B" else -1.0
    return row(category="cash movement", platform="cash movement", order_date=date,
               country="cash movement", sector="cash movement", asset_type="cash movement",
               ticker=ccy, action=action, quantity=round(amount, 2), currency=ccy,
               share_price=1.0, order_cost=round(sign * amount, 2))


def trade(date, tk, action, qty, price) -> list[dict]:
    _, _, _, ccy, cat, atype, country, sector = S.MODEL[tk]
    cost = qty * price
    sign = 1.0 if action == "B" else -1.0
    asset = row(category=cat, platform=PLATFORM, order_date=date, country=country, sector=sector,
                asset_type=atype, ticker=tk, action=action, quantity=qty, currency=ccy,
                share_price=round(price, 6), order_cost=round(sign * cost, 2))
    # Buying spends cash (cash S); selling brings cash in (cash B).
    return [asset, cash_leg(date, ccy, "S" if action == "B" else "B", cost)]


def fx(date, sell_ccy, sell_amt, buy_ccy, buy_amt) -> list[dict]:
    return [cash_leg(date, sell_ccy, "S", sell_amt), cash_leg(date, buy_ccy, "B", buy_amt)]


def simulate(px: pd.DataFrame, divs: pd.DataFrame):
    dates = rebalance_dates(px.index)
    units = dict.fromkeys(S.MODEL, 0.0)
    cash = {"EUR": 0.0, "USD": 0.0}
    rows, div_rows, log = [], [], []

    day0 = dates[0].strftime("%Y-%m-%d")
    rows.append(row(category="cash deposit", platform="cash deposit", order_date=day0,
                    country="cash deposit", sector="cash deposit", asset_type="cash deposit",
                    ticker="EUR", action="DEP", quantity=S.INITIAL_DEPOSIT_EUR, currency="EUR",
                    share_price=1.0, order_cost=-S.INITIAL_DEPOSIT_EUR))
    cash["EUR"] = S.INITIAL_DEPOSIT_EUR

    div_iter = divs.sort_values("date").itertuples(index=False) if len(divs) else iter(())
    pending = list(div_iter)
    rebal_set = set(dates)

    for day in px.index:
        p = px.loc[day]
        d = day.strftime("%Y-%m-%d")

        # Dividends paid on (or before) this trading day.
        while pending and pending[0].date <= day:
            dv = pending.pop(0)
            if units[dv.ticker] > 0:
                amount = round(units[dv.ticker] * dv.amount_per_share, 2)
                cash[dv.currency] += amount
                rows.append(row(category="cash movement", platform="dividend", order_date=d,
                                country="cash movement", sector="cash movement",
                                asset_type="cash movement", ticker=dv.currency, action="DIV",
                                quantity=amount, currency=dv.currency, share_price=1.0,
                                order_cost=amount))
                div_rows.append({"date": d, "ticker": dv.ticker, "amount": amount,
                                 "currency": dv.currency, "entry_id": ""})

        if day not in rebal_set:
            continue

        usd_eur = p["USDEUR"]

        def eur_value(tk):
            ccy = S.MODEL[tk][3]
            return units[tk] * p[tk] * (usd_eur if ccy == "USD" else 1.0)

        total = sum(eur_value(tk) for tk in S.MODEL) + cash["EUR"] + cash["USD"] * usd_eur
        before = {tk: eur_value(tk) for tk in S.MODEL}
        delta_eur = {tk: total * S.MODEL[tk][0] - before[tk] for tk in S.MODEL}

        # 1) Sells first, to raise cash.
        for tk, dlt in delta_eur.items():
            if dlt < -1.0:
                ccy = S.MODEL[tk][3]
                price_ccy = p[tk]
                qty = min(units[tk], -dlt / (usd_eur if ccy == "USD" else 1.0) / price_ccy)
                qty = round(qty, 6)
                units[tk] -= qty
                cash[ccy] += qty * price_ccy
                rows += trade(d, tk, "S", qty, price_ccy)

        # 2) USD needed for FXI-type buys; convert EUR <-> USD so USD cash matches.
        usd_needed = sum(dlt / usd_eur for tk, dlt in delta_eur.items()
                         if dlt > 1.0 and S.MODEL[tk][3] == "USD")
        gap_usd = usd_needed - cash["USD"]
        if gap_usd > 0.01:
            eur_amt = gap_usd * usd_eur
            cash["EUR"] -= eur_amt
            cash["USD"] += gap_usd
            rows += fx(d, "EUR", eur_amt, "USD", gap_usd)
        elif gap_usd < -0.01:
            usd_amt = -gap_usd
            cash["USD"] -= usd_amt
            cash["EUR"] += usd_amt * usd_eur
            rows += fx(d, "USD", usd_amt, "EUR", usd_amt * usd_eur)

        # 3) Buys, spending the remaining cash pro rata so nothing is left idle.
        buys = {tk: dlt for tk, dlt in delta_eur.items() if dlt > 1.0}
        for tk, dlt in buys.items():
            ccy = S.MODEL[tk][3]
            price_ccy = p[tk]
            budget_ccy = dlt / (usd_eur if ccy == "USD" else 1.0)
            budget_ccy = min(budget_ccy, cash[ccy])
            qty = round(budget_ccy / price_ccy, 6)
            if qty <= 0:
                continue
            units[tk] += qty
            cash[ccy] -= qty * price_ccy
            rows += trade(d, tk, "B", qty, price_ccy)

        after_total = sum(eur_value(tk) for tk in S.MODEL) + cash["EUR"] + cash["USD"] * usd_eur
        for tk in S.MODEL:
            log.append({"date": d, "ticker": tk, "value_before_eur": round(before[tk], 2),
                        "weight_before": before[tk] / total, "value_after_eur": round(eur_value(tk), 2),
                        "weight_after": eur_value(tk) / after_total, "target": S.MODEL[tk][0],
                        "portfolio_eur": round(total, 2)})

    orders = pd.DataFrame(rows, columns=COLUMNS)
    return orders, pd.DataFrame(div_rows), pd.DataFrame(log), units, cash


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prices", default=str(S.PRICE_CACHE))
    ap.add_argument("--dividends", default=str(S.DIVIDEND_CACHE))
    args = ap.parse_args()

    px = load_prices(args.prices)
    divs = pd.read_csv(args.dividends, parse_dates=["date"]) if S.DIVIDEND_CACHE.exists() else pd.DataFrame()
    if len(divs):
        ysym_to_tk = {m[1]: tk for tk, m in S.MODEL.items()}
        divs["ticker"] = divs["yahoo_ticker"].map(ysym_to_tk)
        divs = divs.dropna(subset=["ticker"])
        divs = divs[divs["date"] >= pd.Timestamp(S.START_DATE)]

    orders, div_out, log, units, cash = simulate(px, divs)
    S.CSV_DIR.mkdir(exist_ok=True)
    orders.to_csv(S.CSV_DIR / "orders_clean_adjusted_with_div.csv", index=False)
    div_out.reindex(columns=["date", "ticker", "amount", "currency", "entry_id"]).to_csv(
        S.CSV_DIR / "dividends_by_ticker.csv", index=False)
    log.to_csv(S.CSV_DIR / "rebalance_log.csv", index=False)

    n_reb = log["date"].nunique() if len(log) else 0
    print(f"{len(orders)} ledger rows, {n_reb} rebalances (incl. initial buy), "
          f"{len(div_out)} dividend payments")
    print("Final units:", {k: round(v, 4) for k, v in units.items()},
          "cash:", {k: round(v, 2) for k, v in cash.items()})


if __name__ == "__main__":
    main()
