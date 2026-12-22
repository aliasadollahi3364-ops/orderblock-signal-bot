import math

import pytest

from app.demo import DemoAccount
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.smart_many_ifvg_scanner import (
    ATR_PERIOD, METHOD, SL_MULTIPLIER, TF_MS, TIMEFRAME,
    TP_MULTIPLIERS, RangeState, SymbolState, TrendTargetsSmartRangeScanner,
    _atr, _dmi,
)


def bars(count=280):
    result = []
    price = 100.0
    for i in range(count):
        # Deterministic rising candles with a mild cyclical component.
        drift = 0.12 + (0.08 if i % 9 < 5 else -0.03)
        open_price = price
        close = price + drift
        high = max(open_price, close) + 0.25
        low = min(open_price, close) - 0.20
        result.append(Candle(i * TF_MS, open_price, high, low, close, 1000 + (i % 7) * 100))
        price = close
    return result


def test_botkeep_engine_is_fixed_to_confirmed_15m():
    scanner = TrendTargetsSmartRangeScanner(market_data=object(), timeframe="15m")
    assert scanner.timeframe == TIMEFRAME == "15m"
    with pytest.raises(ValueError):
        TrendTargetsSmartRangeScanner(market_data=object(), timeframe="5m")


def test_uploaded_pine_defaults_are_used_without_legacy_ifvg_parameters():
    assert METHOD == "TT_SMART_RANGE"
    assert SL_MULTIPLIER == 5.0
    assert TP_MULTIPLIERS == (0.5, 1.0, 1.5)
    assert ATR_PERIOD == 14


def test_atr_and_dmi_warm_up_and_return_finite_values():
    history = bars()
    atr = _atr(history, 14)
    plus, minus, adx = _dmi(history, 14)
    assert math.isfinite(atr[-1]) and atr[-1] > 0
    assert math.isfinite(plus[-1])
    assert math.isfinite(minus[-1])
    assert math.isfinite(adx[-1])


def test_indicator_bundle_matches_required_pine_series():
    scanner = TrendTargetsSmartRangeScanner(market_data=object())
    history = bars()
    values = scanner._indicators(history)
    assert set(values) == {
        "baseline", "range_atr", "atr", "ema", "volume_avg",
        "di_plus", "di_minus", "adx",
    }
    assert math.isfinite(values["baseline"][-1])
    assert math.isfinite(values["adx"][-1])


def test_signal_targets_are_half_r_one_r_and_one_point_five_r():
    scanner = TrendTargetsSmartRangeScanner(market_data=object())
    candle = Candle(0, 100, 101, 99, 100, 100)
    signal = {
        "direction": 1, "entry": 100.0, "stop": 90.0,
        "tp1": 105.0, "tp2": 110.0, "tp3": 115.0,
        "source": "TREND TARGETS PRO",
    }
    sent = []
    scanner.notify_signal = sent.append
    scanner._emit_signal("BTC/USDT", signal, "2026-12-22T00:00:00+00:00", True)
    assert sent[-1]["tp1"] == 105.0
    assert sent[-1]["tp2"] == 110.0
    assert sent[-1]["tp3"] == 115.0
    assert sent[-1]["source"] == "TREND TARGETS PRO"


def test_range_state_tracks_breakout_confirmation_fields():
    state = RangeState(active=True, top=105.0, bottom=95.0)
    assert state.active is True
    assert state.top == 105.0
    assert state.bottom == 95.0


def test_tp1_and_tp2_are_notifications_only_and_sl_is_not_moved(monkeypatch):
    account = DemoAccount(fee_rate=0)
    position = account.open_position(
        "BTC/USDT", __import__("app.demo", fromlist=["Side"]).Side.LONG,
        100.0, 90.0, risk_percent=1.0, risk_reward=1.5,
        method=METHOD, signal_sources=(METHOD,),
        tp1_fraction=0.01, tp2_fraction=0.01,
    )
    position.tp1, position.tp2, position.tp3 = 105.0, 110.0, 115.0
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    notices = []
    scanner = TrendTargetsSmartRangeScanner(market_data=object(), notify=notices.append)

    scanner._manage_position("BTC/USDT", Candle(1, 100, 106, 99, 105, 100), "1")
    assert position.tp1_done is True
    assert position.stop == 90.0
    assert position.quantity_remaining == pytest.approx(position.quantity_initial)

    scanner._manage_position("BTC/USDT", Candle(2, 106, 111, 105, 110, 100), "2")
    assert position.tp2_done is True
    assert position.stop == 90.0
    assert position.quantity_remaining == pytest.approx(position.quantity_initial)

    scanner._manage_position("BTC/USDT", Candle(3, 111, 116, 110, 115, 100), "3")
    assert position.closed is True
    assert position.tp3_done is True
    assert position.quantity_remaining == pytest.approx(0.0)
    assert any("TP1" in x for x in notices)
    assert any("TP2" in x for x in notices)
