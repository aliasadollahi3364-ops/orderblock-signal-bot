"""Two-stage manual-symbol scanner: rank selected markets, then evaluate confirmed OBs.

The scanner is deliberately demo-only. It fetches public candles, never exchange
account data, and never submits orders.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable

from app.demo import Side
from app.market_data import MarketCandidate
from app.pending_limits import PendingStatus
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.strategy_pine_v6 import EarlyWarning, OrderBlockStrategy, Signal, StrategyConfig

log = logging.getLogger(__name__)
MS_15M = 15 * 60 * 1000
MS_4H = 4 * 60 * 60 * 1000


@dataclass(frozen=True)
class ScanSummary:
    markets_seen: int
    ob_candidates: int
    entry_candidates: int
    signals: int
    errors: int


def _to_candles(rows: list[list[float]]) -> list[Candle]:
    """Convert exchange OHLCV rows, ignoring malformed or invalid candles.

    Some Exchange markets can return zero, non-finite, or internally inconsistent
    OHLC values. One bad row must not abort screening for an entire symbol.
    """
    result = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            timestamp = int(row[0])
            open_price, high, low, close, volume = map(float, row[1:6])
            values = (open_price, high, low, close, volume)
            if not all(math.isfinite(value) for value in values):
                continue
            if min(open_price, high, low, close) <= 0 or volume < 0:
                continue
            if high < max(open_price, close, low) or low > min(open_price, close, high):
                continue
            result.append(Candle(
                timestamp=timestamp, open=open_price, high=high,
                low=low, close=close, volume=volume,
            ))
        except (TypeError, ValueError, OverflowError):
            continue
    return sorted({bar.timestamp: bar for bar in result}.values(), key=lambda bar: bar.timestamp)


def _ordered_feed(
    engine: OrderBlockStrategy,
    bars4: list[Candle],
    bars15: list[Candle],
    since_timestamp: int | None = None,
    position_open: bool = False,
    entry_timeframe_ms: int = entry_timeframe_ms,
) -> tuple[list[Signal], EarlyWarning | None]:
    """Replay closed candles chronologically and emit only the latest closed entry-timeframe bar."""
    events: list[tuple[int, int, Candle]] = []
    events.extend((bar.timestamp + MS_4H, 1, bar) for bar in bars4)
    events.extend((bar.timestamp + entry_timeframe_ms, 0, bar) for bar in bars15)
    # The entry candle ending at the 4H boundary belongs to prior HTF context;
    # apply the newly confirmed 4H candle to the next entry-timeframe candle.
    events.sort(key=lambda event: (event[0], event[1]))
    now_ms = int(time.time() * 1000)
    completed_entry_bars = [bar for bar in bars15 if bar.timestamp + entry_timeframe_ms <= now_ms]
    if not completed_entry_bars:
        return [], None
    latest_bar_timestamp = completed_entry_bars[-1].timestamp
    new_signals: list[Signal] = []
    latest_new_warning = None
    for close_time, kind, bar in events:
        if close_time > now_ms:
            continue
        if kind == 1:
            engine.on_4h_close(bar)
            continue
        # Signals are actionable only on the latest closed candle at scan time.
        # Older candles are replayed to rebuild strategy state, never emitted late.
        is_new_bar = (
            bar.timestamp == latest_bar_timestamp
            and (since_timestamp is None or latest_bar_timestamp > since_timestamp)
        )
        candle_signals = engine.on_15m_close_all(
            bar, allow_entries=not (position_open and is_new_bar)
        )
        if is_new_bar:
            new_signals.extend(candle_signals or [])
            warning = engine.last_early_warning
            if warning is not None and warning.timestamp == bar.timestamp:
                latest_new_warning = warning
    return new_signals, latest_new_warning


def _closed_trade_record(position, event_time: str, trade_events: list[dict]) -> dict:
    """Create one final summary only after every part of a demo position is closed."""
    final_event = trade_events[-1] if trade_events else {}
    pnl = float(position.realized_pnl)
    outcome = "WIN" if pnl > 1e-9 else "LOSS" if pnl < -1e-9 else "BREAKEVEN"
    return {
        "symbol": position.symbol, "side": position.side.value,
        "trade_id": position.trade_id, "method": position.method,
        "type": "POSITION_CLOSED",
        "exit_type": final_event.get("type", "CLOSED"),
        "entry": position.entry,
        "price": float(final_event.get("price", position.stop)),
        "opened_at": position.opened_at, "time": event_time,
        "realized_pnl": pnl, "outcome": outcome,
    }


def _active_ob_distance(engine: OrderBlockStrategy, price: float) -> float | None:
    """Backward-compatible price-normalized distance helper used by existing tests."""
    zones = [ob for ob in engine.order_blocks if ob.active and not ob.used]
    if not zones:
        return None

    def distance(ob):
        if ob.bottom <= price <= ob.top:
            return 0.0
        return min(abs(price - ob.top), abs(price - ob.bottom)) / max(price, 1e-12)

    return min(distance(ob) for ob in zones)


def _active_ob_distance_atr(
    engine: OrderBlockStrategy, price: float, min_score: float,
) -> float | None:
    """Return distance to the nearest active, unused, sufficiently strong 4H OB in ATR units."""
    atr = engine._atr4_value
    if atr is None or atr <= 0 or price <= 0:
        return None
    distances = []
    for ob in engine.order_blocks:
        if not ob.active or ob.used or ob.score < min_score:
            continue
        distance = 0.0 if ob.bottom <= price <= ob.top else (
            min(abs(price - ob.top), abs(price - ob.bottom)) / atr
        )
        distances.append(distance)
    return min(distances) if distances else None


def _strategy_config_for_entry_timeframe(
    config: StrategyConfig, tick_size: float, entry_timeframe: str,
) -> StrategyConfig:
    """Match Pine tfScale: preserve 15m wait durations when running on 5m."""
    if entry_timeframe not in {"5m", "15m"}:
        raise ValueError("Entry timeframe must be 5m or 15m.")
    scale = 3 if entry_timeframe == "5m" else 1
    return replace(
        config,
        min_tick=tick_size,
        reversal_setup_max_wait=config.reversal_setup_max_wait * scale,
        trendline_pullback_max_wait=config.trendline_pullback_max_wait * scale,
    )


def _scan_interval_seconds(distance_atr: float | None, entry_timeframe_ms: int = MS_15M) -> int:
    """Near OB: every entry candle; medium: every 2; far/no OB: every 4."""
    if distance_atr is not None and distance_atr <= 0.75:
        return entry_timeframe_ms // 1000
    if distance_atr is not None and distance_atr <= 1.5:
        return 2 * entry_timeframe_ms // 1000
    return 4 * entry_timeframe_ms // 1000


class AutomaticScanner:
    def __init__(
        self,
        market_data: Any,
        strategy_config: StrategyConfig | None = None,
        universe_limit: int = 500,
        candidate_limit: int = 60,
        on_signal: Callable[[Signal], None] | None = None,
        on_early_warning: Callable[[EarlyWarning], None] | None = None,
        on_trade_event: Callable[[dict], None] | None = None,
        on_pending_event: Callable[[dict], None] | None = None,
        entry_timeframe: str = "15m",
    ):
        if universe_limit < 1 or candidate_limit < 1:
            raise ValueError("Scanner limits must be positive.")
        if entry_timeframe not in {"5m", "15m"}:
            raise ValueError("Entry timeframe must be 5m or 15m.")
        self.entry_timeframe = entry_timeframe
        self.entry_timeframe_ms = int(entry_timeframe[:-1]) * 60 * 1000
        self.market_data = market_data
        self.strategy_config = strategy_config or StrategyConfig()
        self.universe_limit = universe_limit
        self.candidate_limit = candidate_limit
        self.on_signal = on_signal
        self.on_early_warning = on_early_warning
        self.on_trade_event = on_trade_event
        self.on_pending_event = on_pending_event
        self._last_demo_bar: dict[str, int] = {}
        self._last_signal_bar: dict[tuple[str, str], int] = {}
        self._last_early_warning_bar: dict[str, int] = {}
        self._last_strategy_eval_at: dict[str, float] = {}
        self._last_strategy_bar: dict[str, int] = {}
        self._selected: list[str] = []

    def _cancel_remaining_pending(self, symbol: str, timestamp: int, reason: str,
                                  *, persist: bool = True, notify: bool = True) -> list[Any]:
        """Cancel unfilled legs; callers may defer persistence/notifications for an atomic exit snapshot."""
        cancelled = runtime.pending_limits.cancel(symbol, timestamp, reason)
        if not cancelled:
            return []
        if persist:
            runtime.persist_pending_limits()
        if notify:
            self._notify_pending_cancellations(symbol, timestamp, cancelled)
        return cancelled

    def _notify_pending_cancellations(self, symbol: str, timestamp: int,
                                      cancelled: list[Any]) -> None:
        event_time = datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat()
        for item in cancelled:
            if self.on_pending_event:
                self.on_pending_event({
                    "symbol": symbol, "side": item.side,
                    "type": "LIMIT_CANCELLED", "leg": item.leg_number,
                    "price": item.price, "time": event_time,
                    "reason": item.reason,
                })

    def scan_once(self) -> ScanSummary:
        runtime.scanner_state = "SCANNING_MARKETS"
        runtime.last_scan_at = datetime.now(timezone.utc)
        entry_timeframe = self.entry_timeframe
        entry_timeframe_ms = self.entry_timeframe_ms
        errors = 0
        # Read the latest persisted Telegram settings once per scan cycle.
        strategy_config = runtime.strategy_config or self.strategy_config
        # Manual-only mode: never download or select the exchange-wide market universe.
        # The scanner evaluates only symbols explicitly saved through Telegram /add.
        manual_markets: list[Any] = []
        for requested in list(runtime.manual_symbols):
            try:
                manual_markets.append(self.market_data.resolve_manual_symbol(requested))
            except Exception:
                errors += 1
                log.warning("Manual symbol unavailable on configured exchange: %s", requested)
        markets = manual_markets

        # Replay every newly closed entry-timeframe candle for pending setups in chronological
        # order. Looking only at the latest candle can miss a limit touch when
        # scans are delayed or the process was temporarily offline.
        now_ms = int(time.time() * 1000)
        for symbol, setup in list(runtime.pending_limits.setups.items()):
            position = runtime.account.get_open_position(symbol, "ORDER_BLOCK")
            if not setup.active and (position is None or position.closed):
                continue
            try:
                lookback = max(40, setup.expires_after_bars + 3)
                rows = self.market_data.fetch_ohlcv(symbol, entry_timeframe, lookback)
                bars = _to_candles(rows)
                for bar in bars:
                    close_time = bar.timestamp + entry_timeframe_ms
                    event_time = datetime.fromtimestamp(
                        close_time / 1000, timezone.utc
                    ).isoformat()
                    if close_time > now_ms:
                        continue
                    if setup.last_processed_bar is not None and close_time <= setup.last_processed_bar:
                        continue
                    if close_time <= setup.created_at:
                        continue

                    pending_events = runtime.pending_limits.process_candle(
                        symbol, close_time, bar.high, bar.low, bar.close
                    )
                    if pending_events:
                        runtime.persist_pending_limits()
                    filled_this_bar = any(
                        event.status == "FILLED" for event in pending_events
                    )
                    for pending_event in pending_events:
                        event_time = datetime.fromtimestamp(
                            close_time / 1000, timezone.utc
                        ).isoformat()
                        if pending_event.status == "FILLED":
                            side = Side.LONG if pending_event.side == "BUY" else Side.SHORT
                            try:
                                position = runtime.account.add_limit_fill(
                                    symbol, side, pending_event.price, setup.stop,
                                    opened_at=event_time,
                                    leg_number=pending_event.leg_number,
                                    risk_reward=runtime.strategy_config.risk_reward,
                                )
                                runtime.closed_trade_events.append({
                                    "symbol": symbol, "side": side.value, "type": "LIMIT_FILLED",
                                    "leg": pending_event.leg_number, "price": pending_event.price,
                                    "time": event_time, "realized_pnl": position.realized_pnl,
                                    "average_entry": position.entry, "margin_allocated": position.margin_allocated,
                                    "tp1": position.tp1, "tp2": position.tp2, "tp3": position.tp3,
                                })
                                runtime.persist_demo_state()
                                record = {
                                    "symbol": symbol, "side": pending_event.side,
                                    "type": "LIMIT_FILLED", "leg": pending_event.leg_number,
                                    "price": pending_event.price, "time": event_time,
                                    "realized_pnl": position.realized_pnl,
                                    "average_entry": position.entry, "margin_allocated": position.margin_allocated,
                                    "tp1": position.tp1, "tp2": position.tp2, "tp3": position.tp3,
                                }
                            except ValueError as exc:
                                # Do not announce a fill the demo ledger rejected.
                                leg = next(x for x in setup.limits if x.number == pending_event.leg_number)
                                leg.status = PendingStatus.CANCELLED
                                leg.cancelled_at = close_time
                                leg.cancel_reason = f"ثبت دمو ناموفق: {exc}"
                                runtime.persist_pending_limits()
                                record = {
                                    "symbol": symbol, "side": pending_event.side,
                                    "type": "LIMIT_CANCELLED", "leg": pending_event.leg_number,
                                    "price": pending_event.price, "time": event_time,
                                    "reason": leg.cancel_reason,
                                }
                        else:
                            record = {
                                "symbol": symbol, "side": pending_event.side,
                                "type": "LIMIT_CANCELLED", "leg": pending_event.leg_number,
                                "price": pending_event.price, "time": event_time,
                                "reason": pending_event.reason,
                            }
                        if self.on_pending_event:
                            self.on_pending_event(record)

                    # A filled leg becomes a demo position at this candle's
                    # limit price. Manage it on this and each subsequent closed
                    # candle, with the demo ledger's conservative stop priority.
                    position = runtime.account.get_open_position(symbol, "ORDER_BLOCK")
                    if position is not None and not position.closed:
                        trade_events = runtime.account.process_candle(
                            high=bar.high, low=bar.low, symbol=symbol,
                            trade_id=position.trade_id,
                            allow_targets=not filled_this_bar,
                        )
                        trade_records = []
                        for event in trade_events:
                            record = {
                                "symbol": symbol, "side": position.side.value,
                                "trade_id": position.trade_id, "method": position.method,
                                "time": event_time, "entry": position.entry, **event,
                                "realized_pnl": position.realized_pnl,
                            }
                            runtime.closed_trade_events.append(record)
                            trade_records.append(record)
                            if event.get("type") in {"TP1", "TP2", "TP3"} and self.on_trade_event:
                                self.on_trade_event(record)
                        close_record = None
                        if position.closed and trade_events:
                            close_record = _closed_trade_record(position, event_time, trade_events)
                            runtime.closed_trade_events.append(close_record)
                        cancelled_legs = []
                        if position.closed:
                            cancelled_legs = self._cancel_remaining_pending(
                                symbol, close_time,
                                "پوزیشن دمو بسته شد؛ لیمیت باقیمانده دیگر معتبر نیست",
                                persist=False, notify=False,
                            )
                        elif any(event.get("type") in {"TP1", "TP2", "TP3"} for event in trade_events):
                            cancelled_legs = self._cancel_remaining_pending(
                                symbol, close_time,
                                "هدف سود فعال شد؛ ورود عمیق‌تر برای همین معامله لغو شد",
                                persist=False, notify=False,
                            )
                        # Persist exit accounting and cancellation of the deeper
                        # entry leg in the same SQLite transaction before notifying.
                        if trade_events or cancelled_legs:
                            runtime.persist_demo_state()
                        if close_record is not None and self.on_trade_event:
                            self.on_trade_event(close_record)
                        if cancelled_legs:
                            self._notify_pending_cancellations(symbol, close_time, cancelled_legs)

                    # Persist the candle cursor even when no pending event fired,
                    # so a restart cannot replay an already-managed OHLC range.
                    runtime.persist_pending_limits()
                    if position is not None:
                        self._last_demo_bar[position.trade_id] = bar.timestamp
            except Exception:
                errors += 1
                log.exception("Pending limit processing failed for %s", symbol)

        # Evaluate every manually added symbol. Do not require an active OB here:
        # a valid trendline setup on the configured entry timeframe is independent.
        market_cache: dict[str, tuple[list[Candle], list[Candle], float, StrategyConfig, float | None, int]] = {}
        selected_markets: list[MarketCandidate] = []
        ob_candidate_count = 0
        radar_snapshot: dict[str, dict[str, Any]] = {}
        now_ms = int(time.time() * 1000)
        for market in markets[:self.candidate_limit]:
            try:
                bars4 = _to_candles(self.market_data.fetch_ohlcv(market.symbol, "4h", 220))
                if len(bars4) < 30:
                    continue
                symbol_config = _strategy_config_for_entry_timeframe(
                    strategy_config, market.tick_size, entry_timeframe,
                )
                htf_engine = OrderBlockStrategy(market.symbol, symbol_config)
                for bar in bars4:
                    if bar.timestamp + MS_4H <= now_ms:
                        htf_engine.on_4h_close(bar)
                ob_candidate_count += sum(
                    1 for ob in htf_engine.order_blocks
                    if ob.active and not ob.used and ob.score >= symbol_config.min_ob_score
                )
                last_price = market.last_price
                if last_price is None or last_price <= 0:
                    last_price = next((
                        bar.close for bar in reversed(bars4)
                        if bar.timestamp + MS_4H <= now_ms
                    ), None)
                if last_price is None or last_price <= 0:
                    continue
                distance_atr = _active_ob_distance_atr(
                    htf_engine, last_price, symbol_config.min_ob_score,
                )
                scan_interval = _scan_interval_seconds(distance_atr, entry_timeframe_ms)
                selected_markets.append(market)
                market_cache[market.symbol] = (
                    bars4, [], last_price, symbol_config, distance_atr, scan_interval,
                )
                if distance_atr is not None and distance_atr <= 0.75:
                    nearest = min(
                        (
                            ob for ob in htf_engine.order_blocks
                            if ob.active and not ob.used and ob.score >= symbol_config.min_ob_score
                        ),
                        key=lambda ob: (
                            0.0 if ob.bottom <= last_price <= ob.top else
                            min(abs(last_price - ob.top), abs(last_price - ob.bottom))
                            / max(htf_engine._atr4_value or 1.0, 1e-12)
                        ),
                        default=None,
                    )
                    if nearest is not None:
                        radar_snapshot[market.symbol] = {
                            "symbol": market.symbol,
                            "side": "BUY" if nearest.direction > 0 else "SELL",
                            "price": float(last_price),
                            "top": float(nearest.top),
                            "bottom": float(nearest.bottom),
                            "distance_atr": float(distance_atr),
                            "score": float(nearest.score),
                            "origin_time": int(nearest.origin_time),
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        }
            except Exception:
                errors += 1
                log.exception("4h screening failed for %s", market.symbol)

        signals: list[Signal] = []
        runtime.scanner_state = f"SCANNING_{entry_timeframe.upper()}"
        now_monotonic = time.monotonic()
        for market in selected_markets:
            try:
                cache = market_cache[market.symbol]
                bars4, _, _, symbol_config, distance_atr, scan_interval = cache
                last_eval = self._last_strategy_eval_at.get(market.symbol)
                if last_eval is not None and now_monotonic - last_eval < scan_interval:
                    continue

                bars15 = _to_candles(self.market_data.fetch_ohlcv(market.symbol, entry_timeframe, 3520))
                engine = OrderBlockStrategy(market.symbol, symbol_config)
                previous_bar = self._last_strategy_bar.get(market.symbol)
                candle_signals, early_warning = _ordered_feed(
                    engine, bars4, bars15, since_timestamp=previous_bar,
                    position_open=False, entry_timeframe_ms=entry_timeframe_ms,
                )
                completed_bars = [bar for bar in bars15 if bar.timestamp + entry_timeframe_ms <= now_ms]
                if completed_bars:
                    self._last_strategy_bar[market.symbol] = completed_bars[-1].timestamp
                    self._last_strategy_eval_at[market.symbol] = now_monotonic
                log.debug(
                    "Strategy scan %s: OB distance=%s ATR, interval=%ss",
                    market.symbol,
                    "none" if distance_atr is None else f"{distance_atr:.2f}",
                    scan_interval,
                )
                if (early_warning is not None and
                        self._last_early_warning_bar.get(early_warning.symbol) != early_warning.timestamp):
                    self._last_early_warning_bar[early_warning.symbol] = early_warning.timestamp
                    if self.on_early_warning:
                        self.on_early_warning(early_warning)
                for signal in candle_signals:
                    side = Side.LONG if signal.side == "BUY" else Side.SHORT
                    if not runtime.account.can_open_signal(
                        signal.symbol, side, signal.method, signal.signal_sources,
                    ):
                        continue
                    signal_key = (signal.symbol, signal.method)
                    if self._last_signal_bar.get(signal_key) == signal.timestamp:
                        continue
                    self._last_signal_bar[signal_key] = signal.timestamp
                    signals.append(signal)
                    if self.on_signal:
                        self.on_signal(signal)
            except Exception:
                errors += 1
                log.exception("%s strategy evaluation failed for %s", entry_timeframe, market.symbol)

        # The former standalone radar now feeds the main scanner's priority tiers.
        # Keep /radar informational, but do not run a second market-data polling loop.
        runtime.radar_watchlist = radar_snapshot

        # Fetch each symbol candle once, then advance every independent trade ledger.
        open_by_symbol: dict[str, list] = {}
        for position in list(runtime.account.open_positions):
            open_by_symbol.setdefault(position.symbol, []).append(position)
        for symbol, positions in open_by_symbol.items():
            try:
                rows = self.market_data.fetch_ohlcv(symbol, entry_timeframe, 2)
                bars = _to_candles(rows)
                if not bars:
                    continue
                now_ms = int(time.time() * 1000)
                bar = next((item for item in reversed(bars)
                            if item.timestamp + entry_timeframe_ms <= now_ms), None)
                if bar is None:
                    continue
                event_time = datetime.fromtimestamp((bar.timestamp + entry_timeframe_ms) / 1000, timezone.utc).isoformat()
                close_time = bar.timestamp + entry_timeframe_ms
                for position in positions:
                    # Per-trade candle cursor: a pending OB position may already
                    # have been managed in the pending-setup replay above.
                    if self._last_demo_bar.get(position.trade_id) == bar.timestamp:
                        continue
                    # Do not evaluate a newly opened trade against its entry candle;
                    # older trades on this symbol still advance independently.
                    if position.opened_at == event_time:
                        self._last_demo_bar[position.trade_id] = bar.timestamp
                        continue
                    events = runtime.account.process_candle(
                        high=bar.high, low=bar.low, symbol=symbol,
                        trade_id=position.trade_id,
                    )
                    for event in events:
                        record = {
                            "symbol": symbol,
                            "side": position.side.value,
                            "trade_id": position.trade_id,
                            "method": position.method,
                            "time": event_time,
                            "entry": position.entry,
                            **event,
                            "realized_pnl": position.realized_pnl,
                        }
                        runtime.closed_trade_events.append(record)
                        if event.get("type") in {"TP1", "TP2", "TP3"} and self.on_trade_event:
                            self.on_trade_event(record)
                    close_record = None
                    if position.closed and events:
                        close_record = _closed_trade_record(position, event_time, events)
                        runtime.closed_trade_events.append(close_record)
                    cancelled_legs = []
                    # Pending limit legs belong to the OB setup, not to unrelated
                    # Trendline/RSI trades on the same market.
                    if position.legs and position.closed:
                        cancelled_legs = self._cancel_remaining_pending(
                            symbol, close_time,
                            "پوزیشن دمو بسته شد؛ لیمیت باقیمانده دیگر معتبر نیست",
                            persist=False, notify=False,
                        )
                    elif position.legs and any(event.get("type") in {"TP1", "TP2", "TP3"} for event in events):
                        cancelled_legs = self._cancel_remaining_pending(
                            symbol, close_time,
                            "هدف سود فعال شد؛ ورود عمیق‌تر برای همین معامله لغو شد",
                            persist=False, notify=False,
                        )
                    if close_record is not None and self.on_trade_event:
                        self.on_trade_event(close_record)
                    if cancelled_legs:
                        self._notify_pending_cancellations(symbol, close_time, cancelled_legs)
                    if events or cancelled_legs:
                        runtime.persist_demo_state()
                    self._last_demo_bar[position.trade_id] = bar.timestamp
            except Exception:
                errors += 1
                log.exception("Demo position management failed for %s", symbol)

        self._selected = [market.symbol for market in selected_markets]
        runtime.selected_symbols = list(self._selected)
        runtime.signal_count += len(signals)
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if not errors else "RUNNING_WITH_ERRORS"
        return ScanSummary(len(markets), ob_candidate_count, len(selected_markets), len(signals), errors)

    def run_forever(self, interval_seconds: int = 60) -> None:
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Scan completed: %s", summary)
            time.sleep(max(1, interval_seconds - (time.monotonic() - started)))


def open_demo_from_signal(signal: Signal, entry_timeframe_ms: int = MS_15M):
    """Open a risk-sized internal demo position with the Pine final target; no exchange orders."""
    side = Side.LONG if signal.side == "BUY" else Side.SHORT
    try:
        entry_time = datetime.fromtimestamp((signal.timestamp + entry_timeframe_ms) / 1000, timezone.utc).isoformat()
        position = runtime.account.open_position(
            signal.symbol, side, signal.entry, signal.stop, opened_at=entry_time,
            risk_percent=runtime.strategy_config.risk_percent * signal.risk_multiplier,
            risk_reward=signal.risk_reward, method=signal.method,
            signal_sources=signal.signal_sources,
        )
        runtime.persist_demo_state()
        return position
    except ValueError as exc:
        log.info("Demo entry skipped for %s: %s", signal.symbol, exc)
        return None
