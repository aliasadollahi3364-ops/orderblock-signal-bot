from types import SimpleNamespace

import pytest

from app.demo import DemoAccount, Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.smart_many_ifvg_scanner import (
    FVG, SymbolState, SmartManyIFVGScanner, TradeState,
    FILTERS, METHOD, SL_ATR_MULT, TP_R,
)


def test_scanner_is_fixed_to_confirmed_15m():
    scanner = SmartManyIFVGScanner(market_data=object(), timeframe="15m")
    assert scanner.timeframe == "15m"
    with pytest.raises(ValueError):
        SmartManyIFVGScanner(market_data=object(), timeframe="5m")


def test_uploaded_pine_balanced_filter_defaults_are_preserved():
    scanner = SmartManyIFVGScanner(market_data=object())
    assert scanner.filter_mode == "Balanced"
    assert scanner._thresholds() == (0.25, 0.50, 0.60, 0.05)
    assert FILTERS["Loose"] == (0.15, 0.40, 0.40, 0.00)
    assert FILTERS["Strict"] == (0.40, 0.60, 0.85, 0.10)
    assert SL_ATR_MULT == 1.5
    assert TP_R == (1.0, 2.0, 3.0)


def test_ifvg_bullish_inversion_uses_broken_boundary_as_default_entry():
    bars = [
        Candle(0, 100, 110, 90, 100, 100),
        Candle(900_000, 100, 110, 90, 100, 100),
        Candle(1_800_000, 104, 106, 103, 105.5, 100),
    ]
    state = SymbolState(bars=bars)
    state.hidden.append(FVG(
        top=105, bottom=103, direction=-1, age=2,
        gap_atr=0.5, body_ratio=0.6, range_atr=0.8,
    ))
    scanner = SmartManyIFVGScanner(market_data=object())
    signal = scanner._ifvg_step(state, bars[-1], 2, 2.0)
    assert signal["direction"] == 1
    assert signal["source"] == "SMART MANY IFVG"
    assert signal["entry"] == 105
    assert signal["stop"] == pytest.approx(102.0)


def test_ifvg_bearish_inversion_uses_lower_broken_boundary():
    bars = [
        Candle(0, 100, 110, 90, 100, 100),
        Candle(900_000, 100, 110, 90, 100, 100),
        Candle(1_800_000, 102, 103, 100, 102.5, 100),
    ]
    state = SymbolState(bars=bars)
    state.hidden.append(FVG(
        top=105, bottom=103, direction=1, age=2,
        gap_atr=0.5, body_ratio=0.6, range_atr=0.8,
    ))
    scanner = SmartManyIFVGScanner(market_data=object())
    signal = scanner._ifvg_step(state, bars[-1], 2, 2.0)
    assert signal["direction"] == -1
    assert signal["entry"] == 103
    assert signal["stop"] == pytest.approx(106.0)


def test_entry_model_and_line_price_modes_match_pine_inputs():
    candle = Candle(0, 104, 106, 103, 105.5, 100)
    state = SymbolState(bars=[candle])
    state.hidden.append(FVG(105, 103, -1, 0, 0.5, 0.6, 0.8))
    scanner = SmartManyIFVGScanner(
        market_data=object(), entry_mode="Confirmation Close"
    )
    signal = scanner._ifvg_step(state, candle, 0, 2.0)
    assert signal["entry"] == 105.5

    state2 = SymbolState(bars=[candle])
    state2.hidden.append(FVG(105, 103, -1, 0, 0.5, 0.6, 0.8))
    midpoint = SmartManyIFVGScanner(market_data=object(), line_price_mode="Midpoint")
    signal2 = midpoint._ifvg_step(state2, candle, 0, 2.0)
    assert signal2["entry"] == 104.0


def test_filter_rejects_low_quality_and_off_mode_accepts_it():
    candle = Candle(0, 104, 106, 103, 105.5, 100)
    fvg = FVG(105, 103, -1, 0, 0.10, 0.20, 0.30)

    balanced_state = SymbolState(bars=[candle], hidden=[fvg])
    balanced = SmartManyIFVGScanner(market_data=object(), filter_mode="Balanced")
    assert balanced._ifvg_step(balanced_state, candle, 0, 2.0) is None
    assert balanced_state.filtered_ifvg == 1
    assert balanced_state.hidden == []

    off_state = SymbolState(
        bars=[candle],
        hidden=[FVG(105, 103, -1, 0, 0.10, 0.20, 0.30)],
    )
    off = SmartManyIFVGScanner(market_data=object(), filter_mode="Off")
    signal = off._ifvg_step(off_state, candle, 0, 2.0)
    assert signal is not None


def test_hidden_fvg_age_expires_after_configured_max_age():
    state = SymbolState(hidden=[FVG(105, 103, -1, 60, 0.5, 0.6, 0.8)])
    scanner = SmartManyIFVGScanner(market_data=object())
    candle = Candle(0, 100, 101, 99, 100.5, 10)
    scanner._ifvg_step(state, candle, 0, 2.0)
    assert state.hidden == []


def test_open_scales_position_to_available_demo_margin(monkeypatch):
    account = DemoAccount(
        initial_balance=100.0, margin_per_trade=5.0, leverage=5.0, fee_rate=0.0005
    )
    account.balance = 2.0
    account.positions["reserved-margin"] = SimpleNamespace(
        symbol="RESERVED/USDT", closed=False, margin_allocated=1.9
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    sent = []
    scanner = SmartManyIFVGScanner(market_data=object(), notify_signal=sent.append)

    opened = scanner._open_demo(
        "BCH/USDT:USDT",
        {"direction": -1, "entry": 183.21, "stop": 185.13086, "source": "SMART MANY IFVG"},
        "2026-12-20T21:45:00+00:00",
    )

    assert opened is True
    position = account.get_open_position("BCH/USDT:USDT", METHOD)
    assert position is not None
    full_size_margin = (2.0 * 0.01 / abs(183.21 - 185.13086)) * 183.21 / 5.0
    assert position.margin_allocated < full_size_margin
    assert account.margin_used <= account.balance + 1e-9
    assert position.quantity_initial > 0
    assert position.stop == pytest.approx(185.13086)
    assert position.tp1 == pytest.approx(181.28914)
    assert position.tp2 == pytest.approx(179.36828)
    assert position.tp3 == pytest.approx(177.44742)
    assert sent[-1]["demo_registered"] is True


def test_open_rejects_when_no_free_demo_margin(monkeypatch):
    account = DemoAccount(initial_balance=100.0, leverage=5.0, fee_rate=0.0005)
    account.balance = 0.0
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    sent = []
    scanner = SmartManyIFVGScanner(market_data=object(), notify_signal=sent.append)

    opened = scanner._open_demo(
        "BCH/USDT:USDT",
        {"direction": -1, "entry": 183.21, "stop": 185.13086, "source": "SMART MANY IFVG"},
        "2026-12-20T21:45:00+00:00",
    )
    assert opened is False
    assert account.get_open_position("BCH/USDT:USDT", METHOD) is None
    assert sent[-1]["demo_registered"] is False


def test_three_stage_tp_and_trailing_stop_are_preserved(monkeypatch):
    account = DemoAccount(fee_rate=0)
    position = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 98.0,
        risk_percent=1.0, risk_reward=3.0,
        method=METHOD, signal_sources=(METHOD,),
        tp1_fraction=1 / 3, tp2_fraction=1 / 3,
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    scanner = SmartManyIFVGScanner(market_data=object())
    state = SymbolState(trade=TradeState(1, 100.0, 98.0, 102.0, 104.0, 106.0, "IFVG", "0"))

    scanner._manage_trade("BTC/USDT", state, Candle(1, 101, 102.1, 101, 102, 1), "1")
    assert position.quantity_remaining == pytest.approx(position.quantity_initial * 2 / 3)
    assert position.stop == pytest.approx(100.0)
    assert state.trade.tp1_hit is True
    assert runtime.closed_trade_events[-1]["type"] == "TP1_PARTIAL"

    scanner._manage_trade("BTC/USDT", state, Candle(2, 103, 104.1, 102.5, 104, 1), "2")
    assert position.quantity_remaining == pytest.approx(position.quantity_initial / 3)
    assert position.stop == pytest.approx(102.0)
    assert state.trade.tp2_hit is True
    assert runtime.closed_trade_events[-1]["type"] == "TP2_PARTIAL"

    scanner._manage_trade("BTC/USDT", state, Candle(3, 105, 106.1, 104.1, 106, 1), "3")
    assert position.closed is True
    assert position.quantity_remaining == pytest.approx(0.0)
    assert position.tp3_done is True
    assert state.trade is None


def test_stop_wins_if_stop_and_target_are_touched_same_candle(monkeypatch):
    account = DemoAccount(fee_rate=0)
    position = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 98.0,
        risk_percent=1.0, risk_reward=3.0,
        method=METHOD, signal_sources=(METHOD,),
        tp1_fraction=1 / 3, tp2_fraction=1 / 3,
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    scanner = SmartManyIFVGScanner(market_data=object())
    state = SymbolState(trade=TradeState(1, 100.0, 98.0, 102.0, 104.0, 106.0, "IFVG", "0"))

    scanner._manage_trade("BTC/USDT", state, Candle(1, 100, 102.1, 97.9, 101, 1), "1")
    assert position.closed is True
    assert state.trade is None
    assert runtime.closed_trade_events[-1]["exit_type"] == "SL"
