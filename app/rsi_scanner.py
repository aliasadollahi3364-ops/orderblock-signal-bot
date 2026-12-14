"""Botkeep-only RSI Entry Engine ported from RSI Segnal.txt (Pine Script v6)."""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable

from app.demo import Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle

log = logging.getLogger(__name__)

RSI_LENGTH = 14
EXTREME_LOW = 23.0
EXTREME_HIGH = 80.0
ATR_LENGTH = 14
ATR_MULTIPLIER = 1.0
FINAL_RR = 5.0
TP1_R = 1.0
TP2_R = 2.0
TP1_FRACTION = 0.40
TP2_FRACTION = 0.30


def _candles_from_ohlcv(rows: list[list[float]]) -> list[Candle]:
    candles: list[Candle] = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            timestamp = int(row[0])
            values = [float(value) for value in row[1:6]]
            open_price, high, low, close, volume = values
            if not all(math.isfinite(value) for value in values):
                continue
            candles.append(Candle(timestamp, open_price, high, low, close, volume))
        except (TypeError, ValueError, OverflowError):
            continue
    # Keep one candle per timestamp and preserve chronological order.
    by_timestamp = {candle.timestamp: candle for candle in candles}
    return [by_timestamp[key] for key in sorted(by_timestamp)]


def rsi_series(closes: list[float], length: int = RSI_LENGTH) -> list[float | None]:
    """Wilder RSI, equivalent to ta.rsi(close, length) for ordinary price series."""
    result: list[float | None] = [None] * len(closes)
    if length < 1 or len(closes) <= length:
        return result

    changes = [closes[index] - closes[index - 1] for index in range(1, len(closes))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    average_gain = sum(gains[:length]) / length
    average_loss = sum(losses[:length]) / length

    def calculate(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        if gain == 0:
            return 0.0
        relative_strength = gain / loss
        return 100.0 - 100.0 / (1.0 + relative_strength)

    result[length] = calculate(average_gain, average_loss)
    for index in range(length + 1, len(closes)):
        change_index = index - 1
        average_gain = (average_gain * (length - 1) + gains[change_index]) / length
        average_loss = (average_loss * (length - 1) + losses[change_index]) / length
        result[index] = calculate(average_gain, average_loss)
    return result


def atr_series(candles: list[Candle], length: int = ATR_LENGTH) -> list[float | None]:
    """Wilder ATR, equivalent to ta.atr(length)."""
    result: list[float | None] = [None] * len(candles)
    if length < 1 or len(candles) < length:
        return result

    true_ranges: list[float] = []
    previous_close: float | None = None
    for candle in candles:
        true_range = candle.high - candle.low
        if previous_close is not None:
            true_range = max(
                true_range,
                abs(candle.high - previous_close),
                abs(candle.low - previous_close),
            )
        true_ranges.append(true_range)
        previous_close = candle.close

    current = sum(true_ranges[:length]) / length
    result[length - 1] = current
    for index in range(length, len(candles)):
        current = (current * (length - 1) + true_ranges[index]) / length
        result[index] = current
    return result


def ema_series(values: list[float | None], length: int = 9) -> list[float | None]:
    """Pine-style EMA used only for the informational RSI signal line."""
    result: list[float | None] = [None] * len(values)
    alpha = 2.0 / (length + 1.0)
    current: float | None = None
    for index, value in enumerate(values):
        if value is None:
            continue
        current = value if current is None else alpha * value + (1.0 - alpha) * current
        result[index] = current
    return result


class RsiEntryScanner:
    """Scan saved manual symbols on closed 15m candles and manage demo positions."""

    def __init__(
        self,
        market_data: Any,
        timeframe: str = "15m",
        notify: Callable[[str], None] | None = None,
    ):
        if timeframe != "15m":
            raise ValueError("Botkeep RSI Entry Engine is fixed to 15m.")
        self.market_data = market_data
        self.timeframe = timeframe
        self.timeframe_ms = 15 * 60 * 1000
        self.notify = notify or (lambda message: None)
        self._last_bar: dict[str, int] = {}

    def _notify_position_events(self, position: Any, events: list[dict], event_time: str) -> None:
        for event in events:
            event_type = str(event.get("type", ""))
            event_price = float(event.get("price", 0.0))
            record = {
                "symbol": position.symbol,
                "side": position.side.value,
                "trade_id": position.trade_id,
                "method": position.method,
                "time": event_time,
                "entry": position.entry,
                **event,
                "realized_pnl": position.realized_pnl,
            }
            runtime.closed_trade_events.append(record)

            if event_type in {"TP1", "TP2", "TP3"}:
                stage = {
                    "TP1": ("حد سود اول", "۴۰٪ حجم"),
                    "TP2": ("حد سود دوم", "۳۰٪ حجم"),
                    "TP3": ("حد سود سوم", "باقی‌مانده حجم"),
                }[event_type]
                self.notify(
                    f"🎯 {stage[0]} فعال شد | {position.symbol}\n"
                    f"جهت: {position.side.value}\nقیمت برخورد: {event_price:g}\n"
                    f"حجم بسته‌شده: {stage[1]}\n"
                    f"سود/زیان تحقق‌یافته: {position.realized_pnl:+.4f} USDT\n"
                    "حساب دمو؛ معاملات واقعی خاموش"
                )
            elif event_type in {"STOP", "BREAK_EVEN_STOP", "TP1_TRAILING_STOP"}:
                self.notify(
                    f"🛑 خروج از معامله | {position.symbol}\n"
                    f"نوع خروج: {event_type}\nقیمت: {event_price:g}\n"
                    f"سود/زیان تحقق‌یافته: {position.realized_pnl:+.4f} USDT\n"
                    "حساب دمو؛ معاملات واقعی خاموش"
                )

        if position.closed and events:
            final_event = events[-1]
            final_price = float(final_event.get("price", position.stop))
            runtime.closed_trade_events.append({
                "symbol": position.symbol,
                "side": position.side.value,
                "trade_id": position.trade_id,
                "method": position.method,
                "type": "POSITION_CLOSED",
                "exit_type": final_event.get("type", "CLOSED"),
                "entry": position.entry,
                "price": final_price,
                "opened_at": position.opened_at,
                "time": event_time,
                "realized_pnl": position.realized_pnl,
                "outcome": (
                    "WIN" if position.realized_pnl > 1e-9
                    else "LOSS" if position.realized_pnl < -1e-9
                    else "BREAKEVEN"
                ),
            })

        if events:
            runtime.persist_demo_state()

    def _manage_positions(self, symbol: str, candle: Candle) -> None:
        event_time = datetime.fromtimestamp(
            (candle.timestamp + self.timeframe_ms) / 1000,
            timezone.utc,
        ).isoformat()
        positions = list(runtime.account.positions_for_symbol(symbol, open_only=True))
        for position in positions:
            # Never test a position against the same candle that opened it.
            if position.opened_at == event_time:
                continue
            events = runtime.account.process_candle(
                high=candle.high,
                low=candle.low,
                symbol=symbol,
                trade_id=position.trade_id,
            )
            if events:
                self._notify_position_events(position, events, event_time)

    def _open_signal(
        self,
        symbol: str,
        side: str,
        candle: Candle,
        atr_value: float,
        rsi_value: float,
        signal_value: float | None,
    ) -> None:
        entry = candle.close
        risk_distance = atr_value * ATR_MULTIPLIER
        if not math.isfinite(risk_distance) or risk_distance <= 0:
            return

        direction = 1.0 if side == "BUY" else -1.0
        stop = entry - direction * risk_distance
        demo_side = Side.LONG if side == "BUY" else Side.SHORT
        event_time = datetime.fromtimestamp(
            (candle.timestamp + self.timeframe_ms) / 1000,
            timezone.utc,
        ).isoformat()

        try:
            position = runtime.account.open_position(
                symbol=symbol,
                side=demo_side,
                entry=entry,
                stop=stop,
                opened_at=event_time,
                risk_percent=1.0,
                risk_reward=FINAL_RR,
                method="RSI",
                signal_sources=("RSI",),
                tp1_fraction=TP1_FRACTION,
                tp2_fraction=TP2_FRACTION,
            )
            runtime.persist_demo_state()
            targets = (position.tp1, position.tp2, position.tp3)
            result = "معامله در حساب دمو ثبت شد."
        except ValueError as exc:
            targets = (
                entry + direction * risk_distance * TP1_R,
                entry + direction * risk_distance * TP2_R,
                entry + direction * risk_distance * FINAL_RR,
            )
            result = f"معامله دمو ثبت نشد: {exc}"

        signal_line = (
            f"\nخط سیگنال EMA9: {signal_value:.2f}"
            if signal_value is not None else ""
        )
        self.notify(
            f"📣 سیگنال RSI {side} | {symbol} | ۱۵ دقیقه\n"
            f"RSI: {rsi_value:.2f}{signal_line}\n"
            f"ورود: {entry:g}\nحد ضرر ATR(14) × 1: {stop:g}\n"
            f"TP1 (1R): {targets[0]:g} — ۴۰٪ حجم\n"
            f"TP2 (2R): {targets[1]:g} — ۳۰٪ حجم\n"
            f"TP3 (5R): {targets[2]:g} — ۳۰٪ حجم\n"
            f"{result}\nحساب دمو؛ معاملات واقعی خاموش"
        )
        runtime.signal_count += 1

    def scan_once(self) -> dict[str, int]:
        manual_symbols = list(dict.fromkeys(runtime.manual_symbols))
        open_symbols = list(dict.fromkeys(
            position.symbol for position in runtime.account.open_positions
        ))
        symbols = list(dict.fromkeys(manual_symbols + open_symbols))
        if not symbols:
            runtime.scanner_state = "WAITING_FOR_MANUAL_SYMBOLS"
            return {"symbols": 0, "signals": 0, "errors": 0}

        signals = 0
        errors = 0
        now_ms = int(time.time() * 1000)

        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, self.timeframe, 180)
                candles = _candles_from_ohlcv(rows)
                closed = [
                    candle for candle in candles
                    if candle.timestamp + self.timeframe_ms <= now_ms
                ]
                if not closed:
                    continue

                previous_cursor = self._last_bar.get(symbol)
                if previous_cursor is None:
                    # Do not generate stale historical entries after a restart.
                    self._last_bar[symbol] = closed[-1].timestamp
                    self._manage_positions(symbol, closed[-1])
                    continue

                new_indices = [
                    index for index, candle in enumerate(closed)
                    if candle.timestamp > previous_cursor
                ]
                if not new_indices:
                    continue

                closes = [candle.close for candle in closed]
                rsi_values = rsi_series(closes, RSI_LENGTH)
                atr_values = atr_series(closed, ATR_LENGTH)
                signal_values = ema_series(rsi_values, 9)

                for index in new_indices:
                    candle = closed[index]
                    self._manage_positions(symbol, candle)

                    if symbol not in manual_symbols or index < 1:
                        continue
                    previous_rsi = rsi_values[index - 1]
                    current_rsi = rsi_values[index]
                    atr_value = atr_values[index]
                    if (
                        previous_rsi is None
                        or current_rsi is None
                        or atr_value is None
                        or atr_value <= 0
                    ):
                        continue

                    side = None
                    if previous_rsi <= EXTREME_LOW and current_rsi > EXTREME_LOW:
                        side = "BUY"
                    elif previous_rsi >= EXTREME_HIGH and current_rsi < EXTREME_HIGH:
                        side = "SELL"

                    if side:
                        self._open_signal(
                            symbol,
                            side,
                            candle,
                            atr_value,
                            current_rsi,
                            signal_values[index],
                        )
                        signals += 1

                self._last_bar[symbol] = closed[-1].timestamp

            except Exception:
                errors += 1
                log.exception("Botkeep RSI scanner failed for %s", symbol)

        runtime.selected_symbols = list(manual_symbols)
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        return {"symbols": len(symbols), "signals": signals, "errors": errors}

    def run_forever(self, interval_seconds: int = 60) -> None:
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Botkeep 15m RSI scan completed: %s", summary)
            elapsed = time.monotonic() - started
            time.sleep(max(1, interval_seconds - elapsed))
