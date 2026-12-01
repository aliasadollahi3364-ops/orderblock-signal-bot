from datetime import datetime, timedelta, timezone

from app.gold_signals import GoldSignal, GoldSignalStore, _candles, _ema, _rsi, analyze_gold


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



def test_staged_gold_entries_and_progress_events_are_persisted(tmp_path):
    store = GoldSignalStore(str(tmp_path / "gold.sqlite"))
    signal = GoldSignal(
        side="BUY", candle_time="2026-01-01T00:00:00+00:00",
        entry=100.0, entry2=95.0, entry3=90.0, stop=85.0,
        tp1=110.0, tp2=115.0, tp3=120.0, rsi=55.0,
        trend_4h="صعودی", usd_toman=None, ounce_usd=None,
    )
    store.mark_signal(signal)
    events = store.pending_events(100.0)
    assert [event[1] for event in events] == ["ENTRY1"]
    store.mark_event(signal.candle_time, "ENTRY1")
    events = store.pending_events(94.0)
    assert [event[1] for event in events] == ["ENTRY2"]
    store.mark_event(signal.candle_time, "ENTRY2")
    events = store.pending_events(111.0)
    assert [event[1] for event in events] == ["TP1"]
    store.mark_event(signal.candle_time, "TP1")
    assert store.pending_events(111.0) == []


def test_staged_gold_stop_closes_progress_tracking(tmp_path):
    store = GoldSignalStore(str(tmp_path / "gold.sqlite"))
    signal = GoldSignal(
        side="BUY", candle_time="2026-01-01T00:00:00+00:00",
        entry=100.0, entry2=95.0, entry3=90.0, stop=85.0,
        tp1=110.0, tp2=115.0, tp3=120.0, rsi=55.0,
        trend_4h="صعودی", usd_toman=None, ounce_usd=None,
    )
    store.mark_signal(signal)
    store.mark_event(signal.candle_time, "ENTRY1")
    events = store.pending_events(84.0)
    assert events[-1][1] == "STOP"
    store.mark_event(signal.candle_time, "STOP")
    assert store.pending_events(80.0) == []
