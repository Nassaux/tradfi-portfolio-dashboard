#!/usr/bin/env python3
"""Spanish income tax (IRPF) on the model portfolio, for a Spanish tax resident.

What is taxed
-------------
* Every rebalance that SELLS something is a taxable disposal: a capital gain or
  loss (ganancia / pérdida patrimonial) in the savings base (base del ahorro).
  ETFs cannot use the tax-free fund-switch regime (traspaso), so rebalancing
  ETFs is taxed like selling shares.
* Cost basis is FIFO per holding (art. 37.2 LIRPF), in euros: purchases are
  converted at the EUR/USD rate of the purchase date, sales at the rate of the
  sale date, so currency moves are part of the gain.
* Selling yen for euros is itself a disposal of a foreign currency, taxed on the
  difference between the euro value received and the euro cost of those yen.
* FXI dividends are investment income (rendimientos del capital mobiliario) in
  the same savings base. The US withholds 15% (treaty rate, W-8BEN on file);
  Spain gives a credit for it, capped at the Spanish tax on that income.

Yearly calculation (arts. 46, 49 and 66 LIRPF)
----------------------------------------------
1. Net the year's gains and losses.
2. A net loss offsets up to 25% of the year's dividends; the rest carries
   forward for four years.
3. Losses carried forward first reduce a later year's net gain, then up to 25%
   of that year's dividends.
4. The savings base is taxed at the savings scale of that year (below). The
   tax for year Y is paid with the return filed in spring of Y+1.

Simplifications (stated in the README): no other savings income, no fees, no
regional differences (the savings scale is the same in all of common-territory
Spain), and USD cash between a dividend and the next rebalance is not tracked
as a separate currency lot. The two-month rule on losses (art. 33.5.f) is
checked: it never applies here because rebalances are four months apart.

Outputs: csv/tax_realized_gains.csv, csv/tax_by_year.csv, csv/tax_summary.json
"""

from __future__ import annotations

import json
from collections import deque

import pandas as pd

import settings as S

# Savings scale (escala del ahorro, state + regional parts combined):
# list of (upper limit of band in EUR, rate). Last band has no limit.
SAVINGS_SCALE = {
    2020: [(6_000, .19), (50_000, .21), (None, .23)],
    2021: [(6_000, .19), (50_000, .21), (200_000, .23), (None, .26)],
    2022: [(6_000, .19), (50_000, .21), (200_000, .23), (None, .26)],
    2023: [(6_000, .19), (50_000, .21), (200_000, .23), (300_000, .27), (None, .28)],
    2024: [(6_000, .19), (50_000, .21), (200_000, .23), (300_000, .27), (None, .28)],
    2025: [(6_000, .19), (50_000, .21), (200_000, .23), (300_000, .27), (None, .30)],
}
US_WITHHOLDING = 0.15
OFFSET_CAP = 0.25          # share of the other component a net loss may offset
CARRY_YEARS = 4


def scale_for(year: int):
    return SAVINGS_SCALE[min(max(year, min(SAVINGS_SCALE)), max(SAVINGS_SCALE))]


def savings_tax(base: float, year: int) -> float:
    tax, lower = 0.0, 0.0
    for upper, rate in scale_for(year):
        if base <= lower:
            break
        top = base if upper is None else min(base, upper)
        tax += (top - lower) * rate
        lower = upper if upper is not None else lower
    return tax


def usd_in_eur_series() -> pd.Series:
    raw = pd.read_csv(S.PRICE_CACHE, parse_dates=["date"])
    eurusd = raw[raw["yahoo_ticker"] == "EURUSD=X"].set_index("date")["close"].sort_index()
    days = pd.date_range(eurusd.index.min(), eurusd.index.max(), freq="D")
    return (1.0 / eurusd).reindex(days).ffill()


# --------------------------------------------------------------------------- disposals
def realized_gains(orders: pd.DataFrame, usd_eur: pd.Series) -> pd.DataFrame:
    """FIFO gains in EUR for every sale of a holding."""
    lots: dict[str, deque] = {tk: deque() for tk in S.MODEL}
    buys_by_tk: dict[str, list] = {tk: [] for tk in S.MODEL}
    out = []
    trades = orders[orders["ticker"].isin(S.MODEL) & orders["action"].isin(["B", "S"])]
    for t in trades.sort_values("order_date", kind="stable").itertuples(index=False):
        fx = 1.0 if t.currency == "EUR" else float(usd_eur.asof(t.order_date))
        eur_amount = abs(t.order_cost) * fx
        if t.action == "B":
            lots[t.ticker].append([float(t.quantity), eur_amount / float(t.quantity), t.order_date])
            buys_by_tk[t.ticker].append(t.order_date)
            continue
        qty_left, cost = float(t.quantity), 0.0
        first_lot_date = None
        while qty_left > 1e-9 and lots[t.ticker]:
            lot = lots[t.ticker][0]
            take = min(qty_left, lot[0])
            cost += take * lot[1]
            first_lot_date = first_lot_date or lot[2]
            lot[0] -= take
            qty_left -= take
            if lot[0] <= 1e-9:
                lots[t.ticker].popleft()
        gain = eur_amount - cost
        # two-month rule: a loss is deferred if the same asset was bought within
        # two months before or after the sale (never happens with 4-month rebalances)
        near_buy = any(abs((b - t.order_date).days) <= 61 and b != t.order_date for b in buys_by_tk[t.ticker])
        out.append({
            "date": t.order_date.date(), "year": t.order_date.year, "ticker": t.ticker,
            "kind": "currency (JPY)" if t.ticker == "JPY" else ("gold" if t.ticker == "GOLD" else "ETF"),
            "quantity": t.quantity, "proceeds_eur": round(eur_amount, 2), "fifo_cost_eur": round(cost, 2),
            "gain_eur": round(gain, 2), "oldest_lot_bought": first_lot_date.date() if first_lot_date is not None else None,
            "two_month_rule_applies": bool(gain < 0 and near_buy),
        })
    return pd.DataFrame(out), lots


# --------------------------------------------------------------------------- yearly IRPF
def yearly_tax(gains: pd.DataFrame, dividends: pd.DataFrame, extra_gains: dict | None = None) -> pd.DataFrame:
    """Apply the savings-base offset rules year by year. `extra_gains` adds a
    {year: gain} amount (used for the 'sell everything today' scenario)."""
    years = sorted(set(gains["year"]) | set(dividends["year"]) | set((extra_gains or {}).keys()))
    carry: list[list] = []          # [year_created, remaining_loss]
    rows = []
    for y in years:
        g = gains[gains["year"] == y]
        gp = float(g["gain_eur"].sum()) + (extra_gains or {}).get(y, 0.0)
        d = dividends[dividends["year"] == y]
        rcm = float(d["gross_eur"].sum())
        us_wht = float(d["us_withholding_eur"].sum())
        carry = [c for c in carry if y - c[0] <= CARRY_YEARS and c[1] > 1e-9]

        used_vs_rcm = 0.0
        cap = OFFSET_CAP * rcm
        if gp < 0:
            use = min(-gp, cap)
            used_vs_rcm += use
            rcm_after = rcm - use
            new_carry = -gp - use
            gp_after = 0.0
        else:
            new_carry = 0.0
            gp_after, rcm_after = gp, rcm
        carried_used = 0.0
        for c in carry:                    # oldest first
            if gp_after > 0:
                take = min(c[1], gp_after)
                c[1] -= take; gp_after -= take; carried_used += take
            room = cap - used_vs_rcm
            if c[1] > 0 and room > 0 and rcm_after > 0:
                take = min(c[1], room, rcm_after)
                c[1] -= take; rcm_after -= take; used_vs_rcm += take; carried_used += take
        if new_carry > 0:
            carry.append([y, new_carry])

        base = gp_after + rcm_after
        cuota = savings_tax(base, y)
        avg_rate = cuota / base if base > 0 else 0.0
        # credit for US tax, capped at the Spanish tax on that income (after offsets)
        ddi = min(us_wht, avg_rate * rcm_after)
        due = cuota - ddi
        rows.append({
            "year": y,
            "gains_eur": round(float(g.loc[g["gain_eur"] > 0, "gain_eur"].sum()), 2),
            "losses_eur": round(float(g.loc[g["gain_eur"] < 0, "gain_eur"].sum()), 2),
            "net_capital_gain_eur": round(gp, 2),
            "dividends_gross_eur": round(rcm, 2),
            "losses_used_from_prior_years_eur": round(carried_used, 2),
            "loss_carried_forward_eur": round(sum(c[1] for c in carry), 2),
            "savings_base_eur": round(base, 2),
            "spanish_tax_before_credit_eur": round(cuota, 2),
            "us_withholding_eur": round(us_wht, 2),
            "double_tax_credit_eur": round(ddi, 2),
            "spanish_tax_due_eur": round(due, 2),
            "total_tax_eur": round(due + us_wht, 2),
            "paid_in": f"spring {y + 1}",
        })
    return pd.DataFrame(rows)


def dividend_table(divs: pd.DataFrame, usd_eur: pd.Series) -> pd.DataFrame:
    d = divs.copy()
    d["date"] = pd.to_datetime(d["date"])
    fx = d.apply(lambda r: 1.0 if r["currency"] == "EUR" else float(usd_eur.asof(r["date"])), axis=1)
    d["gross_eur"] = d["amount"] * fx
    d["us_withholding_eur"] = d["gross_eur"] * US_WITHHOLDING * (d["currency"] == "USD")
    d["year"] = d["date"].dt.year
    return d


def buy_and_hold(usd_eur: pd.Series, raw_divs: pd.DataFrame):
    """Same four holdings bought on day one with the same €100k, never sold."""
    raw = pd.read_csv(S.PRICE_CACHE, parse_dates=["date"])
    wide = raw.pivot_table(index="date", columns="yahoo_ticker", values="close").sort_index().ffill()
    start = pd.Timestamp(S.START_DATE)
    d0, d1 = wide.index[wide.index >= start][0], wide.index[-1]
    pos, cost = {}, {}
    value_end = 0.0
    for tk, m in S.MODEL.items():
        w, sym, quote = m[0], m[1], m[2]
        fx0 = 1.0 / wide.loc[d0, "EURUSD=X"] if quote == "USD" else 1.0
        fx1 = 1.0 / wide.loc[d1, "EURUSD=X"] if quote == "USD" else 1.0
        units = w * S.INITIAL_DEPOSIT_EUR / (wide.loc[d0, sym] * fx0)
        pos[tk] = units
        cost[tk] = w * S.INITIAL_DEPOSIT_EUR
        value_end += units * wide.loc[d1, sym] * fx1
    sym_to_tk = {m[1]: tk for tk, m in S.MODEL.items()}
    dv = raw_divs[raw_divs["yahoo_ticker"].isin(sym_to_tk) & (raw_divs["date"] >= start)].copy()
    dv["ticker"] = dv["yahoo_ticker"].map(sym_to_tk)
    dv["amount"] = dv.apply(lambda r: r["amount_per_share"] * pos[r["ticker"]], axis=1)
    divs = dividend_table(dv[["date", "ticker", "amount", "currency"]], usd_eur)
    return value_end, sum(cost.values()), divs, d1


def main() -> None:
    orders = pd.read_csv(S.CSV_DIR / "orders_clean_adjusted_with_div.csv", parse_dates=["order_date"])
    usd_eur = usd_in_eur_series()

    gains, open_lots = realized_gains(orders, usd_eur)
    divs = dividend_table(pd.read_csv(S.CSV_DIR / "dividends_by_ticker.csv"), usd_eur)
    by_year = yearly_tax(gains, divs)

    # ---- scenario: sell everything on the last price date
    raw = pd.read_csv(S.PRICE_CACHE, parse_dates=["date"])
    wide = raw.pivot_table(index="date", columns="yahoo_ticker", values="close").sort_index().ffill()
    last = wide.index[-1]
    unreal = 0.0
    value_now = 0.0
    for tk, m in S.MODEL.items():
        px = wide.loc[last, m[1]] / (wide.loc[last, "EURUSD=X"] if m[2] == "USD" else 1.0)
        qty = sum(l[0] for l in open_lots[tk])
        cst = sum(l[0] * l[1] for l in open_lots[tk])
        value_now += qty * px
        unreal += qty * px - cst
    with_sale = yearly_tax(gains, divs, {last.year: unreal})
    liquidation_tax = float(with_sale["total_tax_eur"].sum() - by_year["total_tax_eur"].sum())

    raw_divs = pd.read_csv(S.DIVIDEND_CACHE, parse_dates=["date"])
    bh_value, bh_cost, bh_divs, _ = buy_and_hold(usd_eur, raw_divs)
    bh_gain = bh_value - bh_cost
    empty = pd.DataFrame(columns=["year", "gain_eur"])
    bh_years = yearly_tax(empty, bh_divs)
    bh_with_sale = yearly_tax(empty, bh_divs, {last.year: bh_gain})
    bh_div_cash = float(bh_divs["gross_eur"].sum())

    paid_so_far = float(by_year.loc[by_year["year"] < last.year, "total_tax_eur"].sum())
    summary = {
        "as_of": last.strftime("%Y-%m-%d"),
        "assumptions": [
            "Spanish tax resident, no other savings income",
            "FIFO cost basis in EUR; EUR/USD at each trade date",
            "US dividend withholding 15% (W-8BEN), credited against Spanish tax",
            "No fees; savings scale of each year (2026 uses the 2025 scale)",
        ],
        "rebalanced": {
            "tax_paid_through_last_year_eur": round(paid_so_far, 2),
            "tax_all_years_eur": round(float(by_year["total_tax_eur"].sum()), 2),
            "realized_gains_eur": round(float(gains["gain_eur"].sum()), 2),
            "value_now_eur": round(value_now, 2),
            "unrealized_gain_eur": round(unreal, 2),
            "liquidation_tax_eur": round(liquidation_tax, 2),
            "after_tax_if_sold_today_eur": round(value_now - float(with_sale["total_tax_eur"].sum()), 2),
        },
        "never_rebalanced": {
            "value_now_eur": round(bh_value + bh_div_cash, 2),
            "unrealized_gain_eur": round(bh_gain, 2),
            "dividend_tax_all_years_eur": round(float(bh_years["total_tax_eur"].sum()), 2),
            "liquidation_tax_eur": round(float(bh_with_sale["total_tax_eur"].sum() - bh_years["total_tax_eur"].sum()), 2),
            "after_tax_if_sold_today_eur": round(bh_value + bh_div_cash - float(bh_with_sale["total_tax_eur"].sum()), 2),
        },
        "two_month_rule_hits": int(gains["two_month_rule_applies"].sum()),
    }

    gains.to_csv(S.CSV_DIR / "tax_realized_gains.csv", index=False)
    by_year.to_csv(S.CSV_DIR / "tax_by_year.csv", index=False)
    (S.CSV_DIR / "tax_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(by_year[["year", "net_capital_gain_eur", "dividends_gross_eur", "savings_base_eur",
                   "spanish_tax_due_eur", "us_withholding_eur", "total_tax_eur", "loss_carried_forward_eur"]].to_string(index=False))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
