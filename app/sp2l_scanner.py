"""Botkeep-only SP2L scanner: 1H/2H/3H/4H spike setups, confirmed 15m entries."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

from app.demo import Side
from app.runtime import runtime
from app.sp2l_strategy import (
    ENTRY_MS, HTF_MS, aggregate_hourly, closed_rows, select_signal,
)
from app.strategy_pine_v6 import Candle

log = logging.getLogger(__name__)
METHOD = "SP2L"


def _candles(rows: list[list[float]]) -> list[Candle]:
    result = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            result.append(Candle(int(row[0]), *map(float, row[1:6])))
        except (TypeError, ValueError, OverflowError):
            continue
    return sorted({x.timestamp: x for x in result}.values(), key=lambda x: x.timestamp)


class SP2LScanner:
    def __init__(self, market_data: Any, notify_signal: Callable[[dict], None],
                 notify_event: Callable[[dict], None] | None = None):
        self.market_data = market_data
        self.notify_signal = notify_signal
        self.notify_event = notify_event or (lambda _: None)
        self._last_managed_bar: dict[str, int] = {}
        self._last_scan_bar: dict[str, int] = {}
        self._tick_sizes: dict[str, float] = {}

    def _manage_positions(self, symbol: str, bars: list[Candle]) -> None:
        if not bars:
            return
        last = self._last_managed_bar.get(symbol)
        if last is None:
            # Preserve existing positions across restart; begin management from
            # the next newly closed 15m candle instead of replaying old ranges.
            self._last_managed_bar[symbol] = bars[-1].timestamp
            return
        for bar in bars:
            if bar.timestamp <= last:
                continue
            for position in runtime.account.positions_for_symbol(symbol, open_only=True):
                events = runtime.account.process_candle(
                    bar.high, bar.low, symbol=symbol, trade_id=position.trade_id
                )
                for item in events:
                    event_time = datetime.fromtimestamp(
                        (bar.timestamp + ENTRY_MS) / 1000, timezone.utc
                    ).isoformat()
                    record = {
                        "symbol": symbol, "side": position.side.value,
                        "trade_id": position.trade_id, "method": position.method,
                        "type": item["type"], "price": float(item["price"]),
                        "entry": position.entry, "time": event_time,
                        "realized_pnl": float(position.realized_pnl),
                    }
                    if position.closed:
                        record.update({
                            "type": "POSITION_CLOSED",
                            "exit_type": item["type"],
                            "outcome": "WIN" if position.realized_pnl > 1e-9
                            else "LOSS" if position.realized_pnl < -1e-9 else "BREAKEVEN",
                        })
                    runtime.closed_trade_events.append(record)
                    if position.method == METHOD:
                        self.notify_event(record)
                    runtime.persist_demo_state()
            last = bar.timestamp
        self._last_managed_bar[symbol] = last

    def scan_once(self) -> dict[str, int]:
        now_ms = int(time.time() * 1000)
        runtime.scanner_state = "SCANNING_SP2L"
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.selected_symbols = list(runtime.manual_symbols)
        stats = {"symbols": 0, "signals": 0, "opened": 0, "errors": 0}
        for requested in list(runtime.manual_symbols):
            try:
                market = self.market_data.resolve_manual_symbol(requested)
                symbol = market.symbol
                self._tick_sizes[symbol] = market.tick_size
                rows15 = closed_rows(
                    self.market_data.fetch_ohlcv(symbol, "15m", 1000), ENTRY_MS, now_ms
                )
                bars15 = _candles(rows15)
                if not bars15:
                    continue
                stats["symbols"] += 1
                self._manage_positions(symbol, bars15)

                latest_ts = bars15[-1].timestamp
                if self._last_scan_bar.get(symbol) == latest_ts:
                    continue
                self._last_scan_bar[symbol] = latest_ts
                if runtime.account.open_positions:
                    continue

                rows1h = closed_rows(
                    self.market_data.fetch_ohlcv(symbol, "1h", 1000),
                    HTF_MS["1h"], now_ms,
                )
                htf = {"1h": _candles(rows1h)}
                for hours in (2, 3, 4):
                    htf[f"{hours}h"] = aggregate_hourly(rows1h, hours)
                signal = select_signal(symbol, bars15, htf, market.tick_size)
                if signal is None or signal.timestamp != latest_ts:
                    continue
                stats["signals"] += 1
                runtime.signal_count += 1
                signal_id = f"SP2L:{symbol}:{signal.timeframe}:{signal.timestamp}:{signal.side}"
                store = runtime.storage
                if store is not None and not store.claim_signal_notification(
                    signal_id, datetime.fromtimestamp(
                        (signal.timestamp + ENTRY_MS) / 1000, timezone.utc
                    ).isoformat()
                ):
                    continue
                try:
                    position = runtime.account.open_position(
                        symbol=symbol,
                        side=Side.LONG if signal.side == "BUY" else Side.SHORT,
                        entry=signal.entry,
                        stop=signal.stop,
                        opened_at=datetime.fromtimestamp(
                            (signal.timestamp + ENTRY_MS) / 1000, timezone.utc
                        ).isoformat(),
                        risk_percent=1.0,
                        risk_reward=1.0,
                        method=METHOD,
                        signal_sources=(METHOD,),
                        tp1_fraction=0.999,
                        tp2_fraction=0.0005,
                    )
                    position.single_target = True
                    position.tp1 = position.tp2 = position.tp3 = signal.target
                    runtime.persist_demo_state()
                    self._last_managed_bar[symbol] = signal.timestamp
                    stats["opened"] += 1
                    payload = {
                        "symbol": symbol, "side": signal.side, "entry": signal.entry,
                        "stop": signal.stop, "target": signal.target,
                        "timeframe": signal.timeframe, "time": datetime.fromtimestamp(
                            (signal.timestamp + ENTRY_MS) / 1000, timezone.utc
                        ).isoformat(), "demo_registered": True,
                        "risk_percent": 1.0, "risk_reward": 1.0,
                    }
                    self.notify_signal(payload)
                except ValueError as exc:
                    log.warning("SP2L demo entry rejected for %s: %s", symbol, exc)
                    if store is not None:
                        store.mark_signal_opened(signal_id)
                    self.notify_signal({
                        "symbol": symbol, "side": signal.side, "entry": signal.entry,
                        "stop": signal.stop, "target": signal.target,
                        "timeframe": signal.timeframe, "time": datetime.fromtimestamp(
                            (signal.timestamp + ENTRY_MS) / 1000, timezone.utc
                        ).isoformat(), "demo_registered": False,
                        "reason": str(exc),
                    })
            except Exception:
                stats["errors"] += 1
                log.exception("SP2L scan failed for requested symbol %s", requested)
        runtime.scanner_state = "WAITING_FOR_NEXT_15M_CLOSE"
        return stats

    def run_forever(self, interval_seconds: int = 60) -> None:
        while True:
            stats = self.scan_once()
            log.info("SP2L scan complete: %s", stats)
            time.sleep(max(10, interval_seconds))
