"""
backtest_max.py: 최대 수익을 목표로 한 3배 레버리지 전략 비교.

실행 전에 고정한 선택 규칙
- 선택은 2000~2015년(설계 구간)만 본다. 2016년 이후는 채점에만 쓴다.
- 점수 = 자기 자신과 파라미터가 한 칸 다른 이웃들의 설계 구간 CAGR 평균 (한 점만 튀는 조합 배제).
- 설계 구간 최대 낙폭이 -85%보다 나쁜 조합은 제외.
- 신호는 종가, 체결은 다음 거래일 종가. 매매 비용은 편도 0.2%.
3배 ETF 수익률은 기초지수에서 합성한다(상장 전 기간 포함).
"""
import itertools

import numpy as np
import pandas as pd
import yfinance as yf

UNDERLYING = {"TQQQ": "QQQ", "SOXL": "^SOX", "UPRO": "SPY", "TECL": "XLK"}
DESIGN = ("2000-03-01", "2015-12-31")
HOLDOUT = ("2016-01-01", None)
COST = 0.002


def load():
    tickers = list(UNDERLYING.values()) + ["^IRX"]
    px = yf.download(tickers, start="1998-01-01", auto_adjust=True, progress=False)["Close"]
    px = px.dropna(subset=["QQQ"]).ffill()
    rf = px["^IRX"].fillna(0) / 100
    under = px[[UNDERLYING[k] for k in UNDERLYING]].set_axis(list(UNDERLYING), axis=1)
    drag = (2 * (rf + 0.004) + 0.0095) / 252
    lev = under.pct_change().mul(3).sub(drag, axis=0).fillna(0)
    return under, lev


def simulate(weights, lev, lag=1, cost=COST):
    """weights[t] = t일 종가에 알 수 있는 목표 비중. lag일 뒤 종가에 체결해 그다음 날부터 수익."""
    held = weights.shift(lag + 1).fillna(0)
    turnover = held.diff().abs().sum(axis=1).fillna(0)
    return (held * lev).sum(axis=1) - turnover * cost


def stats(r):
    eq = (1 + r).cumprod()
    years = len(r) / 252
    return eq.iloc[-1] ** (1 / years) - 1, (eq / eq.cummax() - 1).min()


def hold_weights(under, asset):
    w = pd.DataFrame(0.0, index=under.index, columns=under.columns)
    w[asset] = 1.0
    return w


def trend_weights(under, asset, sma, volcap):
    s = under[asset]
    on = s > s.rolling(sma).mean()
    if volcap:
        on &= s.pct_change().rolling(21).std() * np.sqrt(252) < volcap
    w = pd.DataFrame(0.0, index=under.index, columns=under.columns)
    w[asset] = on.astype(float)
    return w


def rotation_weights(under, look, sma, every, top):
    mom = under.pct_change(look)
    score = mom.where((under > under.rolling(sma).mean()) & (mom > 0))
    picks = (score.rank(axis=1, ascending=False) <= top).astype(float) / top
    keep = np.arange(len(picks)) % every == 0
    w = picks.where(pd.Series(keep, index=picks.index), axis=0).ffill().fillna(0)
    # 보유 종목이 추세선 아래로 내려가면 다음 정기 교체를 기다리지 않고 판다.
    return w.where(under > under.rolling(sma).mean(), 0.0)


FAMILIES = {
    "trend": (trend_weights, {
        "asset": list(UNDERLYING),
        "sma": [50, 100, 150, 200, 250],
        "volcap": [None, 0.25, 0.35, 0.50],
    }, ["sma", "volcap"]),
    "rotation": (rotation_weights, {
        "look": [21, 42, 63, 126, 252],
        "sma": [50, 100, 150, 200],
        "every": [5, 10, 21],
        "top": [1, 2],
    }, ["look", "sma", "every"]),
}


def cut(r, period):
    return r.loc[period[0]:period[1]]


def run():
    under, lev = load()
    rows = []
    for family, (fn, grid, ordered) in FAMILIES.items():
        keys = list(grid)
        results = {}
        for combo in itertools.product(*grid.values()):
            params = dict(zip(keys, combo))
            r = simulate(fn(under, **params), lev)
            results[combo] = (params, r, *stats(cut(r, DESIGN)))
        for combo, (params, r, cagr, mdd) in results.items():
            near = [cagr]
            for name in ordered:
                i = keys.index(name)
                pos = grid[name].index(combo[i])
                for j in (pos - 1, pos + 1):
                    if 0 <= j < len(grid[name]):
                        near.append(results[combo[:i] + (grid[name][j],) + combo[i + 1:]][2])
            h_cagr, h_mdd = stats(cut(r, HOLDOUT))
            rows.append({"family": family, "params": params, "score": np.mean(near),
                         "design_cagr": cagr, "design_mdd": mdd,
                         "hold_cagr": h_cagr, "hold_mdd": h_mdd, "ret": r})
    return under, lev, pd.DataFrame(rows)


def one_year(r, start=300.0):
    """2016년 이후 임의의 1년 동안 start달러를 넣었을 때의 결과 분포."""
    eq = (1 + cut(r, HOLDOUT)).cumprod()
    out = (eq.shift(-252) / eq).dropna() * start
    return {"p5": out.quantile(0.05), "median": out.median(), "p95": out.quantile(0.95),
            "P(loss)": (out < start).mean(), "P(half)": (out < start / 2).mean()}


if __name__ == "__main__":
    under, lev, table = run()
    pd.set_option("display.width", 200)
    fmt = lambda t: t.drop(columns="ret").to_string(index=False, float_format=lambda v: f"{v:.3f}")

    print("== 단순 보유")
    for a in UNDERLYING:
        r = simulate(hold_weights(under, a), lev)
        print(a, "design %.3f/%.3f" % stats(cut(r, DESIGN)), "holdout %.3f/%.3f" % stats(cut(r, HOLDOUT)))

    ok = table[table.design_mdd > -0.85].sort_values("score", ascending=False)
    print("\n== 설계 점수 상위 8 (선택은 1위)")
    print(fmt(ok.head(8)))
    for fam, g in table.groupby("family"):
        print(f"\n{fam}: {len(g)}개, holdout CAGR 중앙값 {g.hold_cagr.median():.3f}, "
              f"범위 {g.hold_cagr.min():.3f}~{g.hold_cagr.max():.3f}")

    best = ok.iloc[0]
    fn = FAMILIES[best.family][0]
    w = fn(under, **best.params)
    print("\n== 선택:", best.family, best.params)
    for lag, cost in [(1, COST), (0, COST), (2, COST), (1, 0.005), (1, 0.01)]:
        r = simulate(w, lev, lag, cost)
        print(f"lag={lag} cost={cost}: full %.3f/%.3f" % stats(cut(r, (DESIGN[0], None))),
              "holdout %.3f/%.3f" % stats(cut(r, HOLDOUT)))
    print("$300 1년:", {k: round(float(v), 3) for k, v in one_year(best.ret).items()})
    print("연도별:", ((1 + best.ret.loc["2000":]).groupby(best.ret.loc["2000":].index.year).prod() - 1).round(2).to_dict())
    print("현재 신호:", w.iloc[-1][w.iloc[-1] > 0].to_dict() or "CASH", under.index[-1].date())
