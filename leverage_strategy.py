"""
레버리지 추세 전략 (strategy_mode = "leverage"). 한 번에 한 종목만 보유한다.

추세는 150·200·250일 평균의 투표로 정한다(2개 이상 위면 상승). 한 숫자를 골라 쓰면
과거에 우연히 잘 맞은 값에 기대게 되기 때문이다.

- 상승이고 21일 연환산 변동성 25% 미만: TQQQ (나스닥 3배)
- 상승이지만 변동성 25% 이상: QQQ
- 그 외: 현금

큰 손실이 가능한 전략이다. 검증 결과와 한계는 `python backtest_leverage.py`로 확인한다.
"""

import asyncio
import logging
import os
from datetime import datetime
from typing import Optional

import pandas as pd
import yfinance as yf

from rotation_strategy import (
    CAPITAL_USAGE_RATIO,
    MIN_ORDER_USD,
    NY,
    STATE_FILE,
    _load_state,
    _save_state,
)

logger = logging.getLogger("StockReporter")

SIGNAL = "QQQ"
LEVERAGED = "TQQQ"
SMA_WINDOWS = (150, 200, 250)
SMA_DAYS = max(SMA_WINDOWS)  # 신호에 필요한 최소 일봉 수
VOL_DAYS = 21
VOL_CAP = 0.25


def target_asset(closes: pd.Series) -> Optional[str]:
    """완결된 QQQ 일봉 종가를 받아 보유할 종목을 돌려준다. None은 현금."""
    closes = closes.dropna()
    if len(closes) < SMA_DAYS:
        raise ValueError(f"Need {SMA_DAYS} bars, got {len(closes)}")
    votes = sum(closes.iloc[-1] > closes.iloc[-days:].mean() for days in SMA_WINDOWS)
    if votes < 2:
        return None
    volatility = closes.iloc[-VOL_DAYS:].pct_change().std() * 252 ** 0.5
    return LEVERAGED if volatility < VOL_CAP else SIGNAL


def _download() -> pd.Series:
    closes = yf.download([SIGNAL], period="2y", auto_adjust=True, progress=False)["Close"][SIGNAL].dropna()
    today = datetime.now(NY).date()
    closes = closes[closes.index.date < today]
    if not len(closes) or (today - closes.index[-1].date()).days > 7:
        raise ValueError("QQQ data is stale")
    return closes


async def run_daily_cycle(toss, telegram, state_file: str = STATE_FILE, settings_manager=None,
                          download=_download) -> None:
    async def notify(message: str) -> None:
        logger.info(message)
        if telegram:
            await telegram.send_message(message)

    try:
        target = target_asset(await asyncio.to_thread(download))
    except Exception as e:
        await notify(f"⚠️ [Leverage Trend] No signal, holding as is: {e}")
        return

    dry_run = os.getenv("ROTATION_DRY_RUN", "1") != "0"
    today = datetime.now(NY).date().isoformat()
    state = _load_state(state_file)
    held = state.get("active_ticker")
    actions = []

    if held and not dry_run:
        quantity = await toss.get_sellable_quantity(held)
        if quantity is None:
            await notify(f"⚠️ [Leverage Trend] Could not verify quantity of {held}. No orders.")
            return
        if quantity <= 0:
            held = None

    if held and held != target:
        if dry_run or await toss.sell_market_order(held):
            actions.append(f"SELL {held}")
            held = None
        else:
            actions.append(f"FAILED SELL {held}")

    if held is None and target:
        settings = settings_manager.load() if settings_manager else {}
        if settings.get("paused") or state.get("halted_date") == today:
            actions.append(f"SKIP BUY {target} ({'paused' if settings.get('paused') else 'daily loss limit'})")
        else:
            cap = float(os.getenv("ROTATION_CAPITAL_CAP_USD", "0") or 0)
            cash = await toss.get_balance()
            if dry_run and cash < MIN_ORDER_USD:
                cash = cap or 300.0
            budget = (min(cash, cap) if cap > 0 else cash) * CAPITAL_USAGE_RATIO
            price = await toss.get_realtime_price(target)
            if budget < MIN_ORDER_USD or not price:
                actions.append(f"SKIP BUY {target} (cash ${cash:.2f}, price {price})")
            elif dry_run or await toss.buy_market_order(target, budget):
                held = target
                state["entry_date"] = today
                state["entry_price"] = price
                actions.append(f"BUY {target} (${budget:.2f})")
            else:
                actions.append(f"FAILED BUY {target}")

    state["active_ticker"] = held
    state["trading_days_held"] = 0
    state["last_run_date"] = today
    _save_state(state, state_file)
    await notify(
        f"⚡ [Leverage Trend] {today} | target {target or 'CASH'} | holding {held or 'CASH'} | "
        f"{', '.join(actions) or 'HOLD'} | {'DRY_RUN' if dry_run else 'LIVE'}"
    )
