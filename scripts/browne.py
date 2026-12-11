"""Harry Browne's permanent portfolio: 25% world stocks, 25% long-term euro
government bonds, 25% cash (money-market fund) and 25% gold, back to 25% on the
first trading day of every January. Same engine and same Spanish tax as the model."""
from __future__ import annotations

import pandas as pd

import portfolios
import settings as S


def simulate(days: pd.DatetimeIndex | None = None):
    return portfolios.simulate(S.BROWNE_HOLDINGS, S.BROWNE_TARGETS, days,
                               months=S.BROWNE_REBALANCE_MONTHS)


def scenario(orders, distributions, usd_eur, wide) -> dict:
    return portfolios.scenario(S.BROWNE_HOLDINGS, S.BROWNE_TARGETS, orders, distributions, usd_eur, wide)
