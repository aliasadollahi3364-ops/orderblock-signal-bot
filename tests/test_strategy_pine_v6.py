from app.strategy_pine_v6 import Candle, OrderBlock, OrderBlockStrategy, StrategyConfig


def bar(ts, o, h, l, c, v=100.0):
    return Candle(ts, o, h, l, c, v)


def test_pine_v6_defaults_and_minimum_ob_score():
    cfg = StrategyConfig()
    assert cfg.min_ob_score == 70
    assert cfg.enable_trendline_signals is True
    assert cfg.use_trend_filter is True
    assert cfg.trendline_ob_distance_atr == 0.75
    assert cfg.use_sma200_filter is True
    assert cfg.use_sma200_trendline_filter is True


def test_trendline_entry_is_rejected_without_a_nearby_order_block():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    engine.candles15.append(bar(1, 104.0, 105.0, 103.0, 105.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    engine.prev_ph15, engine.prev_ph15_bar = 108.0, -1
    engine.last_ph15, engine.last_ph15_bar = 106.0, 0
    engine.last_pl15 = 90.0

    breakout = engine.on_15m_close(bar(2, 105.0, 107.5, 104.5, 107.0))
    assert breakout is None
    assert engine._long_pending is False
    assert engine.order_blocks == []

    signal = engine.on_15m_close(bar(3, 104.0, 104.8, 103.9, 104.5))
    assert signal is None


def test_order_block_entry_uses_reversal_candle_then_break_without_choch():
    cfg = StrategyConfig(
        pivot15=1, atr_len=1, use_trend_filter=False,
        use_sma200_filter=False, use_sma200_trendline_filter=False,
        enable_trendline_signals=False, sl_buffer_atr=0.1,
        min_tick=0.001,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    engine.candles15.append(bar(1, 98.5, 99.0, 97.5, 98.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(1.5)
    engine._atr15_value = 1.5
    ob = OrderBlock(1, 100.0, 98.0, 100, 100.0)
    engine.order_blocks.append(ob)

    # Bullish engulfing candle closes while touching the 4H OB.
    assert engine.on_15m_close(bar(2, 97.9, 100.0, 97.8, 99.5)) is None
    assert ob.reversal_pending is True
    assert ob.reversal_level == 100.0
    assert ob.reversal_extreme == 97.8

    # Entry follows only after a later confirmed close above the reversal high.
    signal = engine.on_15m_close(bar(3, 99.2, 100.8, 98.7, 100.5))
    assert signal is not None
    assert signal.method == "ORDER_BLOCK"
    assert signal.side == "BUY"
    assert signal.stop < ob.reversal_extreme
    assert ob.used is True
    assert not hasattr(ob, "has_choch")


def test_order_block_entry_accepts_bearish_engulfing_and_break():
    cfg = StrategyConfig(
        pivot15=1, atr_len=1, use_trend_filter=False,
        use_sma200_filter=False, use_sma200_trendline_filter=False,
        enable_trendline_signals=False, sl_buffer_atr=0.1,
        min_tick=0.001,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    engine.candles15.append(bar(1, 102.0, 103.0, 101.0, 102.5))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    ob = OrderBlock(-1, 103.0, 101.0, 100, 100.0)
    engine.order_blocks.append(ob)

    # Bearish engulfing candle touches the 4H supply OB.
    assert engine.on_15m_close(bar(2, 102.6, 102.8, 100.8, 101.5)) is None
    assert ob.reversal_pending is True
    assert ob.reversal_level == 101.5
    assert ob.reversal_extreme == 102.8

    signal = engine.on_15m_close(bar(3, 101.4, 101.8, 100.0, 100.5))
    assert signal is not None
    assert signal.method == "ORDER_BLOCK"
    assert signal.side == "SELL"
    assert signal.stop > ob.reversal_extreme
    assert ob.used is True


def _seed_valid_two_pivot_resistance(engine):
    engine.candles15.append(bar(1, 104.0, 105.0, 103.0, 105.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    # Two confirmed highs are sufficient to define descending resistance.
    engine.prev_ph15, engine.prev_ph15_bar = 108.0, -1
    engine.last_ph15, engine.last_ph15_bar = 106.0, 0
    engine.last_pl15 = 90.0


def test_trendline_uses_two_confirmed_pivots_then_retest_and_confirmation():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, trendline_ob_distance_atr=0.75,
        trendline_touch_tolerance_atr=0.35, trendline_retest_atr=0.15,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    # Trendline entries use the directional OB filter, not the 4H BOS trend filter.
    engine.trend4h = -1
    _seed_valid_two_pivot_resistance(engine)
    zone = OrderBlock(1, 106.0, 105.0, 100, 85.0)
    engine.order_blocks.append(zone)

    breakout = engine.on_15m_close(bar(2, 105.0, 107.5, 104.5, 107.0))
    assert breakout is None
    assert engine._long_pending is True

    # A later bullish candle retests the broken line and closes back above it.
    signal = engine.on_15m_close(bar(3, 104.5, 106.4, 103.8, 105.8))
    assert signal is not None
    assert signal.method == "TRENDLINE"
    assert signal.side == "BUY"
    # Pine's trendline route has no selected OB index and does not consume the OB.
    assert signal.ob_top is None
    assert zone.used is False
    assert engine._long_pending is False


def test_two_pivot_trendline_setup_waits_for_retest_and_expires_after_configured_window():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, use_trend_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, trendline_ob_distance_atr=0.75,
        trendline_pullback_max_wait=2,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    _seed_valid_two_pivot_resistance(engine)
    engine.order_blocks.append(OrderBlock(1, 106.0, 105.0, 100, 85.0))

    assert engine.on_15m_close(bar(2, 105.0, 107.5, 104.5, 107.0)) is None
    assert engine._long_pending is True
    # No retest yet; setup remains armed.
    assert engine.on_15m_close(bar(3, 106.0, 106.4, 104.5, 105.5)) is None
    assert engine._long_pending is True
    # Once the configured wait expires, the setup is cancelled.
    assert engine.on_15m_close(bar(4, 105.5, 106.0, 104.8, 105.6)) is None
    assert engine.on_15m_close(bar(5, 105.6, 106.2, 104.9, 105.8)) is None
    assert engine._long_pending is False

def test_pine_confluence_configuration_matches_reference_defaults_and_modes():
    cfg = StrategyConfig()
    assert cfg.entry_mode == "ANY"
    assert cfg.confluence_window == 12
    assert cfg.full_confluence_risk_mult == 1.0
    assert StrategyConfig(entry_mode="TWO").entry_mode == "TWO"
    assert StrategyConfig(entry_mode="ALL").entry_mode == "ALL"


def test_pine_confluence_configuration_rejects_invalid_values():
    import pytest

    with pytest.raises(ValueError):
        StrategyConfig(entry_mode="SINGLE")
    with pytest.raises(ValueError):
        StrategyConfig(confluence_window=0)
    with pytest.raises(ValueError):
        StrategyConfig(full_confluence_risk_mult=3.5)
