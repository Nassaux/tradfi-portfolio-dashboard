"""Harry Browne's permanent portfolio, run through the same engine as the model.

25% world stocks, 25% long-term euro government bonds, 25% cash (money-market fund)
and 25% gold, rebalanced to 25% on the first trading day of every January. The
simulation and the Spanish tax use the same code as the model: only the holdings
and the target mix are swapped in for the duration of the call.
"""
from __future__ import annotations

from contextlib import contextmanager

import pandas as pd

import generate_model_orders as gmo
import settings as S


@contextmanager
def browne_holdings():
    saved = S.HOLDINGS, S.TARGETS
    S.HOLDINGS, S.TARGETS = S.BROWNE_HOLDINGS, S.BROWNE_TARGETS
    try:
        yield
    finally:
        S.HOLDINGS, S.TARGETS = saved


def simulate(days: pd.DatetimeIndex | None = None):
    """(orders, distributions, rebalance log, units, cash, daily EUR value). With
    `days`, prices are aligned to those trading days so curves compare day by day."""
    with browne_holdings():
        px = gmo.load_prices()
        if days is not None:
            px = px.reindex(px.index.union(days)).sort_index().ffill().loc[days].dropna()
        return gmo.simulate(px, gmo.load_distributions(), months=S.BROWNE_REBALANCE_MONTHS)


def scenario(orders: pd.DataFrame, distributions: pd.DataFrame, usd_eur, wide) -> dict:
    """Spanish tax for the Browne orders (see spanish_tax.scenario)."""
    import spanish_tax as T
    with browne_holdings():
        return T.scenario(orders, distributions, usd_eur, wide)
