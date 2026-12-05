import json
import sqlite3

import pytest

from app.demo import DemoAccount, Side
from app.storage import SQLiteStore


def test_each_strategy_can_hold_one_independent_same_direction_trade():
    account = DemoAccount(fee_rate=0)

    ob = account.open_position(
        "BTC/USDT", Side.LONG, 100, 98,
        method="ORDER_BLOCK", signal_sources=("OB",),
    )
    trendline = account.open_position(
        "BTC/USDT", Side.LONG, 101, 99,
        method="TRENDLINE", signal_sources=("TL",),
    )
    rsi = account.open_position(
        "BTC/USDT", Side.LONG, 102, 100,
        method="RSI_BOLLINGER", signal_sources=("RSI",),
    )

    assert len(account.open_positions) == 3
    assert {p.method for p in account.open_positions} == {
        "ORDER_BLOCK", "TRENDLINE", "RSI_BOLLINGER",
    }
    assert len({p.trade_id for p in account.open_positions}) == 3
    assert account.positions["BTC/USDT"] is rsi

    with pytest.raises(ValueError):
        account.open_position(
            "BTC/USDT", Side.LONG, 103, 101,
            method="TRENDLINE", signal_sources=("TL",),
        )

    with pytest.raises(ValueError):
        account.open_position(
            "BTC/USDT", Side.SHORT, 99, 101,
            method="RSI_BOLLINGER", signal_sources=("RSI",),
        )

    # Every trade is advanced and closed independently by its own trade ID.
    for position in (ob, trendline, rsi):
        events = account.process_candle(
            high=position.stop, low=position.stop - 0.1,
            symbol=position.symbol, trade_id=position.trade_id,
        )
        assert events and events[0]["type"] == "STOP"
        assert position.closed


def test_confluence_trade_reserves_each_source_it_uses():
    account = DemoAccount(fee_rate=0)
    account.open_position(
        "ETH/USDT", Side.SHORT, 100, 102,
        method="ORDER_BLOCK", signal_sources=("OB", "TL"),
    )

    assert not account.can_open_signal(
        "ETH/USDT", Side.SHORT, "TRENDLINE", ("TL",),
    )
    assert account.can_open_signal(
        "ETH/USDT", Side.SHORT, "RSI_BOLLINGER", ("RSI",),
    )
    assert not account.can_open_signal(
        "ETH/USDT", Side.LONG, "RSI_BOLLINGER", ("RSI",),
    )


def test_multiple_positions_round_trip_through_sqlite(tmp_path):
    store = SQLiteStore(str(tmp_path / "demo.sqlite"))
    account = DemoAccount(fee_rate=0)
    first = account.open_position(
        "BTC/USDT", Side.LONG, 100, 98,
        method="ORDER_BLOCK", signal_sources=("OB",),
    )
    second = account.open_position(
        "BTC/USDT", Side.LONG, 101, 99,
        method="TRENDLINE", signal_sources=("TL",),
    )

    store.save_state(account, [])
    restored, _ = store.load_state(DemoAccount())

    assert len(restored.open_positions) == 2
    assert restored.positions[first.trade_id].method == "ORDER_BLOCK"
    assert restored.positions[second.trade_id].method == "TRENDLINE"
    assert restored.positions["BTC/USDT"].trade_id == second.trade_id


def test_legacy_symbol_primary_key_database_is_migrated(tmp_path):
    database = tmp_path / "legacy.sqlite"
    legacy_payload = {
        "symbol": "BTC/USDT",
        "side": "LONG",
        "entry": 100.0,
        "stop": 98.0,
        "initial_stop": 98.0,
        "quantity_initial": 0.5,
        "quantity_remaining": 0.5,
        "tp1": 102.0,
        "tp2": 104.0,
        "tp3": 105.0,
    }
    with sqlite3.connect(database) as db:
        db.execute("""
            CREATE TABLE demo_account (
                id INTEGER PRIMARY KEY,
                initial_balance REAL NOT NULL,
                margin_per_trade REAL NOT NULL,
                leverage REAL NOT NULL,
                fee_rate REAL NOT NULL,
                balance REAL NOT NULL
            )
        """)
        db.execute(
            "INSERT INTO demo_account VALUES (1, 100, 5, 5, 0, 100)"
        )
        db.execute("""
            CREATE TABLE demo_positions (
                symbol TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)
        db.execute(
            "INSERT INTO demo_positions(symbol, payload) VALUES (?, ?)",
            ("BTC/USDT", json.dumps(legacy_payload)),
        )

    store = SQLiteStore(str(database))
    restored, _ = store.load_state(DemoAccount())

    assert len(restored.open_positions) == 1
    migrated = restored.positions["BTC/USDT"]
    assert migrated.method == "ORDER_BLOCK"
    assert migrated.trade_id.startswith("legacy-BTC/USDT")

    # A second same-symbol position can now be saved beside the migrated trade.
    restored.open_position(
        "BTC/USDT", Side.LONG, 101, 99,
        method="TRENDLINE", signal_sources=("TL",),
    )
    store.save_state(restored, [])
    reloaded, _ = store.load_state(DemoAccount())
    assert len(reloaded.open_positions) == 2
