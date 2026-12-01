from app.rsi_bollinger import RSIBollingerEngine
from app.strategy_pine_v6 import Candle, StrategyConfig


def _bar(index, close):
    return Candle(
        timestamp=index * 15 * 60 * 1000,
        open=close,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=100.0,
    )


def _test_config(**overrides):
    values = dict(
        enable_rsi_engine=True,
        rsi_engine_length=3,
        rsi_smooth_mode="NONE",
        rsi_smooth_length=1,
        rsi_signal_mode="EMA",
        rsi_signal_length=1,
        rsi_bb_length=2,
        rsi_extreme_high=70,
        rsi_extreme_low=30,
        rsi_atr_length=2,
        rsi_sl_mode="SIGNAL_CANDLE",
    )
    values.update(overrides)
    return StrategyConfig(**values)


def test_rsi_long_requires_oversold_then_cross_above_bollinger_middle():
    engine = RSIBollingerEngine(_test_config())
    closes = [100, 99, 98, 97, 98, 98, 99]
    candidates = [engine.on_candle(_bar(i, price)) for i, price in enumerate(closes)]
    signals = [candidate for candidate in candidates if candidate is not None]

    assert len(signals) == 1
    assert signals[0].side == "BUY"
    assert signals[0].stop < closes[-1]


def test_rsi_short_requires_overbought_then_cross_below_bollinger_middle():
    engine = RSIBollingerEngine(_test_config())
    closes = [100, 101, 102, 103, 102, 102, 101]
    candidates = [engine.on_candle(_bar(i, price)) for i, price in enumerate(closes)]
    signals = [candidate for candidate in candidates if candidate is not None]

    assert len(signals) == 1
    assert signals[0].side == "SELL"
    assert signals[0].stop > closes[-1]


def test_rsi_atr_stop_uses_configured_atr_multiple():
    engine = RSIBollingerEngine(_test_config(
        rsi_sl_mode="ATR",
        rsi_atr_length=2,
        rsi_atr_multiplier=1.5,
    ))
    closes = [100, 99, 98, 97, 98, 98, 99]
    candidates = [engine.on_candle(_bar(i, price)) for i, price in enumerate(closes)]
    signal = next(candidate for candidate in candidates if candidate is not None)

    assert signal.side == "BUY"
    assert signal.atr is not None and signal.atr > 0
    assert signal.stop == closes[-1] - signal.atr * 1.5


def test_rsi_engine_is_disabled_when_setting_is_off():
    engine = RSIBollingerEngine(_test_config(enable_rsi_engine=False))
    closes = [100, 99, 98, 97, 98, 98, 99]
    candidates = [engine.on_candle(_bar(i, price)) for i, price in enumerate(closes)]

    assert all(candidate is None for candidate in candidates)
