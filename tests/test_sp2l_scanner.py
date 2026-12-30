from app.sp2l_htf_spike_scanner import SpikeSetup, TP3_R, _patterns, _update_fvg_confirmation


def candle(ts, o, h, low, close):
    from app.strategy_pine_v6 import Candle
    return Candle(ts, o, h, low, close, 1.0)


def test_sp2l_requires_a_later_15m_confirmation_after_fvg_half_fill():
    setup = SpikeSetup("1H", 1, 1000, 90, 110, 100)
    # First candle reaches the 50% midpoint. Even with a pattern, it cannot signal.
    fill_candle = candle(2000, 108, 109, 104, 106)
    assert _update_fvg_confirmation(setup, fill_candle, bullish=True, bearish=False) is False
    assert setup.fill_seen is True
    assert setup.fill_time == fill_candle.timestamp

    # A later 15m candle may confirm; a candle before the midpoint fill may not.
    confirmation = candle(3000, 106, 111, 106, 110)
    assert _update_fvg_confirmation(setup, confirmation, bullish=True, bearish=False) is True


def test_sp2l_does_not_confirm_before_half_fill():
    setup = SpikeSetup("1H", 1, 1000, 90, 110, 100)
    untouched = candle(2000, 108, 109, 106, 108)
    assert _update_fvg_confirmation(setup, untouched, bullish=True, bearish=False) is False
    assert setup.fill_seen is False


def test_sp2l_tp3_matches_ifvg_five_risk_reward():
    assert TP3_R == 5.0


def test_sp2l_bullish_engulfing_is_a_15m_confirmation():
    bars = [
        candle(1, 105, 107, 104, 106),
        candle(2, 106, 107, 99, 100),
        candle(3, 99, 111, 98, 110),
    ]
    bull, bear = _patterns(bars)
    assert bull is True
    assert bear is False


def test_sp2l_bearish_engulfing_is_a_15m_confirmation():
    bars = [
        candle(1, 99, 101, 98, 100),
        candle(2, 100, 107, 99, 106),
        candle(3, 107, 108, 97, 98),
    ]
    bull, bear = _patterns(bars)
    assert bear is True
    assert bull is False
