from app.strategy_pine_v6 import Candle, OrderBlock, OrderBlockStrategy, StrategyConfig


def bar(ts, o, h, l, c, v=100.0):
    return Candle(ts, o, h, l, c, v)


def test_pine_v6_defaults_and_minimum_ob_score():
    cfg = StrategyConfig()
    assert cfg.min_ob_score == 70
    assert cfg.enable_trendline_signals is True
    assert cfg.use_trend_filter is True
    assert cfg.trendline_ob_distance_atr == 0.75
    assert cfg.rsi_ob_distance_atr == 0.75
    assert cfg.rsi_risk_reward == 2.5
    assert cfg.rsi_atr_length == 7
    assert cfg.rsi_require_trend_alignment is False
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


def test_order_block_sweep_waits_for_a_later_confirmation_candle():
    cfg = StrategyConfig(
        pivot15=1, atr_len=1, use_trend_filter=False,
        require_ob_touch=False, use_touch_freshness=False,
        use_choch_strength=False, use_confirm_strength=False,
        use_sma200_filter=False, use_sma200_trendline_filter=False,
        enable_trendline_signals=False, sl_buffer_atr=0.1,
        min_tick=0.001,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    engine.candles15.append(bar(1, 98.0, 99.0, 97.5, 98.5))
    engine._last_15m_timestamp = 1
    engine._tr15.append(1.5)
    engine._atr15_value = 1.5
    engine.last_ph15 = 99.0
    engine.last_pl15 = 95.0
    ob = OrderBlock(1, 100.0, 98.0, 100, 100.0)
    engine.order_blocks.append(ob)

    # CHoCH: close breaks the last confirmed 15m high after initial OB touch.
    assert engine.on_15m_close(bar(2, 98.8, 100.0, 98.2, 99.5)) is None
    assert ob.has_choch is True

    # Sweep: wick runs below the bullish OB and candle closes back inside.
    assert engine.on_15m_close(bar(3, 99.2, 99.6, 97.5, 98.8)) is None
    assert ob.sweep_bar == 2
    assert ob.sweep_extreme == 97.5

    # Entry only after a later bullish candle closes above the sweep candle high.
    signal = engine.on_15m_close(bar(4, 99.0, 100.8, 98.7, 100.5))
    assert signal is not None
    assert signal.method == "ORDER_BLOCK_SWEEP"
    assert signal.side == "BUY"
    assert signal.stop < ob.sweep_extreme
    assert ob.used is True


def _seed_valid_three_touch_resistance(engine):
    engine.candles15.append(bar(1, 104.0, 105.0, 103.0, 105.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    # The third high lies exactly on the descending line through the last two highs.
    engine.third_ph15, engine.third_ph15_bar = 110.0, -2
    engine.prev_ph15, engine.prev_ph15_bar = 108.0, -1
    engine.last_ph15, engine.last_ph15_bar = 106.0, 0
    engine.last_pl15 = 90.0


def test_trendline_requires_three_touch_validation_then_retest_and_confirmation():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, trendline_ob_distance_atr=0.75,
        trendline_touch_tolerance_atr=0.35, trendline_retest_atr=0.15,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    # Trendline entries use the directional OB filter, not the 4H BOS trend filter.
    engine.trend4h = -1
    _seed_valid_three_touch_resistance(engine)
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


def test_trendline_setup_waits_for_retest_and_expires_after_configured_window():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, use_trend_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, trendline_ob_distance_atr=0.75,
        trendline_pullback_max_wait=2,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    _seed_valid_three_touch_resistance(engine)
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
def test_trendline_setup_expires_if_the_immediate_next_candle_does_not_confirm():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, use_trend_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, trendline_ob_distance_atr=0.75,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    engine.candles15.append(bar(1, 104.0, 105.0, 103.0, 105.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    engine.prev_ph15, engine.prev_ph15_bar = 108.0, -1
    engine.last_ph15, engine.last_ph15_bar = 106.0, 0
    engine.last_pl15 = 90.0
    engine.order_blocks.append(OrderBlock(1, 104.5, 103.5, 100, 85.0))

    assert engine.on_15m_close(bar(2, 105.0, 107.5, 104.5, 107.0)) is None
    assert engine._long_pending is True
    assert engine.on_15m_close(bar(3, 106.0, 106.2, 103.8, 104.0)) is None
    assert engine._long_pending is False
    # A later bullish candle cannot revive the expired break setup.
    assert engine.on_15m_close(bar(4, 104.0, 106.0, 103.9, 105.5)) is None
