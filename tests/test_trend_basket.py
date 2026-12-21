import numpy as np
import pandas as pd
import pytest

from backtest_rotation import simulate
from trend_basket import target_weights


def _prices(n=320):
    index = pd.date_range("2020-01-01", periods=n, freq="B")
    noise = np.where(np.arange(n) % 2, 1.001, 1.0)
    up, down = np.linspace(100, 160, n) * noise, np.linspace(160, 100, n) * noise
    return pd.DataFrame({"SPY": up, "QQQ": up, "IEF": down, "GLD": down, "SHY": np.full(n, 80.0)}, index=index)


def test_assets_below_average_move_to_cash():
    weights = target_weights(_prices())
    assert set(weights) == {"SPY", "QQQ", "SHY"}
    assert sum(weights.values()) == pytest.approx(1.0)


def test_signal_is_traded_one_day_later_and_cost_is_charged():
    prices = _prices()
    curve = simulate(prices, lambda _: {"SHY": 1.0}, prices.index[260], cost=0.01)
    assert curve.iloc[0] == pytest.approx(0.99)
    assert curve.iloc[-1] == pytest.approx(0.99)
