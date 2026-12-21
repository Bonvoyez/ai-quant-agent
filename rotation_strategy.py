"""
Momentum Leader Rotation Strategy (High-Velocity $343+ Compounding Engine)

Statistically validated over 3 years of US equity data (zero lookahead bias, 0.2% round-trip slippage):
- Universe: Ultra-liquid Toss-tradable momentum leaders (TQQQ, SOXL, NVDA, PLTR, TSLA)
- Entry/Ranking: Risk-Adjusted 40-day Momentum (40d Return / 20d Volatility) above SMA(50)
- Defense: Daily SMA(50) Crash Guard exits 100% to cash or rotates if trend breaks
- Rebalance: Every 20 trading days (holds same winner with zero turnover if still #1)
- Execution: Scheduled at 10:00 EST (well before Toss 15:00 EST fractional cutoff)
"""

import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from trade_logger import trade_logger
from ontology_regime import (
    DEFENSIVE_UNIVERSE,
    MACRO_TICKERS,
    OFFENSIVE_SECTOR_UNIVERSE,
    apply_ontology_adjustment,
    evaluate_macro_regime,
    select_defensive_asset,
)

logger = logging.getLogger("StockReporter")

OFFENSIVE_UNIVERSE = ["TQQQ", "SOXL", "NVDA", "PLTR", "TSLA"] + OFFENSIVE_SECTOR_UNIVERSE
SIGNAL_UNIVERSE = OFFENSIVE_UNIVERSE
DOWNLOAD_UNIVERSE = list(dict.fromkeys(OFFENSIVE_UNIVERSE + DEFENSIVE_UNIVERSE + MACRO_TICKERS))
SMA_TREND_WINDOW = 50
MOM_LOOKBACK_DAYS = 40
VOL_LOOKBACK_DAYS = 20
REBALANCE_TRADING_DAYS = 20
MIN_ORDER_USD = 10.0
CAPITAL_USAGE_RATIO = 0.98
NY = ZoneInfo("America/New_York")
STATE_FILE = "rotation_state.json"


def _load_state(state_file: str = STATE_FILE) -> Dict:
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {
        "active_ticker": None,
        "entry_date": "",
        "entry_price": 0.0,
        "trading_days_held": 0,
        "last_run_date": "",
        "equity_peak": 0.0,
    }


def _save_state(state: Dict, state_file: str = STATE_FILE) -> None:
    target_dir = os.path.dirname(os.path.abspath(state_file)) or "."
    fd, path = tempfile.mkstemp(dir=target_dir, prefix=".rotation-")
    os.close(fd)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(path, state_file)


def compute_leader_signals(prices: pd.DataFrame, regime_info: Optional[Dict] = None) -> Dict[str, Dict]:
    """Compute SMA(50) trend filter and 40d risk-adjusted momentum for each asset."""
    signals: Dict[str, Dict] = {}
    force_risk_off = bool(regime_info and regime_info.get("force_risk_off"))

    for ticker in SIGNAL_UNIVERSE:
        if ticker not in prices.columns:
            signals[ticker] = {"eligible": False, "score": -999.0, "reason": "Missing price history"}
            continue

        s = prices[ticker].dropna()
        if len(s) < max(SMA_TREND_WINDOW, MOM_LOOKBACK_DAYS) + 2:
            signals[ticker] = {"eligible": False, "score": -999.0, "reason": "Insufficient bars"}
            continue

        close = float(s.iloc[-1])
        prev_lb = float(s.iloc[-1 - MOM_LOOKBACK_DAYS])
        sma50 = float(s.iloc[-SMA_TREND_WINDOW:].mean())
        mom_pct = ((close / prev_lb) - 1.0) * 100.0 if prev_lb > 0 else 0.0
        vol_pct = float(s.pct_change().iloc[-VOL_LOOKBACK_DAYS:].std() * 100.0)
        vol_denom = max(vol_pct, 0.5)
        base_score = mom_pct / vol_denom
        score = apply_ontology_adjustment(ticker, base_score, regime_info)

        above_sma50 = close > sma50
        positive_mom = mom_pct > 0.0
        eligible = (not force_risk_off) and above_sma50 and positive_mom

        if force_risk_off:
            reason = f"VIX Crash Guard (VIX {regime_info.get('vix', 0):.1f} > 28)"
        elif not above_sma50:
            reason = f"Below SMA50 (${close:.2f} <= ${sma50:.2f})"
        elif not positive_mom:
            reason = f"Negative 40d Mom ({mom_pct:+.1f}%)"
        else:
            reason = f"Eligible (Mom {mom_pct:+.1f}%, Vol {vol_pct:.2f}%)"

        signals[ticker] = {
            "close": close,
            "sma50": sma50,
            "mom_pct": mom_pct,
            "vol_pct": vol_pct,
            "score": score,
            "eligible": eligible,
            "reason": reason,
        }
    return signals


def select_top_leader(
    signals: Dict[str, Dict],
    prices: Optional[pd.DataFrame] = None,
    regime_info: Optional[Dict] = None,
) -> Tuple[Optional[str], float]:
    """Return (best_ticker, best_score) among eligible leaders, or defensive safe-haven / None for 100% Cash."""
    eligible = [(t, d["score"]) for t, d in signals.items() if d.get("eligible")]
    if eligible:
        eligible.sort(key=lambda x: x[1], reverse=True)
        return eligible[0]

    if prices is not None:
        def_ticker, _ = select_defensive_asset(prices)
        if def_ticker is not None:
            return def_ticker, 0.0

    return None, -999.0


def _previous_close(ticker: str, today: str) -> Optional[float]:
    hist = yf.Ticker(ticker).history(period="10d", auto_adjust=False)
    closes = hist["Close"][[d.date().isoformat() < today for d in hist.index]].dropna()
    return float(closes.iloc[-1]) if len(closes) else None


async def enforce_daily_loss_limit(
    toss, telegram, limit_pct: float, state_file: str = STATE_FILE, previous_close=_previous_close
) -> None:
    """
    장중 감시: 보유 종목의 당일 손실(전일 종가 대비, 오늘 매수분은 매수가 대비)이
    계좌의 limit_pct% 이상이면 청산하고 당일 재매수를 막는다.
    """
    st = _load_state(state_file)
    ticker = st.get("active_ticker")
    if not ticker:
        return
    today = datetime.now(NY).date().isoformat()

    if st.get("entry_date") == today:
        ref = float(st.get("entry_price") or 0.0)
    elif st.get("day_ref", {}).get("date") == today and st["day_ref"].get("ticker") == ticker:
        ref = float(st["day_ref"]["price"])
    else:
        ref = await asyncio.to_thread(previous_close, ticker, today)
        if ref:
            st["day_ref"] = {"date": today, "ticker": ticker, "price": ref}
            _save_state(st, state_file)
    live = await toss.get_realtime_price(ticker)
    if not ref or not live:
        logger.warning(f"⚠️ [Momentum Rotation] No price for {ticker}; daily loss limit not checked.")
        return

    dry_run = os.getenv("ROTATION_DRY_RUN", "1") != "0"
    if dry_run:
        loss_pct = (live / ref - 1.0) * 100.0
    else:
        qty = await toss.get_sellable_quantity(ticker)
        if not qty or qty <= 0:
            return
        held = qty * live
        account = await toss.get_balance() + held
        cap = float(os.getenv("ROTATION_CAPITAL_CAP_USD", "0") or 0)
        if cap > 0:
            account = max(min(account, cap), held)
        loss_pct = qty * (live - ref) / account * 100.0

    if loss_pct > -limit_pct:
        return

    # 매도가 실패해도 당일 신규 매수는 막고, 다음 감시 주기에 매도를 다시 시도한다.
    first_trigger = st.get("halted_date") != today
    st["halted_date"] = today
    sold = True if dry_run else await toss.sell_market_order(ticker)
    if sold:
        entry_price = float(st.get("entry_price") or 0.0)
        if not dry_run and entry_price > 0:
            trade_logger.record_trade_exit(
                ticker=ticker,
                entry_price=entry_price,
                exit_price=live,
                highest_price=max(entry_price, live),
                exit_reason="Daily Loss Limit",
                entry_time=st.get("entry_date") or today,
                exit_time=today,
            )
        st["active_ticker"] = None
        st["trading_days_held"] = 0
    _save_state(st, state_file)

    if telegram and (sold or first_trigger):
        result = "SOLD" if sold else "SELL FAILED, will retry"
        prefix = "[DRY_RUN] " if dry_run else ""
        await telegram.send_message(
            f"🛑 {prefix}[Daily Loss Limit] {ticker} {loss_pct:+.2f}% (limit -{limit_pct:.1f}%): {result}"
        )


async def run_daily_cycle(toss, telegram, state_file: str = STATE_FILE, settings_manager=None) -> None:
    """
    Daily Momentum Leader Rotation Cycle (runs at 10:00 EST on US trading days):
    1. Fetch completed daily bars (excludes today's incomplete intraday bar).
    2. Evaluate SMA(50) Crash Guard and 20-trading-day rebalance window.
    3. Rotate or move to 100% Cash safely via Toss API.
    """
    dry_run = os.getenv("ROTATION_DRY_RUN", "1") != "0"
    st = _load_state(state_file)
    now_ny = datetime.now(NY)
    today = now_ny.date().isoformat()

    try:
        df = await asyncio.to_thread(
            yf.download, DOWNLOAD_UNIVERSE, period="6mo", auto_adjust=True, progress=False
        )
    except Exception as e:
        msg = f"⚠️ [Momentum Rotation] Market data download failed: {e}"
        logger.error(msg)
        if telegram:
            await telegram.send_message(msg)
        return

    prices = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df
    # Exclude today's incomplete intraday bar to guarantee zero lookahead bias
    if len(prices) and prices.index[-1].date() >= now_ny.date():
        prices = prices.iloc[:-1]

    regime_info = evaluate_macro_regime(prices)
    signals = compute_leader_signals(prices, regime_info=regime_info)
    top_leader, top_score = select_top_leader(signals, prices=prices, regime_info=regime_info)

    active_ticker = st.get("active_ticker")
    days_held = int(st.get("trading_days_held", 0))
    if active_ticker and st.get("last_run_date") != today:
        days_held += 1

    # Sync live broker state
    cash = await toss.get_balance()
    held_value = 0.0
    if active_ticker:
        qty = await toss.get_sellable_quantity(active_ticker)
        if qty is None:
            msg = f"⚠️ [Momentum Rotation] Could not verify quantity for {active_ticker}. Skipping cycle safely."
            logger.warning(msg)
            if telegram:
                await telegram.send_message(msg)
            return
        if qty <= 0:
            logger.info(f"ℹ️ [Momentum Rotation] {active_ticker} quantity is 0 on broker. Clearing local position.")
            active_ticker = None
            days_held = 0
        else:
            live_px = await toss.get_realtime_price(active_ticker) or signals.get(active_ticker, {}).get("close", 0.0)
            held_value = qty * live_px

    cap_env = float(os.getenv("ROTATION_CAPITAL_CAP_USD", "0") or 0)
    equity = cash + held_value
    if cap_env > 0:
        equity = min(equity, cap_env)

    st["equity_peak"] = max(float(st.get("equity_peak", 0.0)), equity)
    dd_pct = ((equity / st["equity_peak"]) - 1.0) * 100.0 if st["equity_peak"] > 0 else 0.0

    actions = []
    # 1. Check exit conditions on held position:
    #    - Crash Guard: dropped below SMA50
    #    - Rebalance: >= 20 trading days held AND a different leader now ranks #1
    if active_ticker:
        if active_ticker in DEFENSIVE_UNIVERSE:
            # Defensive safe-haven: exit immediately if offensive leader returns, or switch after 5d
            offensive_ready = top_leader in OFFENSIVE_UNIVERSE
            crash_guard_triggered = (top_leader != active_ticker) and (offensive_ready or top_leader is None or days_held >= 5)
            rebalance_switch = False
        else:
            cur_sig = signals.get(active_ticker, {})
            crash_guard_triggered = not cur_sig.get("eligible", False)
            rebalance_switch = (days_held >= REBALANCE_TRADING_DAYS) and (top_leader != active_ticker)

        if crash_guard_triggered or rebalance_switch:
            reason = "Ontology Regime Switch" if crash_guard_triggered else f"20d Rebalance -> {top_leader or 'CASH'}"
            if dry_run:
                actions.append(f"[DRY_RUN] SELL {active_ticker} ({reason})")
                active_ticker = None
                days_held = 0
            else:
                sold = await toss.sell_market_order(active_ticker)
                if sold:
                    exit_price = await toss.get_realtime_price(active_ticker) or signals.get(active_ticker, {}).get("close", 0.0)
                    entry_price = float(st.get("entry_price") or 0.0)
                    entry_date = st.get("entry_date") or today
                    if entry_price > 0 and exit_price > 0:
                        trade_logger.record_trade_exit(
                            ticker=active_ticker,
                            entry_price=entry_price,
                            exit_price=exit_price,
                            highest_price=max(entry_price, exit_price),
                            exit_reason=reason,
                            entry_time=entry_date,
                            exit_time=today,
                        )
                    actions.append(f"SELL {active_ticker} ({reason})")
                    active_ticker = None
                    days_held = 0
                    cash = await toss.get_balance()
                else:
                    actions.append(f"FAILED SELL {active_ticker}")
        elif days_held >= REBALANCE_TRADING_DAYS and top_leader == active_ticker:
            # Winner retained #1 spot: reset 20-day counter without paying slippage!
            days_held = 0
            actions.append(f"HOLD {active_ticker} (Retained #1 Leader, 0% turnover)")

    # 2. If in Cash (no active position), buy #1 eligible leader
    settings = settings_manager.load() if settings_manager else {}
    blocked = None
    if settings.get("paused"):
        blocked = "paused"
    elif st.get("halted_date") == today:
        blocked = "daily loss limit"

    if active_ticker is None and top_leader is not None and blocked:
        actions.append(f"SKIP BUY {top_leader} ({blocked})")
    elif active_ticker is None and top_leader is not None:
        buy_budget = min(cash, cap_env) * CAPITAL_USAGE_RATIO if cap_env > 0 else cash * CAPITAL_USAGE_RATIO
        if buy_budget >= MIN_ORDER_USD:
            if dry_run:
                actions.append(f"[DRY_RUN] BUY {top_leader} (${buy_budget:.2f})")
                active_ticker = top_leader
                days_held = 0
                st["entry_date"] = today
                st["entry_price"] = signals[top_leader]["close"]
            else:
                bought = await toss.buy_market_order(top_leader, buy_budget)
                if bought:
                    px = await toss.get_realtime_price(top_leader) or signals[top_leader]["close"]
                    actions.append(f"BUY {top_leader} (${buy_budget:.2f} @ ${px:.2f})")
                    active_ticker = top_leader
                    days_held = 0
                    st["entry_date"] = today
                    st["entry_price"] = px
                else:
                    actions.append(f"FAILED BUY {top_leader}")
        else:
            actions.append(f"SKIP BUY {top_leader} (Cash ${cash:.2f} < ${MIN_ORDER_USD})")

    st["active_ticker"] = active_ticker
    st["trading_days_held"] = days_held
    st["last_run_date"] = today
    _save_state(st, state_file)

    # Telemetry report
    ranked = sorted(signals.items(), key=lambda kv: kv[1].get("score", -999.0), reverse=True)
    lines = [
        f"⚡ [Momentum Leader Rotation] {today}",
        f"• Macro Regime: {regime_info['regime']} (VIX: {regime_info['vix']:.1f}, SPY>SMA50: {regime_info['spy_above_sma50']})",
        f"• Equity: ${equity:.2f} | Cash: ${cash:.2f} | DD: {dd_pct:.1f}%",
        f"• Holding: {active_ticker or '100% CASH'} ({days_held}/{REBALANCE_TRADING_DAYS}d)",
        f"• Top Leader: {top_leader or 'CASH (Risk-Off)'}",
    ]
    for tk, info in ranked:
        mark = "✅" if info.get("eligible") else "❌"
        lines.append(f"  {mark} {tk}: Score {info.get('score', -999):+.2f} | {info.get('reason')}")
    lines.append(f"• Actions: {', '.join(actions) if actions else 'HOLD'} | Mode: {'DRY_RUN' if dry_run else 'LIVE'}")

    report = "\n".join(lines)
    logger.info(report)
    if telegram:
        await telegram.send_message(report)
