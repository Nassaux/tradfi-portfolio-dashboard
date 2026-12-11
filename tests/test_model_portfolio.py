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


def test_model_is_a_third_each_in_gold_cash_and_world_stocks():
    assert S.TARGETS == [(S.START_DATE, {"GOLD": 1 / 3, "MMF": 1 / 3, "WORLD": 1 / 3})]
    assert {h.yahoo for h in S.HOLDINGS.values()} == {"GC=F", "XEON.DE", "IWDA.AS"}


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


def test_variants_swap_one_sleeve_and_keep_a_third_each():
    import portfolios
    for holdings, targets in [(S.CHF_HOLDINGS, S.CHF_TARGETS), (S.TILT_HOLDINGS, S.TILT_TARGETS)]:
        assert sum(targets[0][1].values()) == pytest.approx(1.0)
        *_, log, _units, _cash, value = portfolios.simulate(holdings, targets)
        log["date"] = pd.to_datetime(log["date"])
        assert ((log["weight_after"] - log["target"]).abs() < 0.002).all()
        assert value.iloc[0] == pytest.approx(S.INITIAL_DEPOSIT_EUR, rel=1e-6)


def test_browne_benchmark_is_25_percent_each_every_january():
    import browne
    *_, log, _units, _cash, value = browne.simulate()
    log["date"] = pd.to_datetime(log["date"])
    assert set(log["ticker"]) == set(S.BROWNE_HOLDINGS)
    assert (log["date"].dt.month == 1).all()
    assert ((log["weight_after"] - 0.25).abs() < 0.001).all()
    assert value.iloc[0] == pytest.approx(S.INITIAL_DEPOSIT_EUR, rel=1e-6)
