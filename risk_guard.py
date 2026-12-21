"""당일 손실 한도 상태. 재시작해도 그날의 차단이 유지되도록 파일에 저장한다."""

import json
import logging
import os
from typing import Dict

from utils import atomic_write

logger = logging.getLogger("StockReporter")


class DailyLossGuard:
    def __init__(self, state_file: str):
        self.state_file = state_file

    def _load(self, today: str) -> Dict:
        fresh = {"date": today, "realized_usd": 0.0, "reference_usd": 0.0, "halted": False}
        if not os.path.exists(self.state_file):
            return fresh
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {**fresh, **data} if data.get("date") == today else fresh
        except Exception as e:
            # 손실 기록을 읽을 수 없으면 신규 매수를 막는 쪽으로 처리한다.
            logger.error(f"Failed to read {self.state_file}, blocking new entries today: {e}")
            return {**fresh, "halted": True}

    def loss_pct(self, today: str, open_pnl_usd: float = 0.0, reference_usd: float = 0.0) -> float:
        """오늘의 실현+평가 손익(%). 손실이면 음수."""
        state = self._load(today)
        reference = max(float(state["reference_usd"]), reference_usd)
        if reference <= 0:
            return 0.0
        return (float(state["realized_usd"]) + open_pnl_usd) / reference * 100.0

    def add_realized(self, today: str, pnl_usd: float, reference_usd: float) -> None:
        state = self._load(today)
        state["realized_usd"] += pnl_usd
        state["reference_usd"] = max(float(state["reference_usd"]), reference_usd)
        atomic_write(self.state_file, state)

    def halt(self, today: str) -> None:
        state = self._load(today)
        state["halted"] = True
        atomic_write(self.state_file, state)

    def is_halted(self, today: str, limit_pct: float) -> bool:
        return bool(self._load(today)["halted"]) or self.loss_pct(today) <= -limit_pct
