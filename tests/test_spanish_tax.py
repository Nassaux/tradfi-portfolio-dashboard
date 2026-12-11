"""Checks on the Spanish IRPF calculation (run: python -m pytest -q)."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import spanish_tax as T  # noqa: E402


def test_savings_scale_2025():
    # 6,000 x 19% + 5,000 x 21%
    assert T.savings_tax(11_000, 2025) == pytest.approx(1140 + 1050)
    # top band: 30% above 300k from 2025, 28% in 2024
    assert T.savings_tax(310_000, 2025) - T.savings_tax(300_000, 2025) == pytest.approx(3000)
    assert T.savings_tax(310_000, 2024) - T.savings_tax(300_000, 2024) == pytest.approx(2800)


def _divs(rows):
    d = pd.DataFrame(rows, columns=["year", "gross_eur", "us_withholding_eur"])
    return d


def test_loss_offsets_25pct_of_dividends_then_carries_forward():
    gains = pd.DataFrame({"year": [2021, 2022], "gain_eur": [-2000.0, 3000.0]})
    divs = _divs([(2021, 400.0, 0.0), (2022, 0.0, 0.0)])
    t = T.yearly_tax(gains, divs).set_index("year")
    assert t.loc[2021, "savings_base_eur"] == pytest.approx(300)          # 400 - 25% x 400
    assert t.loc[2021, "loss_carried_forward_eur"] == pytest.approx(1900)
    assert t.loc[2022, "savings_base_eur"] == pytest.approx(1100)         # 3000 - 1900
    assert t.loc[2022, "loss_carried_forward_eur"] == pytest.approx(0)


def test_us_credit_never_exceeds_spanish_tax_on_dividends():
    gains = pd.DataFrame({"year": [2020], "gain_eur": [0.0]})
    divs = _divs([(2020, 1000.0, 300.0)])     # 30% withheld (no W-8BEN)
    t = T.yearly_tax(gains, divs).iloc[0]
    assert t["double_tax_credit_eur"] == pytest.approx(190)              # capped at 19% Spanish tax
    assert t["spanish_tax_due_eur"] == pytest.approx(0)


def test_generated_tax_tables_are_consistent():
    by_year = pd.read_csv(ROOT / "csv" / "tax_by_year.csv")
    gains = pd.read_csv(ROOT / "csv" / "tax_realized_gains.csv")
    assert (by_year["spanish_tax_due_eur"] >= 0).all()
    per_year = gains.groupby("year")["gain_eur"].sum()
    for _, r in by_year.iterrows():
        assert r["net_capital_gain_eur"] == pytest.approx(per_year.get(r["year"], 0.0), abs=0.05)
    assert not gains["two_month_rule_applies"].any()
