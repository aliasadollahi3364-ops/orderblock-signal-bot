from types import SimpleNamespace

import pytest

from app.demo import DemoAccount, Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.trend_ifvg_scanner import (
    FVG, SymbolState, TrendIFVGUnifiedScanner, _indicators,
    FVG_GAP_ATR, FVG_BODY, FVG_RANGE_ATR, FVG_BREAK_ATR, TradeState,
)


def make_bars(count=260):
    bars = []
    price = 100.0
    for i in range(count):
        previous = price
        price += 0.08
        bars.append(Candle(
            timestamp=i * 900_000,
            open=previous,
            high=price + 0.25,
            low=previous - 0.20,
            close=price,
            volume=1_000 + i,
        ))
    return bars


def test_botkeep_scanner_is_fixed_to_confirmed_15m():
    scanner = TrendIFVGUnifiedScanner(market_data=object(), timeframe="15m")
    assert scanner.timeframe == "15m"
    with pytest.raises(ValueError):
        TrendIFVGUnifiedScanner(market_data=object(), timeframe="5m")


def test_uploaded_pine_balanced_ifvg_thresholds_are_preserved():
    assert FVG_GAP_ATR == 0.25
    assert FVG_BODY == 0.50
    assert FVG_RANGE_ATR == 0.60
    assert FVG_BREAK_ATR == 0.05


def test_indicator_series_match_input_length():
    bars = make_bars()
    values = _indicators(bars)
    for key in ("atr", "range_atr", "tl", "ema", "volavg", "di_plus", "di_minus", "adx"):
        assert len(values[key]) == len(bars)


def test_ifvg_trade_direction_uses_line_position_vs_three_colour_baseline():
    scanner = TrendIFVGUnifiedScanner(market_data=object())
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
    signal = scanner._ifvg_step(state, bars[-1], 2, 2.0, 104.0, False, False)
    assert signal is not None
    assert signal["source"] == "IFVG"
    assert signal["direction"] == 1
    assert signal["entry"] == 105

    state2 = SymbolState(bars=bars)
    state2.hidden.append(FVG(
        top=105, bottom=103, direction=-1, age=2,
        gap_atr=0.5, body_ratio=0.6, range_atr=0.8,
    ))
    signal2 = scanner._ifvg_step(state2, bars[-1], 2, 2.0, 106.0, False, False)
    assert signal2 is not None
    assert signal2["direction"] == -1




def test_unified_open_scales_position_to_available_demo_margin(monkeypatch):
    account = DemoAccount(
        initial_balance=100.0, margin_per_trade=5.0, leverage=5.0, fee_rate=0.0005
    )
    # The 1% risk-sized BCH position would need more margin than is free.
    account.balance = 2.0
    account.positions["reserved-margin"] = SimpleNamespace(
        closed=False, margin_allocated=1.9
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    sent = []
    scanner = TrendIFVGUnifiedScanner(market_data=object(), notify_signal=sent.append)

    opened = scanner._open_demo(
        "BCH/USDT:USDT",
        {"direction": -1, "entry": 183.21, "stop": 185.13086, "source": "IFVG"},
        "2026-12-20T21:45:00+00:00",
    )

    assert opened is True
    position = account.get_open_position("BCH/USDT:USDT", "TT_IFVG_UNIFIED")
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


def test_unified_open_still_rejects_when_no_free_demo_margin(monkeypatch):
    account = DemoAccount(initial_balance=100.0, leverage=5.0, fee_rate=0.0005)
    account.balance = 0.0
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    sent = []
    scanner = TrendIFVGUnifiedScanner(market_data=object(), notify_signal=sent.append)

    opened = scanner._open_demo(
        "BCH/USDT:USDT",
        {"direction": -1, "entry": 183.21, "stop": 185.13086, "source": "IFVG"},
        "2026-12-20T21:45:00+00:00",
    )

    assert opened is False
    assert account.get_open_position("BCH/USDT:USDT", "TT_IFVG_UNIFIED") is None
    assert sent[-1]["demo_registered"] is False


def test_unified_engine_closes_one_third_at_each_target_and_trails_stop(monkeypatch):
    account = DemoAccount(fee_rate=0)
    position = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 98.0,
        risk_percent=1.0, risk_reward=3.0,
        method="TT_IFVG_UNIFIED", signal_sources=("TT_IFVG_UNIFIED",),
        tp1_fraction=1 / 3, tp2_fraction=1 / 3,
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    scanner = TrendIFVGUnifiedScanner(market_data=object())
    state = SymbolState(trade=TradeState(
        1, 100.0, 98.0, 102.0, 104.0, 106.0, "TREND TARGETS", "0"
    ))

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


def test_unified_engine_closes_remaining_quantity_at_moved_stop(monkeypatch):
    account = DemoAccount(fee_rate=0)
    position = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 98.0,
        risk_percent=1.0, risk_reward=3.0,
        method="TT_IFVG_UNIFIED", signal_sources=("TT_IFVG_UNIFIED",),
        tp1_fraction=1 / 3, tp2_fraction=1 / 3,
    )
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    scanner = TrendIFVGUnifiedScanner(market_data=object())
    state = SymbolState(trade=TradeState(
        1, 100.0, 98.0, 102.0, 104.0, 106.0, "IFVG", "0"
    ))

    scanner._manage_trade("BTC/USDT", state, Candle(1, 101, 102.1, 101, 102, 1), "1")
    assert position.stop == pytest.approx(100.0)
    scanner._manage_trade("BTC/USDT", state, Candle(2, 100, 101, 99.9, 100.5, 1), "2")
    assert position.closed is True
    assert position.quantity_remaining == pytest.approx(0.0)
    assert state.trade is None
    assert runtime.closed_trade_events[-1]["exit_type"] == "BREAK_EVEN_STOP"
