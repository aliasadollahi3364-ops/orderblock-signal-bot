from __future__ import annotations

import pytest

from app.demo import DemoAccount, Side
from app.ifvg_scanner import (
    IFVGSniperScanner,
    HiddenFVG,
    _candles_from_ohlcv,
)
from app.runtime import runtime
from app.strategy_pine_v6 import Candle


class EmptyMarket:
    def fetch_ohlcv(self, symbol, timeframe, limit):
        return []


def test_ifvg_scanner_is_fixed_to_confirmed_15m():
    with pytest.raises(ValueError, match="fixed to 15m"):
        IFVGSniperScanner(EmptyMarket(), timeframe="5m")


def test_balanced_filter_requires_gap_body_and_range_quality():
    assert IFVGSniperScanner._quality_pass(
        HiddenFVG(101, 100, -1, 0, 0.25, 0.50, 0.60)
    )
    assert not IFVGSniperScanner._quality_pass(
        HiddenFVG(101, 100, -1, 0, 0.24, 0.90, 1.00)
    )
    assert not IFVGSniperScanner._quality_pass(
        HiddenFVG(101, 100, -1, 0, 0.50, 0.49, 1.00)
    )
    assert not IFVGSniperScanner._quality_pass(
        HiddenFVG(101, 100, -1, 0, 0.50, 0.90, 0.59)
    )


def test_bearish_fvg_inverts_to_bullish_ifvg_on_closed_candle():
    scanner = IFVGSniperScanner(EmptyMarket())
    bars = [
        Candle(i * 900_000, 100, 101, 99, 100, 10)
        for i in range(14)
    ]
    bars.extend([
        Candle(14 * 900_000, 100, 101, 99, 100, 10),
        Candle(15 * 900_000, 100, 101, 99, 100, 10),
        # Bearish FVG: current high (98) is below the low two bars back (99).
        Candle(16 * 900_000, 98, 98, 96, 96, 10),
    ])

    previous_close = None
    for candle in bars:
        scanner._advance("BTC/USDT", candle, previous_close, allow_entry=False)
        previous_close = candle.close

    inversion = Candle(17 * 900_000, 99, 101, 98, 100, 10)
    signal, atr = scanner._advance(
        "BTC/USDT", inversion, previous_close, allow_entry=True
    )

    assert signal is not None
    assert signal["side"] == "BUY"
    assert signal["entry"] == pytest.approx(99)
    assert atr is not None and atr > 0
    assert signal["stop"] == pytest.approx(99 - atr * 1.5)


def test_open_ifvg_demo_position_keeps_three_legacy_targets_and_40_30_30(monkeypatch):
    account = DemoAccount(initial_balance=10_000, fee_rate=0)
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    monkeypatch.setattr(runtime, "signal_count", 0)
    messages = []
    scanner = IFVGSniperScanner(EmptyMarket(), notify=messages.append)

    scanner._open_signal(
        "BTC/USDT",
        {"side": "BUY", "entry": 100.0, "stop": 98.0, "risk": 2.0},
        Candle(0, 99, 101, 98, 100, 10),
    )

    position = account.positions_for_symbol("BTC/USDT", open_only=True)[0]
    assert position.method == "IFVG_SNIPER"
    assert position.signal_sources == ("IFVG",)
    assert position.tp1 == pytest.approx(102.0)
    assert position.tp2 == pytest.approx(104.0)
    assert position.tp3 == pytest.approx(110.0)
    assert position.tp1_fraction == pytest.approx(0.40)
    assert position.tp2_fraction == pytest.approx(0.30)
    assert "TP3 (5R)" in messages[0]
    assert "معاملات واقعی خاموش" in messages[0]


def test_ohlcv_parser_sorts_out_duplicate_timestamps():
    candles = _candles_from_ohlcv([
        [900_000, 100, 102, 99, 101, 10],
        [0, 99, 101, 98, 100, 9],
        [900_000, 100, 103, 99, 102, 11],
    ])
    assert [item.timestamp for item in candles] == [900_000]
    assert candles[0].close == 101
