# dashboard_server.py
import os
import json
import hmac
import logging
from pathlib import Path
from aiohttp import web
from settings_manager import SettingsManager
from analytics_manager import analytics_manager

logger = logging.getLogger("StockReporter")

DASHBOARD_TOKEN = os.getenv("DASHBOARD_TOKEN", "")
DASHBOARD_HTML_PATH = Path(__file__).parent / "dashboard.html"
BACKTEST_HTML_PATH = Path(__file__).parent / "visualize_backtest.html"
HISTORY_FILE = "history.json"
ACTIVE_TRADES_FILE = "active_trades.json"
POSITIONS_FILE = "breakout_positions.json"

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
    saved = await settings_manager.save(body)
    return web.json_response(saved)


async def handle_summary(request: web.Request) -> web.Response:
    if not _check_token(request):
        logger.warning(f"🚫 Dashboard API auth failed (summary) - IP: {request.remote}")
        return web.json_response({"error": "unauthorized"}, status=401)
    
    timeframe = request.query.get("timeframe", "all")
    scheduler = request.app.get("scheduler")
    
    balance_usd = 0.0
    active_positions = {}
    
    if scheduler:
        try:
            if hasattr(scheduler, "broker") and scheduler.broker:
                balance_usd = await scheduler.broker.get_balance()
        except Exception as e:
            logger.debug(f"Could not fetch live broker balance for dashboard: {e}")
            
        if hasattr(scheduler, "breakout_runner") and scheduler.breakout_runner:
            active_positions = scheduler.breakout_runner.active_positions
            
    if not active_positions:
        pos_data = _read_json_file(POSITIONS_FILE)
        if isinstance(pos_data, list):
            for item in pos_data:
                t = item.get("ticker")
                if t:
                    active_positions[t] = dict(item)

    # Fetch live current prices for active positions
    broker = getattr(scheduler, "broker", None)
    if active_positions:
        for ticker, pos in list(active_positions.items()):
            try:
                curr_p = None
                if broker:
                    curr_p = await broker.get_realtime_price(ticker)
                if not curr_p or curr_p <= 0:
                    from market_data import MarketDataCollector
                    curr_p = await MarketDataCollector.get_realtime_price(ticker)
                if curr_p and curr_p > 0:
                    if isinstance(pos, dict):
                        pos["current_price"] = curr_p
                    else:
                        setattr(pos, "current_price", curr_p)
            except Exception as pe:
                logger.debug(f"Failed to fetch live price for {ticker}: {pe}")

    summary = analytics_manager.get_dashboard_summary(
        current_balance_usd=balance_usd,
        active_positions=active_positions,
        selected_timeframe=timeframe,
    )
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


_ONTOLOGY_CACHE = {"ts": 0.0, "signals": {}}


async def handle_ontology(request: web.Request) -> web.Response:
    if not _check_token(request):
        return web.json_response({"error": "unauthorized"}, status=401)

    import asyncio
    import time
    import yfinance as yf
    import pandas as pd
    import rotation_strategy as rs

    st = rs._load_state()
    active_ticker = st.get("active_ticker")
    now = time.time()

    if now - _ONTOLOGY_CACHE["ts"] > 300 or not _ONTOLOGY_CACHE["signals"]:
        try:
            tickers = rs.SIGNAL_UNIVERSE + ["SHY"]
            df = await asyncio.to_thread(
                yf.download, tickers, period="6mo", auto_adjust=True, progress=False
            )
            prices = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df
            sig = rs.compute_leader_signals(prices)
            if "SHY" in prices.columns:
                shy_s = prices["SHY"].dropna()
                if len(shy_s) > 0:
                    sig["SHY"] = {
                        "close": float(shy_s.iloc[-1]),
                        "sma50": float(shy_s.iloc[-50:].mean()),
                        "mom_pct": ((float(shy_s.iloc[-1]) / float(shy_s.iloc[-41])) - 1.0) * 100.0 if len(shy_s) > 41 else 0.0,
                        "vol_pct": float(shy_s.pct_change().iloc[-20:].std() * 100.0),
                        "score": 0.0,
                        "eligible": True,
                        "reason": "Safe Harbor (1-3Y US Treasury)",
                    }
            _ONTOLOGY_CACHE["signals"] = sig
            _ONTOLOGY_CACHE["ts"] = now
        except Exception as e:
            logger.warning(f"Ontology signal fetch failed: {e}")

    sig = _ONTOLOGY_CACHE["signals"]
    top_leader, _ = rs.select_top_leader(sig)
    regime = "RISK-ON" if top_leader else "RISK-OFF (CRASH GUARD)"

    nodes = [
        {"id": "REGIME", "label": regime, "type": "macro", "x": 450, "y": 48, "status": "on" if top_leader else "off", "detail": f"Active: {active_ticker or 'CASH'} | Top: {top_leader or 'SHY'}"},
        {"id": "SEC_SEMI", "label": "AI & Semis", "type": "sector", "x": 165, "y": 155, "status": "sector", "detail": "High-beta semiconductor compute cycle"},
        {"id": "SEC_TECH", "label": "Nasdaq / AI SW", "type": "sector", "x": 380, "y": 155, "status": "sector", "detail": "Mega-cap tech & enterprise AI"},
        {"id": "SEC_EV", "label": "Autonomous / EV", "type": "sector", "x": 585, "y": 155, "status": "sector", "detail": "High-volatility mobility & robotics"},
        {"id": "SEC_SAFE", "label": "US Treasuries", "type": "sector", "x": 775, "y": 155, "status": "safe", "detail": "Capital preservation during drawdowns"},
    ]

    asset_coords = {
        "SOXL": (95, 290),
        "NVDA": (235, 290),
        "TQQQ": (345, 290),
        "PLTR": (465, 290),
        "TSLA": (585, 290),
        "SHY": (775, 290),
    }

    for tk, (x, y) in asset_coords.items():
        info = sig.get(tk, {})
        is_held = (tk == active_ticker)
        status = "held" if is_held else ("eligible" if info.get("eligible") else "off")
        if tk == "SHY" and not is_held:
            status = "safe"
        nodes.append({
            "id": tk,
            "label": tk,
            "type": "asset",
            "x": x,
            "y": y,
            "status": status,
            "is_held": is_held,
            "close": round(info.get("close", 0.0), 2),
            "sma50": round(info.get("sma50", 0.0), 2),
            "mom_pct": round(info.get("mom_pct", 0.0), 2),
            "score": round(info.get("score", -999.0), 2),
            "detail": info.get("reason", "No data"),
        })

    edges = [
        {"from": "REGIME", "to": "SEC_SEMI", "label": "DRIVES", "active": active_ticker in ("SOXL", "NVDA")},
        {"from": "REGIME", "to": "SEC_TECH", "label": "DRIVES", "active": active_ticker in ("TQQQ", "PLTR")},
        {"from": "REGIME", "to": "SEC_EV", "label": "DRIVES", "active": active_ticker == "TSLA"},
        {"from": "REGIME", "to": "SEC_SAFE", "label": "HEDGES_TO", "active": active_ticker == "SHY"},
        {"from": "SEC_SEMI", "to": "SOXL", "label": "3X_LEV", "active": active_ticker == "SOXL"},
        {"from": "SEC_SEMI", "to": "NVDA", "label": "LEADER", "active": active_ticker == "NVDA"},
        {"from": "SEC_TECH", "to": "TQQQ", "label": "3X_LEV", "active": active_ticker == "TQQQ"},
        {"from": "SEC_TECH", "to": "PLTR", "label": "LEADER", "active": active_ticker == "PLTR"},
        {"from": "SEC_EV", "to": "TSLA", "label": "LEADER", "active": active_ticker == "TSLA"},
        {"from": "SEC_SAFE", "to": "SHY", "label": "SAFE_HARBOR", "active": active_ticker == "SHY"},
    ]

    return web.json_response({
        "regime": regime,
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