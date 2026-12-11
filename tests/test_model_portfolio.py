"""Checks on the generated model-portfolio ledger (run: python -m pytest -q)."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import settings as S  # noqa: E402

CSV = ROOT / "csv"


@pytest.fixture(scope="module")
def orders():
    return pd.read_csv(CSV / "orders_clean_adjusted_with_div.csv", parse_dates=["order_date"])


@pytest.fixture(scope="module")
def log():
    return pd.read_csv(CSV / "rebalance_log.csv", parse_dates=["date"])


def test_single_deposit_of_100k(orders):
    dep = orders[orders["action"] == "DEP"]
    assert len(dep) == 1
    assert dep["quantity"].iloc[0] == S.INITIAL_DEPOSIT_EUR
    assert dep["order_date"].iloc[0] == pd.Timestamp(S.START_DATE)


def test_rebalances_every_four_months(log):
    dates = sorted(log["date"].unique())
    assert dates[0] == pd.Timestamp(S.START_DATE)
    assert all(pd.Timestamp(d).month in S.REBALANCE_MONTHS for d in dates[1:])
    gaps = pd.Series(dates).diff().dropna().dt.days
    assert gaps.between(110, 135).all()  # ~4 months apart, give or take weekends/holidays


def test_weights_back_on_target_after_each_rebalance(log):
    off = (log["weight_after"] - log["target"]).abs()
    assert off.max() < 0.002


def test_cash_legs_balance(orders):
    """Every asset trade has an equal and opposite cash movement in its currency."""
    trades = orders[~orders["category"].isin(["cash movement", "cash deposit"])]
    for _, t in trades.iterrows():
        same_day = orders[(orders["order_date"] == t["order_date"]) & (orders["ticker"] == t["currency"])
                          & (orders["category"] == "cash movement")]
        assert (same_day["quantity"] - abs(t["order_cost"])).abs().min() < 0.02


def test_no_cash_left_idle_after_rebalance(orders):
    signed = orders.assign(q=orders.apply(
        lambda r: r["quantity"] if r["action"] in ("B", "DEP", "DIV") else -r["quantity"], axis=1))
    cash = signed[signed["ticker"].isin(["EUR", "USD"])]
    last_rebal = pd.read_csv(CSV / "rebalance_log.csv", parse_dates=["date"])["date"].max()
    bal = cash[cash["order_date"] <= last_rebal].groupby("ticker")["q"].sum()
    assert (bal.abs() < 1.0).all()


def test_cash_sleeve_switches_from_chinese_bonds_to_yen(orders):
    switch = pd.Timestamp("2024-01-02")   # first trading day of 2024
    cnyb = orders[orders["ticker"] == "CNYB"]
    jpy = orders[orders["ticker"] == "JPY"]
    assert cnyb["order_date"].max() == switch and cnyb.iloc[-1]["action"] == "S"
    assert jpy["order_date"].min() == switch
    bought = cnyb.loc[cnyb["action"] == "B", "quantity"].sum()
    sold = cnyb.loc[cnyb["action"] == "S", "quantity"].sum()
    assert bought == pytest.approx(sold, abs=1e-4)          # nothing left after the switch
