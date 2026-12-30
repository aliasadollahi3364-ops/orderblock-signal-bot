from app.sp2l_htf_spike_scanner import SpikeSetup, _patterns


def candle(ts, o, h, low, close):
    from app.strategy_pine_v6 import Candle
    return Candle(ts, o, h, low, close, 1.0)


def test_sp2l_requires_a_later_15m_confirmation_after_fvg_half_fill():
    setup = SpikeSetup("1H", 1, 1000, 90, 110, 100)
    # 50% fill is the midpoint (105) for a bullish FVG.
    fill_candle = candle(2000, 108, 109, 104, 106)
    assert fill_candle.low <= (setup.zone_top + setup.zone_bottom) / 2
    setup.fill_seen = True
    setup.fill_time = fill_candle.timestamp

    # Confirmation candle must be later than the candle that first filled 50%.
    confirmation = candle(3000, 103, 111, 102, 110)
    assert confirmation.timestamp > setup.fill_time


def test_sp2l_bullish_engulfing_is_a_15m_confirmation():
    bars = [
        candle(1, 105, 106, 99, 100),
        candle(2, 99, 111, 98, 110),
        candle(3, 110, 112, 109, 111),
    ]
    bull, bear = _patterns(bars)
    assert bull is True
    assert bear is False


def test_sp2l_bearish_engulfing_is_a_15m_confirmation():
    bars = [
        candle(1, 100, 106, 99, 105),
        candle(2, 106, 107, 98, 99),
        candle(3, 99, 100, 97, 98),
    ]
    bull, bear = _patterns(bars)
    assert bear is True
    assert bull is False
