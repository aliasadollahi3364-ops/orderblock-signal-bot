import pytest

from app.liquidity import (
    BAR_MS, LiquidityConfig, LiquidityDemoAccount, LiquidityScanner,
    LiquiditySignal, LiquidityStore, LiquiditySweepStrategy,
)
from app.strategy import Candle


def make_signal(symbol="BTC/USDT", side="BUY", ts=0, entry=100.0, stop=98.0, target=106.0):
    return LiquiditySignal(symbol, side, ts, entry, stop, target, 3.0, 80.0, 99.0, 1.0)


def test_liquidity_demo_uses_fixed_five_margin_and_five_x_leverage():
    account = LiquidityDemoAccount(fee_rate=0)
    position = account.open_position(make_signal())
    assert account.initial_balance == 100
    assert account.margin_per_trade == 5
    assert account.leverage == 5
    assert account.notional == 25
    assert position.quantity == pytest.approx(0.25)
    assert account.margin_used == 5
    assert account.free_margin == 95


def test_liquidity_demo_single_target_and_stop_priority():
    account = LiquidityDemoAccount(fee_rate=0)
    position = account.open_position(make_signal())
    event = account.process_candle("BTC/USDT", high=107, low=97, timestamp=BAR_MS * 2)
    assert event["type"] == "STOP"
    assert event["entry"] == pytest.approx(position.entry)
    assert position.closed
    assert position.realized_pnl == pytest.approx(-0.5)
    assert account.margin_used == 0


def test_liquidity_demo_take_profit_closes_entire_position():
    account = LiquidityDemoAccount(fee_rate=0)
    position = account.open_position(make_signal())
    event = account.process_candle("BTC/USDT", high=106, low=100, timestamp=BAR_MS * 2)
    assert event["type"] == "TP"
    assert event["entry"] == pytest.approx(position.entry)
    assert position.closed
    assert position.realized_pnl == pytest.approx(1.5)


def test_liquidity_account_and_config_restore(tmp_path):
    store = LiquidityStore(str(tmp_path / "bot.sqlite3"))
    account = LiquidityDemoAccount(fee_rate=0)
    account.open_position(make_signal())
    config = LiquidityConfig(use_session_filter=True, use_ema_filter=False)
    cursors = {"BTC/USDT": BAR_MS * 10}
    store.save(account, config, False, cursors)
    restored, restored_config, enabled, restored_cursors = store.load()
    assert restored.balance == pytest.approx(account.balance)
    assert restored.open_positions[0].quantity == pytest.approx(0.25)
    assert restored.margin_used == pytest.approx(5)
    assert restored_config.use_session_filter is True
    assert restored_config.use_ema_filter is False
    assert enabled is False
    assert restored_cursors == cursors


def test_liquidity_scanner_requests_only_15m_and_only_manual_symbols(tmp_path):
    class Market:
        symbol = "BTC/USDT"

    class FakeMarketData:
        def __init__(self):
            self.calls = []
        def resolve_manual_symbol(self, requested):
            assert requested == "BTC"
            return Market()
        def fetch_ohlcv(self, symbol, timeframe, limit):
            self.calls.append((symbol, timeframe, limit))
            return [[i * BAR_MS, 100, 101, 99, 100, 10] for i in range(1, 100)]

    market_data = FakeMarketData()
    store = LiquidityStore(str(tmp_path / "scan.sqlite3"))
    scanner = LiquidityScanner(market_data, LiquidityDemoAccount(), LiquidityConfig(), store)
    scanner.scan_once(["BTC"])
    assert market_data.calls
    assert {call[1] for call in market_data.calls} == {"15m", "1h"}
    assert all(call[0] == "BTC/USDT" for call in market_data.calls)


def test_disabled_liquidity_scanner_does_not_fetch(tmp_path):
    class NeverFetch:
        def resolve_manual_symbol(self, requested):
            raise AssertionError("must not resolve while disabled")
    store = LiquidityStore(str(tmp_path / "disabled.sqlite3"))
    scanner = LiquidityScanner(NeverFetch(), LiquidityDemoAccount(), LiquidityConfig(), store, enabled=False)
    assert scanner.scan_once(["BTC"]) == {"symbols": 0, "signals": 0, "events": 0, "errors": 0}


def test_strategy_rejects_sweep_below_minimum_quality_score():
    cfg = LiquidityConfig(
        ema_length=3, use_ema_filter=False, pivot_length=2, atr_length=2,
        min_quality_score=100,
    )
    engine = LiquiditySweepStrategy("BTC/USDT", cfg)
    bars = [
        Candle(0 * BAR_MS, 100, 102, 99, 101, 10),
        Candle(1 * BAR_MS, 101, 102, 98, 100, 10),
        Candle(2 * BAR_MS, 100, 101, 95, 99, 10),
        Candle(3 * BAR_MS, 99, 102, 98, 101, 10),
        Candle(4 * BAR_MS, 101, 103, 99, 102, 10),
        Candle(5 * BAR_MS, 97, 100, 94, 99, 10),
    ]
    signals = [engine.on_bar(bar) for bar in bars]
    assert signals[-1] is None
    assert engine.pending_bull is None


def test_liquidity_config_rejects_quality_score_out_of_range():
    with pytest.raises(ValueError, match="quality score"):
        LiquidityConfig(min_quality_score=100.1)


def test_old_two_bar_default_is_migrated_to_pine_eight_bar_window(tmp_path):
    import sqlite3

    path = str(tmp_path / "legacy.sqlite3")
    store = LiquidityStore(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO liquidity_state(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("config", '{"confirmation_window":2}'),
        )
    _, config, _, _ = store.load()
    assert config.confirmation_window == 8


def test_strategy_requires_pullback_then_a_separate_confirmation_candle():
    cfg = LiquidityConfig(
        ema_length=3, use_ema_filter=False, pivot_length=2, atr_length=2,
        min_quality_score=70, pullback_tolerance_atr=0.15,
    )
    engine = LiquiditySweepStrategy("BTC/USDT", cfg)
    bars = [
        Candle(0 * BAR_MS, 100, 102, 99, 101, 10),
        Candle(1 * BAR_MS, 101, 102, 98, 100, 10),
        Candle(2 * BAR_MS, 100, 101, 95, 99, 10),
        Candle(3 * BAR_MS, 99, 102, 98, 101, 10),
        Candle(4 * BAR_MS, 101, 103, 99, 102, 10),
        # Liquidity sweep and reclaim. This candle must not trigger an entry.
        Candle(5 * BAR_MS, 97, 100, 94, 99, 10),
        # Pullback to the swept level. This candle only arms confirmation.
        Candle(6 * BAR_MS, 95.2, 96.5, 95.0, 95.8, 10),
        # Separate bullish confirmation above the sweep candle midpoint.
        Candle(7 * BAR_MS, 97.2, 99.0, 96.8, 98.5, 10),
    ]
    signals = [engine.on_bar(bar) for bar in bars]
    assert signals[5] is None
    assert signals[6] is None
    found = signals[7]
    assert found is not None
    assert found.side == "BUY"
    assert found.entry == 98.5
    assert found.stop < found.entry < found.target
    assert found.risk_reward == 3.0


def test_liquidity_confirmation_window_matches_pine_default():
    assert LiquidityConfig().confirmation_window == 8



def test_hourly_ema_map_uses_only_fully_closed_1h_candles():
    from app.liquidity import HTF_MS, _closed_hourly_ema_map

    hourly = [
        Candle(0 * HTF_MS, 100, 101, 99, 100, 1),
        Candle(1 * HTF_MS, 110, 111, 109, 110, 1),
        Candle(2 * HTF_MS, 120, 121, 119, 120, 1),
    ]
    entries = [
        Candle(2 * HTF_MS - BAR_MS, 100, 101, 99, 100, 1),
        Candle(2 * HTF_MS, 100, 101, 99, 100, 1),
        Candle(3 * HTF_MS, 100, 101, 99, 100, 1),
    ]
    mapped = _closed_hourly_ema_map(hourly, entries, 2)
    assert 2 * HTF_MS - BAR_MS not in mapped
    assert mapped[2 * HTF_MS - BAR_MS] == pytest.approx(105.0)
    assert mapped[2 * HTF_MS] == pytest.approx(105.0)
    assert mapped[3 * HTF_MS] == pytest.approx(115.0)


def test_enabled_hourly_ema_filter_blocks_entries_without_closed_hourly_data():
    cfg = LiquidityConfig(use_ema_filter=True, ema_length=2, pivot_length=2, atr_length=2)
    engine = LiquiditySweepStrategy("BTC/USDT", cfg)
    bars = [Candle(i * BAR_MS, 100, 102, 98, 101, 10) for i in range(10)]
    assert all(engine.on_bar(bar, None) is None for bar in bars)


def test_liquidity_demo_reset_clears_only_ledger_and_preserves_strategy_settings(tmp_path):
    store = LiquidityStore(str(tmp_path / "reset.sqlite3"))
    account = LiquidityDemoAccount(fee_rate=0)
    account.open_position(make_signal())
    account.process_candle("BTC/USDT", high=107, low=100, timestamp=BAR_MS * 2)
    config = LiquidityConfig(use_session_filter=True, min_quality_score=75)
    cursors = {"BTC/USDT": BAR_MS * 20}
    store.save(account, config, True, cursors)

    restored, restored_config, enabled, restored_cursors = store.load()
    class Market:
        pass
    scanner = LiquidityScanner(Market(), restored, restored_config, store, enabled, restored_cursors)
    reset = scanner.reset_demo_account()

    assert reset.initial_balance == pytest.approx(100.0)
    assert reset.balance == pytest.approx(100.0)
    assert reset.positions == {}
    assert reset.history == []
    assert reset.events == []
    assert reset.realized_pnl == pytest.approx(0.0)
    saved, saved_config, saved_enabled, saved_cursors = store.load()
    assert saved.balance == pytest.approx(100.0)
    assert saved.positions == {}
    assert saved.history == []
    assert saved.events == []
    assert saved_config.min_quality_score == pytest.approx(75)
    assert saved_config.use_session_filter is True
    assert saved_enabled is True
    assert saved_cursors == cursors
