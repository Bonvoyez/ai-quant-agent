import json
import pandas as pd
import pytest
from aiohttp.test_utils import TestClient, TestServer

import dashboard_server as ds
import ontology_regime as ont
import rotation_strategy as rs
import trade_logger as tl
from trade_logger import trade_logger


def _make_full_prices(n=70, offensive_slope=-0.4, shy_slope=-0.05, sgov_slope=0.02):
    dates = pd.date_range("2026-01-01", periods=n, freq="B")
    data = {}
    for tk in rs.OFFENSIVE_UNIVERSE:
        data[tk] = [100.0 * ((1 + offensive_slope / 100.0) ** i) for i in range(n)]
    data["GLD"] = [200.0 * ((1 - 0.1 / 100.0) ** i) for i in range(n)]
    data["SHY"] = [82.0 * ((1 + shy_slope / 100.0) ** i) for i in range(n)]
    data["SGOV"] = [100.0 * ((1 + sgov_slope / 100.0) ** i) for i in range(n)]
    data["^VIX"] = [20.0] * n
    data["^TNX"] = [4.2] * n
    data["SPY"] = [500.0] * n
    return pd.DataFrame(data, index=dates)


def test_sgov_selected_over_falling_shy():
    df = _make_full_prices(70, offensive_slope=-0.4, shy_slope=-0.05, sgov_slope=0.03)
    tk, reason = ont.select_defensive_asset(df)
    assert tk == "SGOV"
    assert "Defensive Safe-Haven" in reason


@pytest.mark.asyncio
async def test_ontology_api_risk_off_when_all_offensive_red(monkeypatch, tmp_path):
    df = _make_full_prices(70, offensive_slope=-0.4, shy_slope=0.01, sgov_slope=0.03)

    def fake_download(*args, **kwargs):
        return df

    monkeypatch.setattr("yfinance.download", fake_download)
    monkeypatch.setattr(ds, "_ONTOLOGY_CACHE", {"ts": 0.0, "signals": {}, "defensive": {}, "regime_info": {}})
    monkeypatch.setattr(ds, "DASHBOARD_TOKEN", "test_token")
    monkeypatch.setattr(rs, "_load_state", lambda: {"active_ticker": "SHY", "trading_days_held": 0})

    app = ds.create_dashboard_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/ontology?token=test_token")
        assert resp.status == 200
        payload = await resp.json()
        assert payload["regime"].startswith("RISK-OFF")
        assert len(payload["nodes"]) == 21
        shy_node = next(n for n in payload["nodes"] if n["id"] == "SHY")
        assert shy_node["is_held"] is True


@pytest.mark.asyncio
async def test_rotation_exit_records_trade_history(monkeypatch, tmp_path):
    monkeypatch.setenv("ROTATION_DRY_RUN", "0")
    state_file = str(tmp_path / "rot_state.json")
    rs._save_state({
        "active_ticker": "TSLA",
        "entry_date": "2026-12-01",
        "entry_price": 300.0,
        "trading_days_held": 2,
        "last_run_date": "2026-12-02",
        "equity_peak": 350.0,
    }, state_file)

    df = _make_full_prices(70, offensive_slope=-0.4, shy_slope=-0.05, sgov_slope=0.03)

    def fake_download(*args, **kwargs):
        return df

    monkeypatch.setattr(rs.yf, "download", fake_download)

    class DummyToss:
        async def get_balance(self): return 10.0
        async def get_sellable_quantity(self, t): return 1.0 if t == "TSLA" else 0.0
        async def get_realtime_price(self, t): return 285.0 if t == "TSLA" else 100.0
        async def sell_market_order(self, t): return True
        async def buy_market_order(self, t, amt): return True

    class DummyTG:
        async def send_message(self, m): pass

    await rs.run_daily_cycle(DummyToss(), DummyTG(), state_file=state_file)
    assert tl.TRADE_HISTORY_FILE.exists()
    with open(tl.TRADE_HISTORY_FILE, "r", encoding="utf-8") as f:
        hist = json.load(f)
    assert any(h["ticker"] == "TSLA" and h["exit_price"] == 285.0 for h in hist)
