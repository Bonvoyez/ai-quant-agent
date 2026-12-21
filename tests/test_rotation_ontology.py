import numpy as np
import pandas as pd

from ontology_regime import evaluate_macro_regime
from rotation_strategy import compute_leader_signals, select_top_leader


def _make_prices(n: int = 60, vix_val: float = 18.0, tnx_start: float = 4.0, tnx_end: float = 4.0, bear_all: bool = False):
    dates = pd.date_range("2026-01-01", periods=n, freq="B")
    up = np.linspace(100.0, 140.0, n)
    down = np.linspace(140.0, 90.0, n)
    data = {
        "TQQQ": down if bear_all else up,
        "SOXL": down if bear_all else up * 0.9,
        "NVDA": down if bear_all else up * 1.1,
        "PLTR": down if bear_all else up * 0.8,
        "TSLA": down if bear_all else up * 0.85,
        "SMH":  down if bear_all else up * 0.95,
        "XLE":  down if bear_all else np.linspace(100.0, 125.0, n),
        "XLF":  down if bear_all else np.linspace(100.0, 125.0, n),
        "XLI":  down if bear_all else np.linspace(100.0, 120.0, n),
        "GLD":  down if bear_all else np.linspace(100.0, 118.0, n),
        "SHY":  down if bear_all else np.linspace(100.0, 103.0, n),
        "^VIX": np.full(n, vix_val),
        "^TNX": np.linspace(tnx_start, tnx_end, n),
        "SPY":  down if bear_all else up,
    }
    return pd.DataFrame(data, index=dates)


def test_vix_crash_guard_rotates_to_defensive():
    prices = _make_prices(vix_val=32.0)
    regime = evaluate_macro_regime(prices)
    assert regime["regime"] == "VIX_CRASH_GUARD"
    assert regime["force_risk_off"] is True

    signals = compute_leader_signals(prices, regime_info=regime)
    assert all(not d["eligible"] for d in signals.values())

    top, _ = select_top_leader(signals, prices=prices, regime_info=regime)
    assert top == "GLD"


def test_rate_rising_ontology_adjustment():
    prices = _make_prices(vix_val=18.0, tnx_start=4.0, tnx_end=5.0)
    regime = evaluate_macro_regime(prices)
    assert regime["regime"] == "RATE_RISING"
    assert regime["rate_rising"] is True

    base_signals = compute_leader_signals(prices)
    adj_signals = compute_leader_signals(prices, regime_info=regime)
    assert adj_signals["XLE"]["score"] > base_signals["XLE"]["score"]
    assert adj_signals["XLF"]["score"] > base_signals["XLF"]["score"]
    assert adj_signals["TQQQ"]["score"] < base_signals["TQQQ"]["score"]


def test_all_bear_returns_cash():
    prices = _make_prices(vix_val=22.0, bear_all=True)
    regime = evaluate_macro_regime(prices)
    signals = compute_leader_signals(prices, regime_info=regime)
    top, _ = select_top_leader(signals, prices=prices, regime_info=regime)
    assert top is None


def test_backward_compatible_single_arg_calls():
    prices = _make_prices(vix_val=18.0)
    signals = compute_leader_signals(prices)
    top, score = select_top_leader(signals)
    assert top is not None
    assert score > 0
