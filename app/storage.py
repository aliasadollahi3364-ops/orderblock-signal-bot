"""Atomic SQLite persistence for the internal demo account."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.demo import DemoAccount, DemoPosition, Side
from app.strategy_pine_v6 import StrategyConfig
from app.pending_limits import PendingLimit, PendingLimitBook, PendingSetup, PendingStatus


class SQLiteStore:
    """Persist the complete demo ledger in one SQLite transaction per snapshot."""

    def __init__(self, database_path: str):
        self.database_path = database_path
        if database_path != ":memory:":
            Path(database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS demo_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_balance REAL NOT NULL,
                    margin_per_trade REAL NOT NULL,
                    leverage REAL NOT NULL,
                    fee_rate REAL NOT NULL,
                    balance REAL NOT NULL
                )
            """)
            position_columns = db.execute("PRAGMA table_info(demo_positions)").fetchall()
            if position_columns and any(row["name"] == "symbol" and row["pk"] for row in position_columns):
                legacy_rows = db.execute("SELECT symbol, payload FROM demo_positions").fetchall()
                db.execute("ALTER TABLE demo_positions RENAME TO demo_positions_legacy")
                db.execute("""
                    CREATE TABLE demo_positions (
                        trade_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        payload TEXT NOT NULL
                    )
                """)
                for row in legacy_rows:
                    payload = json.loads(row["payload"])
                    trade_id = str(payload.get("trade_id") or f"legacy-{row['symbol']}")
                    payload["trade_id"] = trade_id
                    payload.setdefault("method", "ORDER_BLOCK")
                    payload.setdefault("signal_sources", [])
                    db.execute(
                        "INSERT INTO demo_positions(trade_id, symbol, payload) VALUES (?, ?, ?)",
                        (trade_id, row["symbol"], json.dumps(payload, separators=(",", ":"))),
                    )
                db.execute("DROP TABLE demo_positions_legacy")
            elif not position_columns:
                db.execute("""
                    CREATE TABLE demo_positions (
                        trade_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        payload TEXT NOT NULL
                    )
                """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_demo_positions_symbol ON demo_positions(symbol)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS scanner_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS demo_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    payload TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS pending_setups (
                    symbol TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS notification_outbox (
                    event_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending
                ON notification_outbox(delivered_at, created_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS emitted_signals (
                    signal_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    opened INTEGER NOT NULL DEFAULT 0
                )
            """)
            # SP2L setup lifecycle is isolated from IFVG settings and ledger.
            db.execute("""
                CREATE TABLE IF NOT EXISTS sp2l_active_setups (
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(symbol, timeframe)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sp2l_spike_cursors (
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    spike_time INTEGER NOT NULL,
                    PRIMARY KEY(symbol, timeframe)
                )
            """)
            # Existing claims predate demo-open tracking. Treat them as already
            # handled so a deployment cannot reopen old, completed signals.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(emitted_signals)")}
            if "opened" not in columns:
                db.execute(
                    "ALTER TABLE emitted_signals ADD COLUMN opened INTEGER NOT NULL DEFAULT 1"
                )

    @staticmethod
    def _position_payload(position: DemoPosition) -> dict[str, Any]:
        data = asdict(position)
        data["side"] = position.side.value
        return data

    @staticmethod
    def _pending_rows(book: PendingLimitBook) -> list[tuple[str, str]]:
        rows = []
        for symbol, setup in book.setups.items():
            payload = {
                "symbol": setup.symbol, "side": setup.side,
                "created_at": setup.created_at,
                "expires_after_bars": setup.expires_after_bars,
                "invalidation": setup.invalidation, "stop": setup.stop,
                "ob_top": setup.ob_top, "ob_bottom": setup.ob_bottom,
                "last_processed_bar": setup.last_processed_bar,
                "limits": [{
                    "number": leg.number, "price": leg.price,
                    "status": leg.status.value, "filled_at": leg.filled_at,
                    "cancelled_at": leg.cancelled_at,
                    "cancel_reason": leg.cancel_reason,
                } for leg in setup.limits],
            }
            rows.append((symbol, json.dumps(payload, separators=(",", ":"))))
        return rows

    @staticmethod
    def _write_account(db, account: DemoAccount, events: list[dict[str, Any]]) -> None:
        db.execute("""
            INSERT INTO demo_account
                (id, initial_balance, margin_per_trade, leverage, fee_rate, balance)
            VALUES (1, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                initial_balance=excluded.initial_balance,
                margin_per_trade=excluded.margin_per_trade,
                leverage=excluded.leverage,
                fee_rate=excluded.fee_rate,
                balance=excluded.balance
        """, (
            account.initial_balance, account.margin_per_trade, account.leverage,
            account.fee_rate, float(account.balance or 0.0),
        ))
        db.execute("DELETE FROM demo_positions")
        db.executemany(
            "INSERT INTO demo_positions(trade_id, symbol, payload) VALUES (?, ?, ?)",
            [(pos.trade_id, pos.symbol, json.dumps(SQLiteStore._position_payload(pos), separators=(",", ":")))
             for pos in account.positions.values()],
        )
        db.execute("DELETE FROM demo_events")
        db.executemany(
            "INSERT INTO demo_events(payload) VALUES (?)",
            [(json.dumps(event, separators=(",", ":"), default=str),) for event in events],
        )

    def save_state(self, account: DemoAccount, events: list[dict[str, Any]]) -> None:
        """Replace the account snapshot and event history atomically."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._write_account(db, account, events)

    def reset_demo_state(self, account: DemoAccount) -> None:
        """Reset only the demo ledger/history; keep scanner settings and manual symbols."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._write_account(db, account, [])
            db.execute("DELETE FROM notification_outbox")

    def save_runtime_state(self, account: DemoAccount, events: list[dict[str, Any]],
                           book: PendingLimitBook) -> None:
        """Atomically persist fills, positions, replay cursor and pending-leg states."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")

            # Enqueue trade lifecycle events in the same SQLite transaction
            # as the account snapshot. Hashes make repeated snapshots idempotent.
            old_event_signatures = {
                hashlib.sha256(json.dumps(
                    json.loads(row["payload"]), sort_keys=True,
                    separators=(",", ":"), default=str,
                ).encode("utf-8")).hexdigest()
                for row in db.execute("SELECT payload FROM demo_events")
            }
            # Only full position closures generate a final performance alert.
            # Partial TP1/TP2 milestones remain in the ledger but are not sent as
            # completed-trade reports.
            notify_types = {"LIMIT_FILLED", "POSITION_CLOSED"}
            for event in events:
                if event.get("type") not in notify_types:
                    continue
                signature = hashlib.sha256(json.dumps(
                    event, sort_keys=True, separators=(",", ":"), default=str,
                ).encode("utf-8")).hexdigest()
                if signature in old_event_signatures:
                    continue  # Do not replay pre-outbox history after migration.
                payload = json.dumps(
                    {"kind": "trade", "event": event},
                    sort_keys=True, separators=(",", ":"), default=str,
                )
                event_id = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                db.execute(
                    "INSERT OR IGNORE INTO notification_outbox"
                    "(event_id, payload, created_at) VALUES (?, ?, ?)",
                    (event_id, payload, str(event.get("time", ""))),
                )

            old_pending = {}
            for row in db.execute("SELECT symbol, payload FROM pending_setups"):
                old_data = json.loads(row["payload"])
                for leg in old_data.get("limits", []):
                    old_pending[(row["symbol"], int(leg["number"]))] = leg.get("status")

            new_pending_rows = self._pending_rows(book)
            for symbol, raw_payload in new_pending_rows:
                setup_data = json.loads(raw_payload)
                for leg in setup_data.get("limits", []):
                    key = (symbol, int(leg["number"]))
                    if leg.get("status") != PendingStatus.CANCELLED.value:
                        continue
                    if old_pending.get(key) == PendingStatus.CANCELLED.value:
                        continue
                    event = {
                        "symbol": symbol, "side": setup_data.get("side"),
                        "type": "LIMIT_CANCELLED", "leg": leg["number"],
                        "price": leg["price"],
                        "time": leg.get("cancelled_at") or setup_data.get("created_at"),
                        "reason": leg.get("cancel_reason") or "نامشخص",
                    }
                    payload = json.dumps(
                        {"kind": "pending", "event": event},
                        sort_keys=True, separators=(",", ":"), default=str,
                    )
                    event_id = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                    db.execute(
                        "INSERT OR IGNORE INTO notification_outbox"
                        "(event_id, payload, created_at) VALUES (?, ?, ?)",
                        (event_id, payload, str(event.get("time", ""))),
                    )

            self._write_account(db, account, events)
            db.execute("DELETE FROM pending_setups")
            db.executemany(
                "INSERT INTO pending_setups(symbol, payload) VALUES (?, ?)",
                new_pending_rows,
            )

    def load_sp2l_scanner_state(self) -> tuple[list[dict[str, Any]], dict[tuple[str, str], int]]:
        """Load active SP2L setups and last-seen spike cursors from its own database."""
        with self._connect() as db:
            setups = []
            for row in db.execute(
                "SELECT symbol, timeframe, payload FROM sp2l_active_setups"
            ):
                try:
                    payload = json.loads(row["payload"])
                    if isinstance(payload, dict):
                        setups.append({
                            "symbol": row["symbol"],
                            "timeframe": row["timeframe"],
                            "payload": payload,
                        })
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
            cursors = {
                (row["symbol"], row["timeframe"]): int(row["spike_time"])
                for row in db.execute(
                    "SELECT symbol, timeframe, spike_time FROM sp2l_spike_cursors"
                )
            }
            return setups, cursors

    def save_sp2l_scanner_state(
        self,
        setups: dict[tuple[str, str], Any],
        spike_cursors: dict[tuple[str, str], int],
    ) -> None:
        """Atomically replace only SP2L setup/cursor state in the SP2L database."""
        setup_rows = []
        for (symbol, timeframe), setup in setups.items():
            payload = asdict(setup)
            setup_rows.append((
                symbol, timeframe,
                json.dumps(payload, separators=(",", ":"), allow_nan=False),
            ))
        cursor_rows = [
            (symbol, timeframe, int(spike_time))
            for (symbol, timeframe), spike_time in spike_cursors.items()
        ]
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM sp2l_active_setups")
            db.executemany(
                "INSERT INTO sp2l_active_setups(symbol, timeframe, payload) VALUES (?, ?, ?)",
                setup_rows,
            )
            db.execute("DELETE FROM sp2l_spike_cursors")
            db.executemany(
                "INSERT INTO sp2l_spike_cursors(symbol, timeframe, spike_time) VALUES (?, ?, ?)",
                cursor_rows,
            )

    def claim_signal_notification(self, signal_id: str, created_at: str) -> bool:
        """Atomically claim a signal key so one candle can notify only once, across restarts."""
        with self._connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO emitted_signals(signal_id, created_at) VALUES (?, ?)",
                (signal_id, created_at),
            )
            return cursor.rowcount == 1

    def signal_was_opened(self, signal_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT opened FROM emitted_signals WHERE signal_id=?",
                (signal_id,),
            ).fetchone()
            return bool(row["opened"]) if row is not None else False

    def mark_signal_opened(self, signal_id: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE emitted_signals SET opened=1 WHERE signal_id=?",
                (signal_id,),
            )

    def load_notification_outbox(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id, payload FROM notification_outbox "
                "WHERE delivered_at IS NULL ORDER BY created_at, event_id LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
            return [
                {"event_id": row["event_id"], **json.loads(row["payload"])}
                for row in rows
            ]

    def mark_notification_delivered(self, event_id: str, delivered_at: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE notification_outbox SET delivered_at=? "
                "WHERE event_id=? AND delivered_at IS NULL",
                (delivered_at, event_id),
            )

    def save_ifvg_settings(self, settings: dict[str, Any]) -> None:
        """Persist Botkeep IFVG filter switches independently from legacy strategy settings."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO scanner_settings(key, value) VALUES ('ifvg_settings', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(settings, separators=(",", ":")),),
            )

    def load_ifvg_settings(self, defaults: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM scanner_settings WHERE key='ifvg_settings'"
            ).fetchone()
            if row is None:
                return dict(defaults)
            try:
                saved = json.loads(row["value"])
                if not isinstance(saved, dict):
                    return dict(defaults)
                # Ignore unknown keys and keep defaults for newly introduced controls.
                return {**defaults, **{
                    key: value for key, value in saved.items()
                    if key in defaults and isinstance(value, bool)
                }}
            except (TypeError, ValueError, json.JSONDecodeError):
                return dict(defaults)

    def save_yek_kimchi_enabled(self, enabled: bool) -> None:
        """Persist the independent Yek Kimchi alert-engine switch."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO scanner_settings(key, value) VALUES ('yek_kimchi_enabled', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(bool(enabled)),),
            )

    def load_yek_kimchi_enabled(self, default: bool = True) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM scanner_settings WHERE key='yek_kimchi_enabled'"
            ).fetchone()
            if row is None:
                return bool(default)
            try:
                return bool(json.loads(row["value"]))
            except (TypeError, ValueError, json.JSONDecodeError):
                return bool(default)

    def save_manual_symbols(self, symbols: list[str]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO scanner_settings(key, value) VALUES ('manual_symbols', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(sorted(set(symbols))),),
            )

    def load_manual_symbols(self) -> list[str]:
        with self._connect() as db:
            row = db.execute("SELECT value FROM scanner_settings WHERE key='manual_symbols'").fetchone()
            return json.loads(row["value"]) if row else []

    def save_strategy_config(self, config: StrategyConfig) -> None:
        values = asdict(config)
        values["use_trailing_stop"] = False
        with self._connect() as db:
            db.execute(
                "INSERT INTO scanner_settings(key, value) VALUES ('strategy_config', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(values, separators=(",", ":")),),
            )

    def load_strategy_config(self) -> StrategyConfig:
        with self._connect() as db:
            row = db.execute("SELECT value FROM scanner_settings WHERE key='strategy_config'").fetchone()
            if row is None:
                return StrategyConfig()
            try:
                values = json.loads(row["value"])
                if "ob_atr_len" not in values or "enable_trendline_signals" not in values or "min_ob_score" not in values:
                    return StrategyConfig()
                allowed = set(StrategyConfig.__dataclass_fields__)
                values = {key: value for key, value in values.items() if key in allowed}
                values["use_trailing_stop"] = False
                return StrategyConfig(**values)
            except (TypeError, ValueError, json.JSONDecodeError):
                return StrategyConfig()

    def load_state(self, default_account: DemoAccount) -> tuple[DemoAccount, list[dict[str, Any]]]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM demo_account WHERE id=1").fetchone()
            if row is None:
                return default_account, []
            account = DemoAccount(
                initial_balance=row["initial_balance"],
                margin_per_trade=row["margin_per_trade"],
                leverage=row["leverage"],
                fee_rate=row["fee_rate"],
                balance=row["balance"],
            )
            for item in db.execute("SELECT payload FROM demo_positions ORDER BY rowid"):
                data = json.loads(item["payload"])
                data["side"] = Side(data["side"])
                data["signal_sources"] = tuple(data.get("signal_sources", ()))
                position = DemoPosition(**data)
                account.positions[position.trade_id] = position
            events = [
                json.loads(item["payload"])
                for item in db.execute("SELECT payload FROM demo_events ORDER BY id")
            ]
            return account, events

    def save_pending_setups(self, book: PendingLimitBook) -> None:
        """Persist pending setups atomically, including completed/cancelled leg states."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM pending_setups")
            db.executemany(
                "INSERT INTO pending_setups(symbol, payload) VALUES (?, ?)",
                self._pending_rows(book),
            )

    def load_pending_setups(self) -> PendingLimitBook:
        """Restore pending setups after a process restart."""
        book = PendingLimitBook()
        with self._connect() as db:
            for row in db.execute("SELECT payload FROM pending_setups ORDER BY rowid"):
                data = json.loads(row["payload"])
                legs = [PendingLimit(
                    number=item["number"], price=item["price"],
                    status=PendingStatus(item["status"]),
                    filled_at=item.get("filled_at"),
                    cancelled_at=item.get("cancelled_at"),
                    cancel_reason=item.get("cancel_reason"),
                ) for item in data.pop("limits")]
                setup = PendingSetup(limits=legs, **data)
                book.setups[setup.symbol] = setup
        return book
