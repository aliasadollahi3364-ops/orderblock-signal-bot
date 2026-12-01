from datetime import datetime, timedelta, timezone

from app.gold_signals import _candles, _ema, _rsi, analyze_gold


def test_ema_uses_sma_seed_and_smooths():
    values = _ema([1, 2, 3, 4, 5], 3)
    assert values[0] == 2
    assert values[-1] > values[0]


def test_rsi_is_bounded_and_handles_no_losses():
    assert _rsi([float(i) for i in range(20)]) == 100
    value = _rsi([20, 19, 20, 19, 20, 19, 20, 19, 20, 19, 20, 19, 20, 19, 20, 19])
    assert value is not None
    assert 0 <= value <= 100


def test_candles_aggregate_samples_into_ohlc():
    start = datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc)
    samples = [
        (start, 100.0),
        (start + timedelta(minutes=10), 105.0),
        (start + timedelta(minutes=20), 98.0),
        (start + timedelta(hours=1), 102.0),
    ]
    candles = _candles(samples, 1)
    assert len(candles) == 2
    assert candles[0]["open"] == 100
    assert candles[0]["high"] == 105
    assert candles[0]["low"] == 98
    assert candles[0]["close"] == 98


def test_gold_engine_waits_for_local_history_warmup():
    start = datetime.now(timezone.utc) - timedelta(hours=30)
    samples = [(start + timedelta(minutes=10 * i), 20_000_000 + i * 1000)
               for i in range(180)]
    assert analyze_gold(samples) is None
