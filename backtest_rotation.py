"""
독립 백테스트: python backtest_rotation.py. 주문 API를 호출하지 않는다.

방법: 종가 신호를 다음 거래일 종가에 체결, 거래금액당 비용 부과, 리밸런싱 시작일 4가지를 평균.
2006~2015년에서 후보 7개 중 하나를 골랐고(SPY보다 낙폭이 작은 것 중 Sharpe 최고),
2016년 이후는 선택 뒤에 확인했다. 후보와 자산 목록은 2016년 이후 시장을 아는 상태에서 정했으므로
완전한 표본 외 검증은 FORWARD_START 이후뿐이다.
"""

import numpy as np
import pandas as pd
import yfinance as yf

from trend_basket import CASH_ASSET, FORWARD_START, REBALANCE_DAYS, RISK_ASSETS, target_weights

OFFSETS = (0, 5, 10, 15)


def simulate(prices, strategy, start, end=None, cost=0.002, offset=0) -> pd.Series:
    """자산 곡선을 돌려준다. strategy(과거 가격) -> 목표 비중."""
    index = prices.index
    first = max(index.searchsorted(pd.Timestamp(start)), 260)
    last = index.searchsorted(pd.Timestamp(end), side="right") if end else len(index)
    returns = prices.pct_change()
    weights, pending, equity, curve = {}, None, 1.0, {}
    for i in range(first - 1, last):
        if i >= first:
            grown = {t: w * (1 + returns[t].iat[i]) for t, w in weights.items()}
            total = sum(grown.values()) + 1 - sum(weights.values())
            weights = {t: v / total for t, v in grown.items()}
            equity *= total
            if pending is not None:
                traded = sum(abs(pending.get(t, 0) - weights.get(t, 0)) for t in set(pending) | set(weights))
                equity *= 1 - traded * cost
                weights, pending = pending, None
            curve[index[i]] = equity
        if i == first - 1 or (i - (first - 1) - offset) % REBALANCE_DAYS == 0:
            pending = strategy(prices.iloc[i - 259:i + 1])
    return pd.Series(curve, dtype=float)


def metrics(curve: pd.Series, cash_returns: pd.Series) -> dict:
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    daily = curve.pct_change().dropna()
    excess = daily - cash_returns.reindex(daily.index)
    return {
        "cagr": (curve.iloc[-1] ** (1 / years) - 1) * 100,
        "mdd": (curve / curve.cummax() - 1).min() * 100,
        "sharpe": excess.mean() / excess.std() * np.sqrt(252),
    }


def main():
    tickers = list(RISK_ASSETS) + [CASH_ASSET]
    prices = yf.download(tickers, start="2004-11-18", auto_adjust=True, progress=False)["Close"].dropna()
    # 진행 중인 당일 봉은 제외한다.
    prices = prices[prices.index.date < pd.Timestamp.now(tz="America/New_York").date()]
    cash = prices[CASH_ASSET].pct_change()
    rows = [
        ("trend basket 0.2%", target_weights, 0.002),
        ("trend basket 0.4%", target_weights, 0.004),
        ("SPY hold", lambda _: {"SPY": 1.0}, 0.002),
        ("60/40 SPY/IEF", lambda _: {"SPY": 0.6, "IEF": 0.4}, 0.002),
    ]
    for start, end in (("2006-01-01", "2015-12-31"), ("2016-01-01", None)):
        print(f"\n== {start[:4]} ~ {end[:4] if end else prices.index[-1].year}  (Sharpe: 현금 수익 초과분 기준)")
        for name, strategy, cost in rows:
            runs = [metrics(simulate(prices, strategy, start, end, cost, o), cash) for o in OFFSETS]
            avg = pd.DataFrame(runs).mean()
            print(f"  {name:<20} CAGR {avg.cagr:5.1f}%  MDD {avg.mdd:6.1f}%  Sharpe {avg.sharpe:.2f}")

    forward = prices[prices.index > FORWARD_START]
    print(f"\n== 고정 이후({FORWARD_START}~) 거래일 {len(forward)}일")
    if len(forward) > REBALANCE_DAYS:
        for name, strategy, cost in rows:
            curve = simulate(prices, strategy, FORWARD_START, cost=cost)
            print(f"  {name:<20} 누적 {(curve.iloc[-1] - 1) * 100:+.1f}%")
    weights = target_weights(prices)
    print("\n마지막 종가 기준 목표 비중:", {t: f"{w:.0%}" for t, w in weights.items()})


if __name__ == "__main__":
    main()
