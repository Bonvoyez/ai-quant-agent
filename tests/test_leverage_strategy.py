import json

import numpy as np
import pandas as pd
import pytest

from leverage_strategy import run_daily_cycle, target_asset
from settings_manager import SettingsManager


def _closes(start=100.0, end=200.0, swing=0.0):
    index = pd.date_range("2020-01-01", periods=260, freq="B")
    noise = 1 + swing * np.where(np.arange(260) % 2, 1, -1)
    return pd.Series(np.linspace(start, end, 260) * noise, index=index)


def test_signal_levels():
    assert target_asset(_closes()) == "TQQQ"
    assert target_asset(_closes(swing=0.02)) == "QQQ"
    assert target_asset(_closes(200.0, 100.0)) is None


def test_trend_needs_two_of_three_averages():
    # 마지막 값 100이 250일 평균 위에만 있으면(1표) 현금, 150·200일 평균 위에 있으면(2표) 보유.
    assert target_asset(pd.Series([50.0] * 100 + [130.0] * 149 + [100.0])) is None
    assert target_asset(pd.Series([300.0] * 50 + [50.0] * 199 + [100.0])) == "QQQ"


class Broker:
    def __init__(self):
        self.orders = []

    async def get_sellable_quantity(self, ticker):
        return 2.0

    async def get_balance(self):
        return 300.0

    async def get_realtime_price(self, ticker):
        return 50.0

    async def sell_market_order(self, ticker):
        self.orders.append(("SELL", ticker))
        return True

    async def buy_market_order(self, ticker, budget):
        self.orders.append(("BUY", ticker))
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("paused,orders", [(False, [("SELL", "QQQ"), ("BUY", "TQQQ")]), (True, [("SELL", "QQQ")])])
async def test_switch_sells_then_buys_unless_paused(tmp_path, monkeypatch, paused, orders):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    monkeypatch.setenv("ROTATION_CAPITAL_CAP_USD", "300")
    settings = SettingsManager(str(tmp_path / "settings.json"))
    await settings.save({"paused": paused, "strategy_mode": "leverage"})
    assert settings.load()["strategy_mode"] == "leverage"
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"active_ticker": "QQQ"}))
    broker = Broker()
    await run_daily_cycle(broker, None, str(state), settings, download=_closes)
    assert broker.orders == orders


@pytest.mark.asyncio
async def test_dry_run_and_bad_data_send_no_orders(tmp_path, monkeypatch):
    broker = Broker()
    state = tmp_path / "state.json"
    monkeypatch.setenv("ROTATION_DRY_RUN", "1")
    await run_daily_cycle(broker, None, str(state), download=_closes)
    assert json.loads(state.read_text())["active_ticker"] == "TQQQ"

    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    await run_daily_cycle(broker, None, str(state), download=lambda: _closes().iloc[:10])
    assert broker.orders == []
