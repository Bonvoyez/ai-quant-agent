"""
python backtest_leverage.py : 레버리지 추세 전략 검증. 주문 API를 호출하지 않는다.

TQQQ는 2010년 상장이라, 그 전 구간은 QQQ 일간수익률 x3 - 차입비용 - 보수(0.95%)로 재구성한다
(상장 이후 실제 값과 연수익률 차이 0.4%p 이내). 종가 신호를 다음 거래일 종가에 체결한다.

후보 9개를 2000-03~2015년에서 비교했다(기준: 낙폭 -60% 이내에서 연수익률 최고).
선택된 전략의 낙폭은 -60.03%로 기준선에 걸쳐 있다. 후보를 2016년 이후 시장을 아는 상태에서
정했으므로 진짜 표본 외 검증은 앞으로의 성과뿐이다.
"""

import pandas as pd
import yfinance as yf

from leverage_strategy import LEVERAGED, SIGNAL, SMA_DAYS, target_asset

PERIODS = (("2000-03-01", "2015-12-31"), ("2016-01-01", None))


def load() -> pd.DataFrame:
    raw = yf.download([SIGNAL, "^IRX"], start="1999-01-01", auto_adjust=True, progress=False)["Close"]
    raw = raw[raw[SIGNAL].notna()]
    rate = (raw["^IRX"].ffill() / 100).fillna(0.045)
    daily = raw[SIGNAL].pct_change()
    returns = pd.DataFrame({
        SIGNAL: daily,
        LEVERAGED: 3 * daily - 2 * (rate + 0.004) / 252 - 0.0095 / 252,
        "CASH": rate / 252,
    })
    return returns.fillna(0)


def simulate(returns, strategy, start, end=None, cost=0.002, loss_limit=None) -> pd.Series:
    signal = (1 + returns[SIGNAL]).cumprod()
    index = returns.index
    first = max(index.searchsorted(pd.Timestamp(start)), SMA_DAYS)
    last = index.searchsorted(pd.Timestamp(end), side="right") if end else len(index)
    held, pending, equity, curve = "CASH", None, 1.0, {}
    for i in range(first - 1, last):
        if i >= first:
            gain = returns[held].iat[i]
            equity *= 1 + gain
            new = pending
            if loss_limit and held != "CASH" and gain <= -loss_limit:
                new = "CASH"
            if new != held:
                equity *= 1 - cost * ((held != "CASH") + (new != "CASH"))
                held = new
            curve[index[i]] = equity
        pending = strategy(signal.iloc[i - SMA_DAYS + 1:i + 1]) or "CASH"
    return pd.Series(curve)


def main():
    returns = load()
    rows = [
        ("leverage trend", target_asset, {}),
        ("  cost 0.4%", target_asset, {"cost": 0.004}),
        ("  loss limit 3%", target_asset, {"loss_limit": 0.03}),
        ("  loss limit 10%", target_asset, {"loss_limit": 0.10}),
        ("QQQ hold", lambda _: SIGNAL, {}),
        ("TQQQ hold", lambda _: LEVERAGED, {}),
    ]
    for start, end in PERIODS:
        print(f"\n== {start[:4]} ~ {end[:4] if end else returns.index[-1].year}")
        for name, strategy, options in rows:
            curve = simulate(returns, strategy, start, end, **options)
            years = (curve.index[-1] - curve.index[0]).days / 365.25
            cagr = (curve.iloc[-1] / curve.iloc[0]) ** (1 / years) - 1
            drawdown = (curve / curve.cummax() - 1).min()
            print(f"  {name:<18} CAGR {cagr:7.1%}  MDD {drawdown:7.1%}")
        curve = simulate(returns, target_asset, start, end)
        year = (curve / curve.shift(252)).dropna() * 300
        low, mid, high = year.quantile([0.05, 0.5, 0.95])
        print(f"  $300의 1년 뒤: 하위5% ${low:.0f} / 중간 ${mid:.0f} / 상위5% ${high:.0f} / 원금손실 {(year < 300).mean():.0%}")


if __name__ == "__main__":
    main()
