from types import SimpleNamespace

import pytest

from app.demo import Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.trend_ifvg_scanner import (
    FVG, SymbolState, TrendIFVGUnifiedScanner, _indicators,
    FVG_GAP_ATR, FVG_BODY, FVG_RANGE_ATR, FVG_BREAK_ATR,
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
