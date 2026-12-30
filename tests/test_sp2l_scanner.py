import pytest
from app.sp2l_htf_spike_scanner import (
    SpikeSetup, TP3_R, _patterns, _update_fvg_confirmation,
    _setup_born_time, _setup_expired, _restore_setup_progress, SP2LScanner,
)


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



def test_sp2l_three_targets_and_staged_stop_match_requested_management():
    from app.demo import DemoAccount, Side

    account = DemoAccount(initial_balance=1000.0, leverage=5.0)
    pos = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 90.0,
        risk_percent=1.0, risk_reward=TP3_R,
        method="SP2L_HTF_SPIKE", signal_sources=("SP2L_HTF_SPIKE",),
        tp1_fraction=0.40, tp2_fraction=0.30,
    )

    assert (pos.tp1, pos.tp2, pos.tp3) == (110.0, 120.0, 150.0)
    assert pos.tp1_fraction == 0.40
    assert pos.tp2_fraction == 0.30

    events = account.process_candle(111.0, 101.0, symbol="BTC/USDT", trade_id=pos.trade_id)
    assert [event["type"] for event in events] == ["TP1"]
    assert pos.stop == 100.0
    assert pos.quantity_remaining == pytest.approx(pos.quantity_initial * 0.60)

    events = account.process_candle(121.0, 111.0, symbol="BTC/USDT", trade_id=pos.trade_id)
    assert [event["type"] for event in events] == ["TP2"]
    assert pos.stop == 110.0
    assert pos.quantity_remaining == pytest.approx(pos.quantity_initial * 0.30)

    events = account.process_candle(151.0, 121.0, symbol="BTC/USDT", trade_id=pos.trade_id)
    assert [event["type"] for event in events] == ["TP3"]
    assert pos.closed is True
    assert pos.quantity_remaining == pytest.approx(0.0)



def test_sp2l_bullish_requires_price_to_reach_exact_fvg_midpoint():
    setup = SpikeSetup("4H", 1, 1000, 90, 110, 100)
    above_midpoint = candle(2000, 108, 109, 105.01, 108)
    assert _update_fvg_confirmation(setup, above_midpoint, True, False) is False
    assert setup.fill_seen is False

    midpoint_touch = candle(3000, 105, 108, 105, 106)
    assert _update_fvg_confirmation(setup, midpoint_touch, True, False) is False
    assert setup.fill_seen is True
    assert setup.fill_time == 3000


def test_sp2l_bearish_requires_price_to_reach_exact_fvg_midpoint_then_later_confirmation():
    setup = SpikeSetup("2H", -1, 1000, 120, 110, 100)
    above_midpoint_not_enough = candle(2000, 102, 104.99, 101, 103)
    assert _update_fvg_confirmation(setup, above_midpoint_not_enough, False, True) is False
    assert setup.fill_seen is False

    midpoint_touch = candle(3000, 105, 105, 102, 103)
    assert _update_fvg_confirmation(setup, midpoint_touch, False, True) is False
    assert setup.fill_seen is True

    later_bearish_confirmation = candle(4000, 103, 104, 99, 100)
    assert _update_fvg_confirmation(setup, later_bearish_confirmation, False, True) is True



def test_sp2l_restart_keeps_original_htf_activation_time():
    setup = SpikeSetup("1H", 1, 0, 90, 110, 100)
    setup.born_time = _setup_born_time(setup)
    # The 1H bar starts at 00:00 and closes at 01:00; the 15m
    # candle ending at 01:00 is the first bar allowed to observe it.
    assert setup.born_time == 45 * 60 * 1000
    assert _setup_expired(setup, setup.born_time + 199 * 60 * 60 * 1000) is False
    assert _setup_expired(setup, setup.born_time + 200 * 60 * 60 * 1000) is True


def test_sp2l_restart_restores_midpoint_touch_without_replaying_signal():
    setup = SpikeSetup("1H", 1, 0, 90, 110, 100)
    setup.born_time = _setup_born_time(setup)
    history = [
        candle(setup.born_time, 108, 109, 106, 108),  # activation bar is ignored
        candle(setup.born_time + 900_000, 108, 109, 104, 106),  # 50% touch
        candle(setup.born_time + 1_800_000, 106, 111, 106, 110),  # historical pattern
    ]
    assert _restore_setup_progress(setup, history) is True
    assert setup.fill_seen is True
    assert setup.fill_time == setup.born_time + 900_000
    # The historical touch candle itself cannot confirm, even after restart.
    assert _update_fvg_confirmation(setup, history[1], True, False) is False
    # A newly closed candle after the restored touch can confirm.
    assert _update_fvg_confirmation(
        setup, candle(setup.born_time + 2_700_000, 109, 112, 108, 111), True, False
    ) is True


def test_sp2l_restart_discards_setup_invalidated_after_midpoint_touch():
    setup = SpikeSetup("1H", 1, 0, 90, 110, 100)
    setup.born_time = _setup_born_time(setup)
    history = [
        candle(setup.born_time + 900_000, 108, 109, 104, 106),
        candle(setup.born_time + 1_800_000, 101, 102, 98, 99),
    ]
    assert _restore_setup_progress(setup, history) is False



def test_sp2l_restart_discards_setup_when_exchange_history_does_not_reach_activation():
    setup = SpikeSetup("4H", 1, 0, 90, 110, 100)
    setup.born_time = _setup_born_time(setup)
    incomplete_history = [
        candle(setup.born_time + 2 * 900_000, 108, 109, 104, 106),
    ]
    assert _restore_setup_progress(setup, incomplete_history) is False



def test_sp2l_active_setups_and_spike_cursors_persist_in_separate_sqlite_store(tmp_path):
    from app.storage import SQLiteStore

    store_path = str(tmp_path / "sp2l.sqlite3")
    store = SQLiteStore(store_path)
    setup = SpikeSetup(
        "4H", 1, 1_000, 90.0, 110.0, 100.0,
        fill_time=2_000, fill_seen=True, born_time=1_500,
        last_processed_time=3_000,
    )
    active = {("BTC/USDT", "4H"): setup}
    cursors = {("BTC/USDT", "4H"): 1_000}

    store.save_sp2l_scanner_state(active, cursors)
    loaded_setups, loaded_cursors = SQLiteStore(store_path).load_sp2l_scanner_state()

    assert loaded_cursors == cursors
    assert len(loaded_setups) == 1
    restored = loaded_setups[0]["payload"]
    assert restored["spike_time"] == 1_000
    assert restored["born_time"] == 1_500
    assert restored["fill_seen"] is True
    assert restored["fill_time"] == 2_000
    assert restored["last_processed_time"] == 3_000


def test_sp2l_retries_same_entry_candle_after_htf_fetch_error(monkeypatch):
    import time

    now = int(time.time() * 1000)
    last_ts = (now // 900_000) * 900_000 - 900_000
    entry_rows = [
        [last_ts - (4-i)*900_000, 100, 101, 99, 100, 1]
        for i in range(5)
    ]
    hour_start = (now // 3_600_000) * 3_600_000 - 40*3_600_000
    hourly_rows = [
        [hour_start + i*3_600_000, 100, 101, 99, 100, 1]
        for i in range(35)
    ]

    class MarketData:
        failed = False

        def fetch_ohlcv(self, symbol, timeframe, limit):
            if timeframe == "15m":
                return entry_rows
            if timeframe == "1h" and not self.failed:
                self.failed = True
                raise RuntimeError("temporary HTF endpoint failure")
            if timeframe == "1h":
                return hourly_rows
            raise AssertionError(f"unexpected timeframe: {timeframe}")

    scanner = SP2LScanner(MarketData(), lambda _message: None)
    monkeypatch.setattr(scanner, "_manage_positions", lambda *_args: None)

    with pytest.raises(RuntimeError, match="temporary HTF"):
        scanner.scan_symbol("BTC/USDT")

    # The 15m candle must not be marked processed when HTF data failed.
    assert "BTC/USDT" not in scanner.last_entry_bar

    # The next cycle retries and completes the exact same 15m candle.
    scanner.scan_symbol("BTC/USDT")
    assert scanner.last_entry_bar["BTC/USDT"] == last_ts


def test_sp2l_scanner_loads_and_persists_setup_state_through_runtime_store(monkeypatch):
    from app.runtime import runtime

    setup = SpikeSetup(
        "4H", 1, 1_000, 90.0, 110.0, 100.0,
        fill_time=2_000, fill_seen=True, born_time=1_500,
        last_processed_time=3_000,
    )
    cursors = {("BTC/USDT", "4H"): 1_000}

    class MemoryStore:
        saved = None

        def load_sp2l_scanner_state(self):
            return ([{
                "symbol": "BTC/USDT",
                "timeframe": "4H",
                "payload": {
                    "timeframe": setup.timeframe,
                    "direction": setup.direction,
                    "spike_time": setup.spike_time,
                    "stop_origin": setup.stop_origin,
                    "zone_top": setup.zone_top,
                    "zone_bottom": setup.zone_bottom,
                    "fill_time": setup.fill_time,
                    "fill_seen": setup.fill_seen,
                    "born_time": setup.born_time,
                    "last_processed_time": setup.last_processed_time,
                },
            }], cursors)

        def save_sp2l_scanner_state(self, active_setups, spike_cursors):
            self.saved = (active_setups.copy(), spike_cursors.copy())

    store = MemoryStore()
    monkeypatch.setattr(runtime, "sp2l_storage", store)

    scanner = SP2LScanner(object(), lambda _message: None)
    restored = scanner.setups[("BTC/USDT", "4H")]
    assert restored.fill_seen is True
    assert restored.fill_time == 2_000
    assert restored.last_processed_time == 3_000
    assert scanner.last_spike_time == cursors

    scanner._persist_setup_state()
    assert store.saved is not None
    assert store.saved[0][("BTC/USDT", "4H")].last_processed_time == 3_000
    assert store.saved[1] == cursors
