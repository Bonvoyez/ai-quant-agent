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
    app.router.add_get("/dashboard", handle_dashboard)
    app.router.add_get("/backtest", handle_backtest)
    app.router.add_get("/", handle_dashboard)
    app.router.add_get("/health", handle_health)
    return app