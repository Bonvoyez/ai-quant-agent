import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

import scheduler
from trend_paper import advance, run_paper_cycle


def _prices(n=320):
    index = pd.date_range("2020-01-01", periods=n, freq="B")
    noise = np.where(np.arange(n) % 2, 1.001, 1.0)
    up = np.linspace(100, 160, n) * noise
    return pd.DataFrame({"SPY": up, "QQQ": up, "IEF": up, "GLD": up, "SHY": np.full(n, 80.0)}, index=index)


def test_fills_next_bar_with_cost_once():
    prices = _prices()
    state, _ = advance(None, prices.iloc[:300], 1000.0)
    assert state["values"] == {} and state["pending"]

    state, notes = advance(state, prices.iloc[:301], 1000.0)
    assert state["pending"] is None and notes
    assert sum(state["values"].values()) + state["cash"] == pytest.approx(998.0)

    repeated, notes = advance(state, prices.iloc[:301], 1000.0)
    assert notes == [] and len(repeated["history"]) == 2

    # 보유 후에는 가격 변화가 평가액에 반영되고, 21거래일째에 새 신호가 나온다.
    state, _ = advance(state, prices.iloc[:320], 1000.0)
    assert sum(state["values"].values()) > 998.0 and state["pending"] is None

    state, _ = advance(state, _prices(330).iloc[:321], 1000.0)
    assert state["pending"] and state["bars_since_signal"] == 0


@pytest.mark.asyncio
async def test_cycle_persists_and_keeps_corrupt_file(tmp_path):
    path = tmp_path / "paper.json"
    await run_paper_cycle(None, str(path), download=_prices)
    assert json.loads(path.read_text())["pending"]

    path.write_text("broken")
    with pytest.raises(ValueError):
        await run_paper_cycle(None, str(path), download=_prices)
    assert path.read_text() == "broken"


@pytest.mark.asyncio
async def test_scheduler_runs_paper_once_per_day(monkeypatch):
    calls = []

    async def fake(telegram):
        calls.append(telegram)

    monkeypatch.setattr(scheduler, "run_trend_paper_cycle", fake)
    me = SimpleNamespace(telegram="tg", _last_trend_paper_at=None, _trend_paper_date=None)
    ny = ZoneInfo("America/New_York")
    for hour, trading in ((9, True), (11, False), (11, True), (15, True)):
        await scheduler.DailyScheduler._run_trend_paper(me, datetime(2026, 12, 22, hour, tzinfo=ny), trading)
    assert calls == ["tg"]
