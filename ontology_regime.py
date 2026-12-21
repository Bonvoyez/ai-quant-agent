"""Macro & Sector Ontology Regime Engine for Momentum Leader Rotation."""

from typing import Any, Dict, Optional, Tuple
import pandas as pd

OFFENSIVE_SECTOR_UNIVERSE = ["SMH", "XLE", "XLF", "XLI"]
DEFENSIVE_UNIVERSE = ["GLD", "SGOV", "SHY"]
MACRO_TICKERS = ["^VIX", "^TNX", "SPY"]

ASSET_ONTOLOGY: Dict[str, Dict[str, Any]] = {
    "TQQQ": {"style": "high_beta_growth", "rate_sensitivity": -0.15},
    "SOXL": {"style": "high_beta_growth", "rate_sensitivity": -0.15},
    "NVDA": {"style": "ai_growth", "rate_sensitivity": -0.10},
    "PLTR": {"style": "ai_growth", "rate_sensitivity": -0.10},
    "TSLA": {"style": "cyclical_growth", "rate_sensitivity": -0.10},
    "SMH":  {"style": "sector_semi", "rate_sensitivity": -0.05},
    "XLE":  {"style": "inflation_hedge", "rate_sensitivity": +0.15},
    "XLF":  {"style": "rate_beneficiary", "rate_sensitivity": +0.15},
    "XLI":  {"style": "industrial_cycle", "rate_sensitivity": +0.05},
    "GLD":  {"style": "safe_haven_gold", "rate_sensitivity": 0.0},
    "SGOV": {"style": "ultra_short_treasury", "rate_sensitivity": 0.0},
    "SHY":  {"style": "cash_equivalent", "rate_sensitivity": 0.0},
}


def evaluate_macro_regime(prices: pd.DataFrame) -> Dict[str, Any]:
    """Evaluate VIX crash guard, 10Y yield rate-rising regime, and SPY SMA50 trend."""
    vix = 20.0
    tnx_change_20d = 0.0
    spy_above_sma50 = True
    force_risk_off = False
    rate_rising = False

    if prices is not None and not prices.empty:
        if "^VIX" in prices.columns:
            s_vix = prices["^VIX"].dropna()
            if len(s_vix) >= 1:
                vix = float(s_vix.iloc[-1])
                if vix > 28.0:
                    force_risk_off = True

        if "^TNX" in prices.columns:
            s_tnx = prices["^TNX"].dropna()
            if len(s_tnx) >= 21:
                tnx_change_20d = float(s_tnx.iloc[-1] - s_tnx.iloc[-21])
                if tnx_change_20d >= 0.30:
                    rate_rising = True

        if "SPY" in prices.columns:
            s_spy = prices["SPY"].dropna()
            if len(s_spy) >= 50:
                spy_above_sma50 = float(s_spy.iloc[-1]) > float(s_spy.iloc[-50:].mean())

    if force_risk_off:
        regime = "VIX_CRASH_GUARD"
    elif rate_rising:
        regime = "RATE_RISING"
    else:
        regime = "RISK_ON"

    return {
        "regime": regime,
        "vix": vix,
        "tnx_change_20d": tnx_change_20d,
        "spy_above_sma50": spy_above_sma50,
        "force_risk_off": force_risk_off,
        "rate_rising": rate_rising,
    }


def apply_ontology_adjustment(ticker: str, base_score: float, regime_info: Optional[Dict[str, Any]]) -> float:
    """Adjust momentum score using sector/macro ontology sensitivity."""
    if not regime_info:
        return base_score
    if regime_info.get("rate_rising") and base_score > 0:
        sens = float(ASSET_ONTOLOGY.get(ticker, {}).get("rate_sensitivity", 0.0))
        return float(base_score * (1.0 + sens))
    return base_score


def select_defensive_asset(prices: pd.DataFrame) -> Tuple[Optional[str], str]:
    """Select strongest defensive safe-haven (GLD or SHY) above SMA50 with positive 20d momentum."""
    if prices is None or prices.empty:
        return None, "100% CASH (No defensive price data)"

    best_ticker: Optional[str] = None
    best_mom = -999.0

    for ticker in DEFENSIVE_UNIVERSE:
        if ticker not in prices.columns:
            continue
        s = prices[ticker].dropna()
        if len(s) < 50:
            continue
        close = float(s.iloc[-1])
        sma50 = float(s.iloc[-50:].mean())
        prev_20 = float(s.iloc[-21])
        if prev_20 <= 0:
            continue
        mom_20d = ((close / prev_20) - 1.0) * 100.0
        if close > sma50 and mom_20d > 0.0 and mom_20d > best_mom:
            best_mom = mom_20d
            best_ticker = ticker

    if best_ticker is not None:
        return best_ticker, f"Defensive Safe-Haven ({best_mom:+.1f}%)"
    return None, "100% CASH (All defensive below SMA50)"
