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

    # An opposing RSI divergence is informational only: it must not block this valid OB entry.
    engine._bearish_divergence_bar = 0
    # Entry follows only after a later confirmed close above the reversal high.
    signal = engine.on_15m_close(bar(3, 99.2, 100.8, 98.7, 100.5))
    assert signal is not None
    assert signal.rsi_divergence == "OPPOSING_BEARISH"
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
    assert ob.reversal_level == 100.8
    assert ob.reversal_extreme == 102.8

    signal = engine.on_15m_close(bar(3, 101.4, 101.8, 100.0, 100.5))
    assert signal is not None
    assert signal.method == "ORDER_BLOCK"
    assert signal.side == "SELL"
    assert signal.stop > ob.reversal_extreme
    assert ob.used is True


def _seed_valid_two_pivot_resistance(engine):
    engine.candles15.append(bar(1, 105.0, 105.0, 103.0, 104.0))
    engine._last_15m_timestamp = 1
    engine._tr15.append(2.0)
    engine._atr15_value = 2.0
    engine.prev_ph15, engine.prev_ph15_bar = 108.0, -1
    engine.last_ph15, engine.last_ph15_bar = 106.0, 0
    engine.last_pl15 = 90.0


def _start_spike_breakout(engine, with_ob=True):
    _seed_valid_two_pivot_resistance(engine)
    if with_ob:
        engine.order_blocks.append(OrderBlock(1, 104.0, 102.5, 100, 85.0))
    return engine.on_15m_close(bar(2, 105.0, 108.5, 104.5, 108.0))


def test_trendline_requires_spike_and_nearby_qualified_htf_ob():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, spike_body_atr=1.0,
        trendline_ob_distance_atr=0.75,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    assert _start_spike_breakout(engine, with_ob=False) is None
    assert engine._tl_long["stage"] == 0


def test_trendline_waits_for_choch_then_fvg_pullback_and_reversal():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1, min_tick=0.001,
        enable_trendline_signals=True, spike_body_atr=1.0,
        trendline_ob_distance_atr=0.75, trendline_retest_atr=0.15,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    assert _start_spike_breakout(engine) is None
    assert engine._tl_long["stage"] == 1

    # A newly confirmed pivot becomes the CHOCH level after the spike.
    engine.last_ph15, engine.last_ph15_bar = 109.0, 2
    assert engine.on_15m_close(bar(3, 109.0, 110.5, 108.8, 110.0)) is None
    assert engine._tl_long["stage"] == 2
    assert engine._tl_long["fvg_top"] == 108.8
    assert engine._tl_long["ob_top"] == 105.0

    # Retest the bullish FVG with a bullish pin bar.
    signal = engine.on_15m_close(bar(4, 109.0, 109.6, 108.0, 109.5))
    assert signal is not None
    assert signal.method == "TRENDLINE"
    assert signal.side == "BUY"
    assert signal.stop < 103.0
    assert engine._tl_long["stage"] == 0


def test_trendline_choch_setup_expires_without_structure_confirmation():
    cfg = StrategyConfig(
        pivot15=3, atr_len=1, use_sma200_trendline_filter=False,
        use_sma200_filter=False, sl_buffer_atr=0.1,
        enable_trendline_signals=True, spike_body_atr=1.0,
        choch_max_wait=2,
    )
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    assert _start_spike_breakout(engine) is None
    assert engine._tl_long["stage"] == 1
    assert engine.on_15m_close(bar(3, 108.0, 108.5, 106.5, 107.5)) is None
    assert engine._tl_long["stage"] == 1
    assert engine.on_15m_close(bar(4, 107.5, 108.0, 106.0, 107.0)) is None
    assert engine._tl_long["stage"] == 1
    assert engine.on_15m_close(bar(5, 107.0, 107.5, 105.5, 106.5)) is None
    assert engine._tl_long["stage"] == 0


def test_divergence_is_kept_enabled_by_default():
    cfg = StrategyConfig()
    assert cfg.enable_rsi_divergence is True
    assert cfg.rsi_length == 14
    assert cfg.divergence_pivot_length == 5



def test_rsi_divergence_state_updates_on_each_confirmed_candle_before_atr_is_ready():
    cfg = StrategyConfig(atr_len=100, rsi_length=2, divergence_pivot_length=1)
    engine = OrderBlockStrategy("BTC/USDT", cfg)

    candles = [
        bar(1, 100.0, 101.0, 99.0, 100.0),
        bar(2, 100.0, 102.0, 99.5, 101.0),
        bar(3, 101.0, 101.5, 98.5, 99.0),
        bar(4, 99.0, 103.0, 98.8, 102.0),
    ]
    for candle in candles:
        assert engine.on_15m_close(candle) is None

    assert len(engine._rsi_values) == len(candles)
    assert any(value is not None for value in engine._rsi_values)


def test_rsi_bullish_divergence_is_detected_from_confirmed_price_and_rsi_pivots():
    cfg = StrategyConfig(divergence_pivot_length=1)
    engine = OrderBlockStrategy("BTC/USDT", cfg)
    bars = [
        bar(1, 10.0, 11.0, 9.0, 10.0),
        bar(2, 9.0, 10.0, 8.0, 9.0),
        bar(3, 9.0, 11.0, 9.0, 10.0),
    ]
    engine._rsi_values = [40.0, 50.0, 60.0]
    engine._previous_divergence_price_low = 10.0
    engine._previous_rsi_pivot_low = 40.0
    engine._previous_divergence_low_time = 0

    engine._update_divergence(bars, 2)

    assert engine._bullish_divergence_bar == 2
    assert engine._divergence_lines[-1] == (0, 10.0, 2, 8.0, "BULLISH")
