"""Shared runtime state for API, Telegram, scanner and persistence."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.demo import DemoAccount
from app.strategy_pine_v6 import StrategyConfig
from app.pending_limits import PendingLimitBook, PendingStatus


@dataclass
class BotRuntime:
    account: DemoAccount = field(default_factory=DemoAccount)
    # SP2L owns a completely separate ledger and SQLite database from IFVG.
    sp2l_account: DemoAccount = field(default_factory=DemoAccount)
    sp2l_closed_trade_events: list[dict[str, Any]] = field(default_factory=list)
    sp2l_storage: Any = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    scanner_state: str = "NOT_STARTED"
    last_scan_at: datetime | None = None
    selected_symbols: list[str] = field(default_factory=list)
    manual_symbols: list[str] = field(default_factory=list)
    signal_count: int = 0
    seen_signal_ids: set[str] = field(default_factory=set)
    opened_signal_ids: set[str] = field(default_factory=set)
    closed_trade_events: list[dict[str, Any]] = field(default_factory=list)
    storage: Any = None
    market_symbol_resolver: Any = None
    strategy_config: StrategyConfig = field(default_factory=StrategyConfig)
    ifvg_settings: dict[str, bool] = field(default_factory=lambda: {
        "use_ifvg": True,
        "use_ob_retest": True,
        "use_ema": False,
        "use_rsi": True,
        "use_adx": True,
        "near_ob": True,
        "use_quality_filter": True,
        "use_engulf": True,
        "use_pin": True,
        "ob_need_fvg": True,
        "ob_need_sweep": False,
        "ob_first_only": True,
    })
    pending_limits: PendingLimitBook = field(default_factory=PendingLimitBook)
    # Separate informational 4H OB proximity list; never used by entry execution.
    radar_watchlist: dict[str, dict[str, Any]] = field(default_factory=dict)
    market_context: dict[str, Any] = field(default_factory=dict)
    crypto_news: list[dict[str, Any]] = field(default_factory=list)
    # Independent Upbit/Binance spread-alert engine; never opens demo positions.
    yek_kimchi_enabled: bool = True
    yek_kimchi_latest: dict[str, dict[str, Any]] = field(default_factory=dict)
    yek_kimchi_last_scan_at: str | None = None

    def _pending_fills_reconciled(self) -> bool:
        # A candle can fill both limits at once. The book marks both FILLED
        # before the scanner books each demo leg, so never persist a partial
        # account snapshot against a book that already records both fills.
        for symbol, setup in self.pending_limits.setups.items():
            matching_positions = [
                p for p in self.account.positions_for_symbol(symbol)
                if p.legs and self.account._source_keys(p.method, p.signal_sources) & {"OB"}
            ]
            position = matching_positions[-1] if matching_positions else None
            persisted_legs = position.legs if position else []
            for pending_leg in setup.limits:
                if pending_leg.status is not PendingStatus.FILLED:
                    continue
                matching = any(
                    int(leg.get("number", -1)) == pending_leg.number
                    and abs(float(leg.get("entry", 0.0)) - pending_leg.price)
                    <= max(abs(pending_leg.price), 1.0) * 1e-10
                    for leg in persisted_legs
                )
                if not matching:
                    return False
        return True

    def persist_demo_state(self) -> None:
        if self.storage is None or not self._pending_fills_reconciled():
            return
        save_snapshot = getattr(self.storage, "save_runtime_state", None)
        if save_snapshot is not None:
            save_snapshot(self.account, self.closed_trade_events, self.pending_limits)
        else:
            self.storage.save_state(self.account, self.closed_trade_events)

    def persist_sp2l_state(self) -> None:
        if self.sp2l_storage is not None:
            self.sp2l_storage.save_state(self.sp2l_account, self.sp2l_closed_trade_events)

    def persist_pending_limits(self) -> None:
        if self.storage is None or not self._pending_fills_reconciled():
            # Do not commit a FILLED marker until every corresponding demo leg
            # has been booked. The next successful snapshot writes both tables.
            return
        save_snapshot = getattr(self.storage, "save_runtime_state", None)
        if save_snapshot is not None:
            save_snapshot(self.account, self.closed_trade_events, self.pending_limits)
        else:
            self.storage.save_pending_setups(self.pending_limits)


runtime = BotRuntime()
