"""일시정지, 일일 손실 한도, AI 검사 실패 차단 테스트."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import rotation_strategy
from ai_client import AIClient
from breakout_strategy import ActivePosition, BreakoutStrategyRunner
from broker import MockBroker
from settings_manager import SettingsManager

NY = ZoneInfo("America/New_York")
CANDIDATE = {
    "ticker": "UPXI",
    "gap_open_pct": 2.0,
    "rvol_prev": 2.5,
    "atr_pct": 12.0,
    "bb_width": 45.0,
    "fact_score": 0.8,
    "is_toxic_material": 0.0,
}


async def _runner(tmp_path, ai=None, **settings):
    mgr = SettingsManager(str(tmp_path / "settings.json"))
    await mgr.save({"ai_mode": "off", **settings})
    broker = MockBroker(500.0)
    broker.set_mock_price("UPXI", 5.0)
    runner = BreakoutStrategyRunner(
        broker, ai_client=ai, settings_manager=mgr, storage_file=str(tmp_path / "positions.json")
    )
    return runner, broker


@pytest.mark.asyncio
async def test_paused_blocks_breakout_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    runner, broker = await _runner(tmp_path, paused=True)
    assert await runner.screen_and_enter([CANDIDATE]) == []
    assert broker.cash == 500.0


@pytest.mark.asyncio
async def test_daily_loss_limit_sells_and_blocks_reentry(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    monkeypatch.setenv("ROTATION_CAPITAL_CAP_USD", "0")
    runner, broker = await _runner(tmp_path, max_daily_loss_pct=1.0)
    assert await runner.screen_and_enter([CANDIDATE]) == ["UPXI"]

    # -2%: 종목 손절(-3%)에는 안 걸리지만 일일 한도(-1%)는 넘는다.
    broker.set_mock_price("UPXI", 4.9)
    task = asyncio.create_task(runner.run_intraday_exit_loop(poll_interval_seconds=0))
    await asyncio.wait_for(task, 2)
    assert runner.active_positions == {}
    assert runner.entry_block_reason() == "daily loss limit"
    assert await runner.screen_and_enter([CANDIDATE]) == []

    # 재시작해도 차단이 유지된다.
    restarted = BreakoutStrategyRunner(
        broker, settings_manager=runner.settings, storage_file=runner.storage_file
    )
    assert restarted.entry_block_reason() == "daily loss limit"


@pytest.mark.asyncio
async def test_unconfigured_ai_blocks_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    runner, broker = await _runner(tmp_path, ai=None, ai_mode="deep")
    assert await runner.screen_and_enter([CANDIDATE]) == []
    assert broker.cash == 500.0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["lite", "standard", "deep"])
async def test_failed_or_malformed_ai_audit_blocks_entry(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")

    async def broken(*_):
        raise RuntimeError("gateway down")

    async def empty(*_):
        return "{}"

    for reply in (broken, empty):
        ai = AIClient(session=None)
        ai.configure("https://example.invalid", "test-key", "test-model")
        ai.fetch_raw_analysis = reply
        runner, broker = await _runner(tmp_path, ai=ai, ai_mode=mode)
        assert await runner.screen_and_enter([CANDIDATE]) == []
        assert broker.cash == 500.0


class FakeToss:
    def __init__(self, price, sell_ok=True):
        self.price, self.sell_ok, self.sold = price, sell_ok, []

    async def get_realtime_price(self, ticker):
        return self.price

    async def get_sellable_quantity(self, ticker):
        return 3.0

    async def get_balance(self):
        return 0.0

    async def sell_market_order(self, ticker):
        self.sold.append(ticker)
        return self.sell_ok


def _state(tmp_path):
    path = tmp_path / "rotation_state.json"
    path.write_text(json.dumps({"active_ticker": "TQQQ", "entry_date": "2020-01-01", "entry_price": 50.0}))
    return str(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("price,sell_ok,sold,holding", [(96.0, True, True, None), (96.0, False, True, "TQQQ"),
                                                        (98.0, True, False, "TQQQ")])
async def test_rotation_daily_loss_limit(tmp_path, monkeypatch, price, sell_ok, sold, holding):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    monkeypatch.setenv("ROTATION_CAPITAL_CAP_USD", "300")
    state_file = _state(tmp_path)
    toss = FakeToss(price, sell_ok)
    await rotation_strategy.enforce_daily_loss_limit(
        toss, None, 3.0, state_file=state_file, previous_close=lambda *_: 100.0
    )
    st = json.loads(open(state_file).read())
    assert bool(toss.sold) is sold
    assert st["active_ticker"] == holding
    assert (st.get("halted_date") == datetime.now(NY).date().isoformat()) is sold


@pytest.mark.asyncio
@pytest.mark.parametrize("paused,halted", [(True, False), (False, True), (False, False)])
async def test_rotation_cycle_respects_pause_and_halt(tmp_path, monkeypatch, paused, halted):
    import pandas as pd

    monkeypatch.setenv("ROTATION_DRY_RUN", "1")
    monkeypatch.setenv("ROTATION_CAPITAL_CAP_USD", "300")
    index = pd.date_range(end="2020-06-30", periods=60, freq="B")
    prices = pd.DataFrame({"NVDA": [100.0 + i for i in range(60)]}, index=index)
    monkeypatch.setattr(rotation_strategy.yf, "download", lambda *a, **k: prices)
    mgr = SettingsManager(str(tmp_path / "settings.json"))
    await mgr.save({"paused": paused})
    state_file = tmp_path / "rotation_state.json"
    if halted:
        state_file.write_text(json.dumps({"halted_date": datetime.now(NY).date().isoformat()}))

    class CashToss(FakeToss):
        async def get_balance(self):
            return 300.0

    await rotation_strategy.run_daily_cycle(CashToss(100.0), None, str(state_file), settings_manager=mgr)
    held = json.loads(state_file.read_text())["active_ticker"]
    assert held == (None if paused or halted else "NVDA")


def test_legacy_position_counts_full_account():
    pos = ActivePosition(ticker="A", entry_price=10.0, highest_price=10.0, entry_time=datetime.now(NY))
    assert pos.pnl_usd(9.0) / pos.reference_usd == pytest.approx(-0.1)


@pytest.mark.asyncio
async def test_dry_run_blocks_real_toss_orders(monkeypatch):
    from toss_service import TossInvestService

    monkeypatch.setenv("ROTATION_DRY_RUN", "1")
    toss = TossInvestService(None, "", "", "")

    async def forbidden(*_, **__):
        raise AssertionError("no API call expected")

    monkeypatch.setattr(toss, "_request", forbidden)
    assert await toss.buy_market_order("AMD", 10.0) is False
    assert await toss.sell_market_order("AMD") is False
