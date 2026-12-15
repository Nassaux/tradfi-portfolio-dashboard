#!/usr/bin/env python3
"""Generate the order history of the model portfolio.

Strategy (see settings.HOLDINGS and settings.TARGETS):
  * Deposit EUR 100,000 on the first trading day of 2020.
  * Buy 1/3 gold, 1/3 cash (a euro money-market fund) and 1/3 world stocks
    (MSCI World): Browne's permanent portfolio without the bonds.
  * Every 4 months (first trading day of January, May and September) sell what
    is above target and buy what is below, back to the target weights.
  * Distributions, if a holding pays any, are booked as cash on the ex-date and
    reinvested at the next rebalance. No fees or taxes are modelled here.
  * A target schedule with several dates is supported (holdings leaving the mix
    are swapped into the ones joining it on the change date).

The same engine also simulates the "never rebalanced" version (rebalance=False),
Browne's portfolio (scripts/portfolios.py, scripts/browne.py).

Output, in the same format as a hand-kept ledger:
  csv/orders_clean_adjusted_with_div.csv
  csv/dividends_by_ticker.csv
  csv/rebalance_log.csv  (one row per holding per rebalance, for the README/tests)
"""

from __future__ import annotations

import argparse

import pandas as pd

import settings as S

COLUMNS = ["category", "platform", "order_date", "country", "sector", "asset_type",
           "ticker", "action", "quantity", "currency", "share_price", "order_cost", "entry_id"]
PLATFORM = "Broker"


def load_prices(path=S.PRICE_CACHE) -> pd.DataFrame:
    """Daily close of every holding in its holding currency, plus USD->EUR."""
    raw = pd.read_csv(path, parse_dates=["date"])
    wide = raw.pivot_table(index="date", columns="yahoo_ticker", values="close").sort_index()
    wide = wide[wide.index >= pd.Timestamp(S.START_DATE) - pd.Timedelta(days=10)].ffill()

    eurusd = wide["EURUSD=X"]
    px = pd.DataFrame(index=wide.index)
    for tk, h in S.HOLDINGS.items():
        s = wide[h.yahoo]
        if h.quote == "USD" and h.ccy == "EUR":
            s = s / eurusd
        px[tk] = s
    px["USDEUR"] = 1.0 / eurusd
    # Trade only on days both stock exchanges are open (rules out holidays like 1 January).
    have = raw.pivot_table(index="date", columns="yahoo_ticker", values="close")
    stocks = [h.yahoo for h in S.HOLDINGS.values() if h.asset_type == "Stock"]
    trade_days = have.index[have[stocks].notna().all(axis=1)]
    return px.loc[px.index.isin(trade_days) & (px.index >= pd.Timestamp(S.START_DATE))].dropna()


def load_distributions(path=S.DIVIDEND_CACHE) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["date", "ticker", "amount_per_share", "currency"])
    d = pd.read_csv(path, parse_dates=["date"])
    sym_to_tk = {h.yahoo: tk for tk, h in S.HOLDINGS.items()}
    d["ticker"] = d["yahoo_ticker"].map(sym_to_tk)
    d = d.dropna(subset=["ticker"])
    return d[d["date"] >= pd.Timestamp(S.START_DATE)].sort_values("date")


def first_day_on_or_after(days: pd.DatetimeIndex, date) -> pd.Timestamp | None:
    later = days[days >= pd.Timestamp(date)]
    return later[0] if len(later) else None


def rebalance_dates(days: pd.DatetimeIndex, months=None) -> list[pd.Timestamp]:
    months = months or S.REBALANCE_MONTHS
    out = []
    for year in sorted(set(days.year)):
        for month in months:
            d = first_day_on_or_after(days, pd.Timestamp(year=year, month=month, day=1))
            if d is not None and d.month == month:
                out.append(d)
    first = days[0]
    return [first] + [d for d in out if d > first]


def switch_dates(days: pd.DatetimeIndex, targets=None) -> list[pd.Timestamp]:
    """Trading days on which the target mix changes (after the start)."""
    out = []
    for start, _ in (targets or S.TARGETS)[1:]:
        d = first_day_on_or_after(days, start)
        if d is not None:
            out.append(d)
    return out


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
    h = S.HOLDINGS[tk]
    cost = qty * price
    sign = 1.0 if action == "B" else -1.0
    asset = row(category=h.category, platform=PLATFORM, order_date=date, country=h.country,
                sector=h.sector, asset_type=h.asset_type, ticker=tk, action=action, quantity=qty,
                currency=h.ccy, share_price=round(price, 6), order_cost=round(sign * cost, 2))
    # Buying spends cash (cash S); selling brings cash in (cash B).
    return [asset, cash_leg(date, h.ccy, "S" if action == "B" else "B", cost)]


def fx(date, sell_ccy, sell_amt, buy_ccy, buy_amt) -> list[dict]:
    return [cash_leg(date, sell_ccy, "S", sell_amt), cash_leg(date, buy_ccy, "B", buy_amt)]


def simulate(px: pd.DataFrame, divs: pd.DataFrame, rebalance: bool = True,
             months=None, band: float | None = None, targets=None):
    """Run the strategy day by day. Returns (orders, distributions, rebalance log,
    final units, final cash, daily EUR value series).

    rebalance=False   buy once, only execute target-schedule changes (buy-and-hold)
    months            calendar months whose first trading day is a rebalance date
    band              instead of a calendar: check on the first trading day of every
                      month and rebalance only if a holding is more than `band`
                      (e.g. 0.05 = 5 points) away from its target weight
    targets           target schedule to use (default settings.TARGETS)"""
    days = px.index
    targets_sched = targets or S.TARGETS
    forced = set([days[0]] + switch_dates(days, targets_sched))
    if not rebalance:
        regular = set()
    elif band is not None:
        regular = set(rebalance_dates(days, tuple(range(1, 13))))
    else:
        regular = set(rebalance_dates(days, months))
    trade_set = regular | forced
    units = dict.fromkeys(S.HOLDINGS, 0.0)
    cash = {"EUR": 0.0, "USD": 0.0}
    rows, div_rows, log, daily = [], [], [], []

    day0 = days[0].strftime("%Y-%m-%d")
    rows.append(row(category="cash deposit", platform="cash deposit", order_date=day0,
                    country="cash deposit", sector="cash deposit", asset_type="cash deposit",
                    ticker="EUR", action="DEP", quantity=S.INITIAL_DEPOSIT_EUR, currency="EUR",
                    share_price=1.0, order_cost=-S.INITIAL_DEPOSIT_EUR))
    cash["EUR"] = S.INITIAL_DEPOSIT_EUR
    pending = list(divs.itertuples(index=False)) if len(divs) else []

    for day in days:
        p = px.loc[day]
        d = day.strftime("%Y-%m-%d")
        usd_eur = p["USDEUR"]

        def eur_value(tk):
            return units[tk] * p[tk] * (usd_eur if S.HOLDINGS[tk].ccy == "USD" else 1.0)

        # Distributions paid on (or before) this trading day.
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

        if day in trade_set and band is not None and day not in forced:
            tot = sum(eur_value(tk) for tk in S.HOLDINGS) + cash["EUR"] + cash["USD"] * usd_eur
            tw = S.target_weights(day, targets_sched)
            if max(abs(eur_value(tk) / tot - tw[tk]) for tk in S.HOLDINGS) <= band:
                daily.append((day, tot))
                continue

        if day in trade_set:
            targets = S.target_weights(day, targets_sched)
            total = sum(eur_value(tk) for tk in S.HOLDINGS) + cash["EUR"] + cash["USD"] * usd_eur
            before = {tk: eur_value(tk) for tk in S.HOLDINGS}
            # Full rebalance on the first day and on regular rebalance days; on a
            # target-change day outside the calendar, only swap what leaves the mix
            # into what joins it (as the switch was actually done).
            full = day == days[0] or day in regular
            if full:
                delta_eur = {tk: total * targets[tk] - before[tk] for tk in S.HOLDINGS}
            else:
                # swap holdings leaving the mix into the ones joining it
                leaving = [tk for tk in S.HOLDINGS if targets[tk] == 0 and units[tk] > 0]
                joining = [tk for tk in S.HOLDINGS if targets[tk] > 0 and units[tk] == 0]
                proceeds = sum(before[tk] for tk in leaving)
                w_join = sum(targets[tk] for tk in joining) or 1.0
                delta_eur = dict.fromkeys(S.HOLDINGS, 0.0)
                for tk in leaving:
                    delta_eur[tk] = -before[tk]
                for tk in joining:
                    delta_eur[tk] = proceeds * targets[tk] / w_join

            # 1) Sells first, to raise cash (a holding leaving the mix is sold in full).
            for tk, dlt in delta_eur.items():
                if dlt < -1.0:
                    h = S.HOLDINGS[tk]
                    price = p[tk]
                    qty = units[tk] if targets[tk] == 0 else min(
                        units[tk], -dlt / (usd_eur if h.ccy == "USD" else 1.0) / price)
                    qty = round(qty, 6)
                    units[tk] -= qty
                    cash[h.ccy] += qty * price
                    rows += trade(d, tk, "S", qty, price)

            # 2) Convert EUR <-> USD so USD cash matches what the USD buys need.
            usd_needed = sum(dlt / usd_eur for tk, dlt in delta_eur.items()
                             if dlt > 1.0 and S.HOLDINGS[tk].ccy == "USD")
            if full:
                gap_usd = usd_needed - cash["USD"]
            else:
                # swap: convert only the sale proceeds, keep dividend cash as is
                sold_usd = sum(before[tk] / usd_eur for tk, dlt in delta_eur.items()
                               if dlt < -1.0 and S.HOLDINGS[tk].ccy == "USD")
                gap_usd = usd_needed - sold_usd
            if gap_usd > 0.01:
                cash["EUR"] -= gap_usd * usd_eur
                cash["USD"] += gap_usd
                rows += fx(d, "EUR", gap_usd * usd_eur, "USD", gap_usd)
            elif gap_usd < -0.01:
                cash["USD"] += gap_usd
                cash["EUR"] += -gap_usd * usd_eur
                rows += fx(d, "USD", -gap_usd, "EUR", -gap_usd * usd_eur)

            # 3) Buys.
            for tk, dlt in delta_eur.items():
                if dlt <= 1.0:
                    continue
                h = S.HOLDINGS[tk]
                price = p[tk]
                budget = min(dlt / (usd_eur if h.ccy == "USD" else 1.0), cash[h.ccy])
                qty = round(budget / price, 6)
                if qty <= 0:
                    continue
                units[tk] += qty
                cash[h.ccy] -= qty * price
                rows += trade(d, tk, "B", qty, price)

            after_total = sum(eur_value(tk) for tk in S.HOLDINGS) + cash["EUR"] + cash["USD"] * usd_eur
            for tk in S.HOLDINGS:
                if before[tk] == 0 and targets[tk] == 0 and units[tk] == 0:
                    continue
                log.append({"date": d, "ticker": tk, "value_before_eur": round(before[tk], 2),
                            "weight_before": before[tk] / total, "value_after_eur": round(eur_value(tk), 2),
                            "weight_after": eur_value(tk) / after_total, "target": targets[tk],
                            "portfolio_eur": round(total, 2)})

        daily.append((day, sum(eur_value(tk) for tk in S.HOLDINGS) + cash["EUR"] + cash["USD"] * usd_eur))

    orders = pd.DataFrame(rows, columns=COLUMNS)
    value = pd.Series(dict(daily), name="value_eur")
    dist = pd.DataFrame(div_rows, columns=["date", "ticker", "amount", "currency", "entry_id"])
    return orders, dist, pd.DataFrame(log), units, cash, value


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prices", default=str(S.PRICE_CACHE))
    args = ap.parse_args()

    px = load_prices(args.prices)
    divs = load_distributions()
    orders, div_out, log, units, cash, _ = simulate(px, divs)
    S.CSV_DIR.mkdir(exist_ok=True)
    orders.to_csv(S.CSV_DIR / "orders_clean_adjusted_with_div.csv", index=False)
    div_out.reindex(columns=["date", "ticker", "amount", "currency", "entry_id"]).to_csv(
        S.CSV_DIR / "dividends_by_ticker.csv", index=False)
    log.to_csv(S.CSV_DIR / "rebalance_log.csv", index=False)

    n_reb = log["date"].nunique() if len(log) else 0
    print(f"{len(orders)} ledger rows, {n_reb} rebalances (incl. initial buy), "
          f"{len(div_out)} distributions")
    print("Final units:", {k: round(float(v), 4) for k, v in units.items()},
          "cash:", {k: round(float(v), 2) for k, v in cash.items()})


if __name__ == "__main__":
    main()
