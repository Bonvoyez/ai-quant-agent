"""
추세 바스켓 (후보 전략, 주문 미연결).

SPY, QQQ, IEF, GLD 중 200일 이동평균 위에 있는 자산만 보유하고, 비중은 최근 변동성의 역수에
비례한다. 평균 아래인 자산의 몫은 SHY(단기국채)에 둔다. 21거래일마다 조정한다.
검증 결과와 한계는 `python backtest_rotation.py`로 확인한다.

파라미터는 FORWARD_START 시점에 고정했다. 바꾸면 그 이후 성과는 검증 자료로 쓸 수 없다.
"""

from typing import Dict

import pandas as pd

RISK_ASSETS = ("SPY", "QQQ", "IEF", "GLD")
CASH_ASSET = "SHY"
SMA_DAYS = 200
VOL_DAYS = 63
REBALANCE_DAYS = 21
FORWARD_START = "2026-12-21"


def target_weights(prices: pd.DataFrame) -> Dict[str, float]:
    """완결된 일봉 종가만 받아 목표 비중(합계 1.0)을 돌려준다."""
    history = prices[list(RISK_ASSETS)].dropna()
    if len(history) < SMA_DAYS:
        raise ValueError(f"Need {SMA_DAYS} bars, got {len(history)}")
    inverse_vol = 1.0 / history.iloc[-(VOL_DAYS + 1):].pct_change().std()
    shares = inverse_vol / inverse_vol.sum()
    above = history.iloc[-1] > history.iloc[-SMA_DAYS:].mean()
    weights: Dict[str, float] = {}
    for ticker in RISK_ASSETS:
        key = ticker if above[ticker] else CASH_ASSET
        weights[key] = weights.get(key, 0.0) + float(shares[ticker])
    return weights
