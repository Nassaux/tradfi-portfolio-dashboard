"""Run another set of holdings through the same engine as the model.

The simulation (generate_model_orders.simulate) and the Spanish tax
(spanish_tax.scenario) read settings.HOLDINGS and settings.TARGETS; `using`
swaps in other holdings and targets for the duration of a call. Used for
Browne's permanent portfolio, or any other set of holdings worth comparing.
"""
from __future__ import annotations

from contextlib import contextmanager

import pandas as pd

import generate_model_orders as gmo
import settings as S


@contextmanager
def using(holdings: dict, targets: list):
    saved = S.HOLDINGS, S.TARGETS
    S.HOLDINGS, S.TARGETS = holdings, targets
    try:
        yield
    finally:
        S.HOLDINGS, S.TARGETS = saved


def simulate(holdings: dict, targets: list, days: pd.DatetimeIndex | None = None, **kw):
    """(orders, distributions, rebalance log, units, cash, daily EUR value). With
    `days`, prices are aligned to those trading days so curves compare day by day."""
    with using(holdings, targets):
        px = gmo.load_prices()
        if days is not None:
            px = px.reindex(px.index.union(days)).sort_index().ffill().loc[days].dropna()
        return gmo.simulate(px, gmo.load_distributions(), **kw)


def scenario(holdings: dict, targets: list, orders: pd.DataFrame, distributions: pd.DataFrame,
             usd_eur, wide) -> dict:
    """Spanish tax for these holdings' orders (see spanish_tax.scenario)."""
    import spanish_tax as T
    with using(holdings, targets):
        return T.scenario(orders, distributions, usd_eur, wide)
