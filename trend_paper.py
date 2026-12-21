"""
추세 바스켓 모의 매매. 주문 API를 호출하지 않고 가상 장부만 갱신한다.

backtest_rotation.py와 같은 규칙을 쓴다: 완결된 종가로 신호를 만들고 다음 거래일 종가에 체결,
21거래일마다 조정, 거래금액의 0.2%를 비용으로 뺀다. 같은 일봉은 두 번 처리하지 않는다.

`python trend_paper.py`는 현재 장부를 보여주고, `--run`을 붙이면 데몬 없이 장부만 한 번 갱신한다.
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from typing import Dict, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from trend_basket import CASH_ASSET, REBALANCE_DAYS, RISK_ASSETS, target_weights
from utils import atomic_write

logger = logging.getLogger("StockReporter")
NY = ZoneInfo("America/New_York")
STATE_FILE = "trend_paper_state.json"
COST = 0.002


def _download() -> pd.DataFrame:
    tickers = list(RISK_ASSETS) + [CASH_ASSET]
    prices = yf.download(tickers, period="2y", auto_adjust=True, progress=False)["Close"].dropna()
    return prices[prices.index.date < datetime.now(NY).date()]


def _load(state_file: str) -> Optional[Dict]:
    """파일이 없으면 None. 손상된 파일은 새 장부로 덮어쓰지 않도록 예외를 그대로 올린다."""
    if not os.path.exists(state_file):
        return None
    with open(state_file, "r", encoding="utf-8") as f:
        return json.load(f)


def advance(state: Optional[Dict], prices: pd.DataFrame, capital: float) -> tuple:
    """장부를 마지막 일봉까지 갱신한다. (새 상태, 알림 문구 목록)을 돌려준다."""
    bar = prices.index[-1].date().isoformat()
    notes = []
    if state is None:
        state = {"start_bar": bar, "start_equity": capital, "cash": capital, "values": {},
                 "last_bar": bar, "bars_since_signal": 0, "pending": target_weights(prices), "history": []}
        notes.append(f"모의 매매 시작: 가상 자금 ${capital:.2f}, 다음 거래일 종가에 첫 체결")
    elif bar <= state["last_bar"]:
        return state, notes
    else:
        previous = pd.Timestamp(state["last_bar"])
        new_bars = int((prices.index > previous).sum())
        for ticker in state["values"]:
            state["values"][ticker] *= float(prices[ticker].iat[-1] / prices[ticker].loc[previous])
        equity = state["cash"] + sum(state["values"].values())
        if state["pending"] is not None:
            target = state["pending"]
            traded = sum(abs(target.get(t, 0.0) * equity - state["values"].get(t, 0.0))
                         for t in set(target) | set(state["values"]))
            equity -= traded * COST
            state["values"] = {t: w * equity for t, w in target.items()}
            state["cash"] = equity - sum(state["values"].values())
            state["pending"] = None
            notes.append("가상 체결: " + _describe(target))
        state["last_bar"] = bar
        state["bars_since_signal"] += new_bars
        if state["bars_since_signal"] >= REBALANCE_DAYS:
            state["pending"] = target_weights(prices)
            state["bars_since_signal"] = 0
            notes.append("새 신호(다음 거래일 종가 체결): " + _describe(state["pending"]))

    equity = state["cash"] + sum(state["values"].values())
    state["history"].append({"date": bar, "equity": round(equity, 4)})
    return state, notes


def _describe(weights: Dict[str, float]) -> str:
    return ", ".join(f"{ticker} {weight:.0%}" for ticker, weight in weights.items())


def summary(state: Dict) -> str:
    equity = state["cash"] + sum(state["values"].values())
    change = (equity / state["start_equity"] - 1) * 100
    held = {t: v / equity for t, v in state["values"].items()}
    return (f"가상 평가액 ${equity:.2f} ({change:+.2f}%, {state['start_bar']}부터) | "
            f"보유: {_describe(held) if held else '체결 대기'}")


async def run_paper_cycle(telegram=None, state_file: str = STATE_FILE, download=_download) -> None:
    prices = await asyncio.to_thread(download)
    capital = float(os.getenv("ROTATION_CAPITAL_CAP_USD", "0") or 0) or 300.0
    state, notes = advance(_load(state_file), prices, capital)
    atomic_write(state_file, state)
    if notes:
        message = "\n".join(["🧪 [추세 바스켓 · 모의 매매, 주문 없음]", *notes, summary(state)])
        logger.info(message)
        if telegram:
            await telegram.send_message(message)


if __name__ == "__main__":
    if "--run" in sys.argv:
        asyncio.run(run_paper_cycle())
    saved = _load(STATE_FILE)
    print(summary(saved) if saved else "아직 모의 매매 기록이 없습니다.")
