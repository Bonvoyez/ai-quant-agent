# dashboard_server.py
import os
import json
import hmac
import logging
from pathlib import Path
from aiohttp import web
from settings_manager import SettingsManager
from analytics_manager import analytics_manager
from toss_service import TossInvestService
from trend_paper import summary as paper_summary

logger = logging.getLogger("StockReporter")

DASHBOARD_TOKEN = os.getenv("DASHBOARD_TOKEN", "")
DASHBOARD_HTML_PATH = Path(__file__).parent / "dashboard.html"
BACKTEST_HTML_PATH = Path(__file__).parent / "visualize_backtest.html"
HISTORY_FILE = "history.json"
ACTIVE_TRADES_FILE = "active_trades.json"
POSITIONS_FILE = "breakout_positions.json"
ROTATION_STATE_FILE = "rotation_state.json"
TREND_PAPER_FILE = "trend_paper_state.json"

settings_manager = SettingsManager()


def _check_token(request: web.Request) -> bool:
    """
    URL 쿼리스트링의 token 파라미터와 서버에 설정된 DASHBOARD_TOKEN을 비교합니다.
    hmac.compare_digest를 사용해 타이밍 공격을 방지합니다. DASHBOARD_TOKEN
    자체가 비어있으면(설정 안 함) 무조건 거부합니다.
    """
    if not DASHBOARD_TOKEN:
        return False
    token = request.query.get("token", "")
    return hmac.compare_digest(token, DASHBOARD_TOKEN)


def _read_json_file(path: str):
    p = Path(path)
    if not p.exists():
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"❌ Failed to read dashboard storage file ({path}): {e}")
        return []


def _strategy_status(mode: str, rot_state: dict) -> dict:
    paper_text = None
    paper = _read_json_file(TREND_PAPER_FILE)
    if paper:
        try:
            paper_text = paper_summary(paper)
        except Exception as e:
            logger.error(f"Failed to summarize trend paper state: {e}")
    return {
        "mode": mode,
        "ai_mode": settings_manager.load()["ai_mode"],
        "holding": rot_state.get("active_ticker"),
        "last_run_date": rot_state.get("last_run_date"),
        "trend_paper": paper_text,
    }


async def handle_history(request: web.Request) -> web.Response:
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard API auth failed (history) - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(_read_json_file(HISTORY_FILE))


async def handle_active_trades(request: web.Request) -> web.Response:
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard API auth failed (active_trades) - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(_read_json_file(ACTIVE_TRADES_FILE))


async def handle_get_settings(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(settings_manager.load())


async def handle_post_settings(request: web.Request) -> web.Response:
    """Updates dashboard settings."""
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard settings update auth failed - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid json body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid json body"}, status=400)
    saved = await settings_manager.save({**settings_manager.load(), **body})
    return web.json_response(saved)


async def handle_summary(request: web.Request) -> web.Response:
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard API auth failed (summary) - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    
    timeframe = request.query.get("timeframe", "all")
    scheduler = request.app.get("scheduler")
    
    balance_usd = 0.0
    active_positions = {}
    broker = getattr(scheduler, "broker", None)

    if broker:
        try:
            balance_usd = await broker.get_balance()
        except Exception as e:
            logger.debug(f"Could not fetch live broker balance for dashboard: {e}")

    # 전략이 쓰는 포지션 객체는 건드리지 않고 복사본(dict)만 만든다.
    runner = getattr(scheduler, "breakout_runner", None)
    if runner:
        active_positions = {t: p.to_dict() for t, p in runner.active_positions.items()}
    if not active_positions:
        pos_data = _read_json_file(POSITIONS_FILE)
        if isinstance(pos_data, list):
            active_positions = {item["ticker"]: dict(item) for item in pos_data if item.get("ticker")}

    mode = settings_manager.load()["strategy_mode"]
    rot_state = _read_json_file(ROTATION_STATE_FILE) or {}
    held = rot_state.get("active_ticker")
    if held and held not in active_positions:
        entry_p = float(rot_state.get("entry_price") or 0.0)
        active_positions[held] = {
            "ticker": held,
            "entry_price": entry_p,
            "highest_price": entry_p,
            "current_price": entry_p,
            "entry_time": rot_state.get("entry_date", ""),
            "strategy": "trend",
        }

    # Fetch live current prices for active positions
    if active_positions:
        for ticker, pos in active_positions.items():
            try:
                curr_p = None
                if broker:
                    curr_p = await broker.get_realtime_price(ticker)
                if not curr_p or curr_p <= 0:
                    from market_data import MarketDataCollector
                    curr_p = await MarketDataCollector.get_realtime_price(ticker)
                if curr_p and curr_p > 0:
                    pos["current_price"] = curr_p
            except Exception as pe:
                logger.debug(f"Failed to fetch live price for {ticker}: {pe}")

    summary = analytics_manager.get_dashboard_summary(
        current_balance_usd=balance_usd,
        active_positions=active_positions,
        selected_timeframe=timeframe,
    )
    summary["strategy"] = _strategy_status(mode, rot_state)
    summary["account"]["broker"] = "Toss OpenAPI" if isinstance(broker, TossInvestService) else "Virtual (Mock)"
    return web.json_response(summary)


async def handle_dashboard(request: web.Request) -> web.Response:
    if not DASHBOARD_HTML_PATH.exists():
        return web.Response(text="dashboard.html not found. Ensure it is placed in the project root directory.", status=500)
    return web.FileResponse(DASHBOARD_HTML_PATH)


async def handle_backtest(request: web.Request) -> web.Response:
    if not BACKTEST_HTML_PATH.exists():
        return web.Response(text="visualize_backtest.html not found.", status=404)
    return web.FileResponse(BACKTEST_HTML_PATH)


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def handle_preflight(request: web.Request) -> web.Response:
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard API auth failed (preflight) - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    from preflight_check import get_preflight_status_dict
    data = await get_preflight_status_dict()
    return web.json_response(data)


_ONTOLOGY_CACHE = {"ts": 0.0, "signals": {}, "defensive": {}, "regime_info": {}}


async def handle_ontology(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)

    import asyncio
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import yfinance as yf
    import pandas as pd
    import rotation_strategy as rs
    from ontology_regime import ASSET_ONTOLOGY, DEFENSIVE_UNIVERSE, evaluate_macro_regime

    st = rs._load_state()
    active_ticker = st.get("active_ticker")
    now = time.time()
    now_ny = datetime.now(ZoneInfo("America/New_York"))

    if now - _ONTOLOGY_CACHE["ts"] > 300 or not _ONTOLOGY_CACHE["signals"]:
        try:
            df = await asyncio.to_thread(
                yf.download, rs.DOWNLOAD_UNIVERSE, period="6mo", auto_adjust=True, progress=False
            )
            prices = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df
            if len(prices) and prices.index[-1].date() >= now_ny.date():
                prices = prices.iloc[:-1]

            regime_info = evaluate_macro_regime(prices)
            sig = rs.compute_leader_signals(prices, regime_info=regime_info)

            def_info = {}
            for dtk in DEFENSIVE_UNIVERSE:
                if dtk in prices.columns:
                    ds = prices[dtk].dropna()
                    if len(ds) >= 50:
                        dclose = float(ds.iloc[-1])
                        dsma50 = float(ds.iloc[-50:].mean())
                        dprev20 = float(ds.iloc[-21]) if len(ds) >= 21 else dclose
                        dmom20 = ((dclose / dprev20) - 1.0) * 100.0 if dprev20 > 0 else 0.0
                        def_info[dtk] = {
                            "close": dclose,
                            "sma50": dsma50,
                            "mom_pct": dmom20,
                            "score": dmom20,
                            "eligible": dclose > dsma50 and dmom20 > 0.0,
                            "reason": f"Safe-Haven (20d {dmom20:+.1f}%)" if dclose > dsma50 else f"Below SMA50 (${dclose:.2f})",
                        }

            _ONTOLOGY_CACHE["signals"] = sig
            _ONTOLOGY_CACHE["defensive"] = def_info
            _ONTOLOGY_CACHE["regime_info"] = regime_info
            _ONTOLOGY_CACHE["ts"] = now
        except Exception as e:
            logger.warning(f"Ontology signal fetch failed: {e}")

    sig = _ONTOLOGY_CACHE["signals"]
    def_info = _ONTOLOGY_CACHE["defensive"]
    regime_info = _ONTOLOGY_CACHE["regime_info"] or {"regime": "RISK_ON", "vix": 20.0, "tnx_change_20d": 0.0, "spy_above_sma50": True, "force_risk_off": False, "rate_rising": False}

    offensive_eligible = any(sig.get(t, {}).get("eligible", False) for t in rs.OFFENSIVE_UNIVERSE)
    top_leader, _ = rs.select_top_leader(sig)

    if regime_info.get("force_risk_off"):
        display_regime = f"VIX CRASH GUARD (VIX {regime_info.get('vix', 0):.1f} > 28)"
        regime_status = "off"
    elif not offensive_eligible:
        display_regime = "RISK-OFF (DEFENSIVE SAFE-HAVEN)"
        regime_status = "off"
    elif regime_info.get("rate_rising"):
        display_regime = f"RATE RISING (+{regime_info.get('tnx_change_20d', 0):.2f} 10Y)"
        regime_status = "warn"
    else:
        display_regime = "RISK-ON (GROWTH MOMENTUM)"
        regime_status = "on"

    vix_val = float(regime_info.get("vix", 20.0))
    tnx_chg = float(regime_info.get("tnx_change_20d", 0.0))
    spy_ok = bool(regime_info.get("spy_above_sma50", True))
    rate_rising = bool(regime_info.get("rate_rising", False))

    nodes = [
        {"id": "VIX", "label": f"VIX {vix_val:.1f}", "type": "macro", "x": 180, "y": 48, "status": "off" if vix_val > 28.0 else "on", "detail": "Crash Guard triggers > 28.0"},
        {"id": "REGIME", "label": display_regime, "type": "macro", "x": 590, "y": 48, "status": regime_status, "detail": f"Holding: {active_ticker or 'CASH'} | Top Signal: {top_leader or 'DEFENSIVE'}"},
        {"id": "TNX", "label": f"10Y {tnx_chg:+.2f}", "type": "macro", "x": 860, "y": 48, "status": "warn" if rate_rising else "sector", "detail": "Rate Rising >= +0.30 in 20d applies ontology weights"},
        {"id": "SPY", "label": "SPY TREND", "type": "macro", "x": 1040, "y": 48, "status": "on" if spy_ok else "off", "detail": "Above SMA50" if spy_ok else "Below SMA50"},
        {"id": "SEC_SEMI", "label": "AI & Semis", "type": "sector", "x": 150, "y": 160, "status": "sector", "detail": "High-beta semiconductor compute cycle"},
        {"id": "SEC_TECH", "label": "Nasdaq / AI SW", "type": "sector", "x": 380, "y": 160, "status": "sector", "detail": "Mega-cap tech & enterprise AI"},
        {"id": "SEC_CYCLICAL", "label": "Cyclical / EV", "type": "sector", "x": 585, "y": 160, "status": "sector", "detail": "High-volatility mobility & industrials"},
        {"id": "SEC_VALUE", "label": "Rate / Inflation", "type": "sector", "x": 790, "y": 160, "status": "sector", "detail": "Energy & Financials (Rate-rising beneficiaries)"},
        {"id": "SEC_SAFE", "label": "Safe Havens", "type": "sector", "x": 1030, "y": 160, "status": "safe", "detail": "Gold & US Treasuries (Capital preservation)"},
    ]

    asset_coords = {
        "SOXL": (55, 305),
        "SMH": (150, 305),
        "NVDA": (245, 305),
        "TQQQ": (340, 305),
        "PLTR": (435, 305),
        "TSLA": (540, 305),
        "XLI": (635, 305),
        "XLE": (740, 305),
        "XLF": (835, 305),
        "GLD": (940, 305),
        "SGOV": (1035, 305),
        "SHY": (1130, 305),
    }

    for tk, (x, y) in asset_coords.items():
        is_def = tk in DEFENSIVE_UNIVERSE
        info = def_info.get(tk, {}) if is_def else sig.get(tk, {})
        is_held = (tk == active_ticker)
        status = "held" if is_held else ("safe" if is_def else ("eligible" if info.get("eligible") else "off"))
        sens = float(ASSET_ONTOLOGY.get(tk, {}).get("rate_sensitivity", 0.0))
        nodes.append({
            "id": tk,
            "label": tk,
            "type": "asset",
            "x": x,
            "y": y,
            "status": status,
            "is_held": is_held,
            "rate_sensitivity": sens,
            "close": round(info.get("close", 0.0), 2),
            "sma50": round(info.get("sma50", 0.0), 2),
            "mom_pct": round(info.get("mom_pct", 0.0), 2),
            "score": round(info.get("score", -999.0), 2),
            "detail": info.get("reason", "No data"),
        })

    def _edge_style(tk: str):
        if tk == active_ticker:
            return "active", ""
        if rate_rising:
            sens = float(ASSET_ONTOLOGY.get(tk, {}).get("rate_sensitivity", 0.0))
            if sens > 0:
                return "boost", f"+{int(sens*100)}% BOOST"
            if sens < 0:
                return "penalty", f"{int(sens*100)}% PENALTY"
        return "normal", ""

    sector_map = [
        ("SEC_SEMI", "SOXL", "3X_LEV"),
        ("SEC_SEMI", "SMH", "SECTOR"),
        ("SEC_SEMI", "NVDA", "LEADER"),
        ("SEC_TECH", "TQQQ", "3X_LEV"),
        ("SEC_TECH", "PLTR", "LEADER"),
        ("SEC_CYCLICAL", "TSLA", "LEADER"),
        ("SEC_CYCLICAL", "XLI", "SECTOR"),
        ("SEC_VALUE", "XLE", "HEDGE"),
        ("SEC_VALUE", "XLF", "RATE+"),
        ("SEC_SAFE", "GLD", "GOLD"),
        ("SEC_SAFE", "SGOV", "T-BILL"),
        ("SEC_SAFE", "SHY", "TREASURY"),
    ]

    edges = [
        {"from": "VIX", "to": "REGIME", "label": "GUARD", "active": vix_val > 28.0, "edge_style": "penalty" if vix_val > 28.0 else "normal"},
        {"from": "TNX", "to": "REGIME", "label": "RATES", "active": rate_rising, "edge_style": "penalty" if rate_rising else "normal"},
        {"from": "SPY", "to": "REGIME", "label": "TREND", "active": spy_ok, "edge_style": "boost" if spy_ok else "penalty"},
        {"from": "REGIME", "to": "SEC_SEMI", "label": "DRIVES", "active": active_ticker in ("SOXL", "SMH", "NVDA"), "edge_style": "active" if active_ticker in ("SOXL", "SMH", "NVDA") else "normal"},
        {"from": "REGIME", "to": "SEC_TECH", "label": "DRIVES", "active": active_ticker in ("TQQQ", "PLTR"), "edge_style": "active" if active_ticker in ("TQQQ", "PLTR") else "normal"},
        {"from": "REGIME", "to": "SEC_CYCLICAL", "label": "DRIVES", "active": active_ticker in ("TSLA", "XLI"), "edge_style": "active" if active_ticker in ("TSLA", "XLI") else "normal"},
        {"from": "REGIME", "to": "SEC_VALUE", "label": "ROTATES", "active": active_ticker in ("XLE", "XLF"), "edge_style": "active" if active_ticker in ("XLE", "XLF") else "normal"},
        {"from": "REGIME", "to": "SEC_SAFE", "label": "HEDGES_TO", "active": active_ticker in DEFENSIVE_UNIVERSE, "edge_style": "active" if active_ticker in DEFENSIVE_UNIVERSE else "normal"},
    ]

    for sec, tk, default_lbl in sector_map:
        st_name, lbl_override = _edge_style(tk)
        edges.append({
            "from": sec,
            "to": tk,
            "label": lbl_override or default_lbl,
            "active": tk == active_ticker,
            "edge_style": st_name,
        })

    return web.json_response({
        "regime": display_regime,
        "active_ticker": active_ticker,
        "top_leader": top_leader,
        "days_held": st.get("trading_days_held", 0),
        "nodes": nodes,
        "edges": edges,
    })


def create_dashboard_app(scheduler=None) -> web.Application:
    app = web.Application()
    if scheduler is not None:
        app["scheduler"] = scheduler

    app.router.add_get("/api/summary", handle_summary)
    app.router.add_get("/api/history", handle_history)
    app.router.add_get("/api/active-trades", handle_active_trades)
    app.router.add_get("/api/settings", handle_get_settings)
    app.router.add_post("/api/settings", handle_post_settings)
    app.router.add_get("/api/preflight", handle_preflight)
    app.router.add_get("/api/ontology", handle_ontology)
    app.router.add_get("/dashboard", handle_dashboard)
    app.router.add_get("/backtest", handle_backtest)
    app.router.add_get("/", handle_dashboard)
    app.router.add_get("/health", handle_health)
    return app