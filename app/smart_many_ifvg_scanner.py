"""Smart Many IFVG Sniper scanner for Botkeep.

Faithful Python port of the uploaded Pine v6 IFVG engine.
Confirmed 15m candles only; demo ledger only; three-stage exits are managed
by the existing Botkeep trade-management rules.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from app.demo import Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle

log = logging.getLogger(__name__)

TIMEFRAME = "15m"
TF_MS = 900_000

# Defaults copied from Smart Many Pine source.
MAX_HIDDEN_FVG = 120
MAX_FVG_AGE = 60
MIN_GAP_TICKS = 0
ATR_LEN = 14
SL_ATR_MULT = 1.5
ENTRY_MODE = "IFVG Line"                 # IFVG Line | Confirmation Close
LINE_PRICE_MODE = "Broken Boundary"     # Broken Boundary | Confirmation Close | Midpoint
FILTER_MODE = "Balanced"                # Off | Loose | Balanced | Strict | Custom
CUSTOM_MIN_GAP_ATR = 0.25
CUSTOM_MIN_BODY_RATIO = 0.50
CUSTOM_MIN_RANGE_ATR = 0.60
CUSTOM_BREAK_ATR = 0.05
TP_R = (1.0, 2.0, 3.0)
METHOD = "SMART_MANY_IFVG"

FILTERS = {
    "Off": (0.0, 0.0, 0.0, 0.0),
    "Loose": (0.15, 0.40, 0.40, 0.00),
    "Balanced": (0.25, 0.50, 0.60, 0.05),
    "Strict": (0.40, 0.60, 0.85, 0.10),
}


@dataclass
class FVG:
    top: float
    bottom: float
    direction: int
    age: int
    gap_atr: float
    body_ratio: float
    range_atr: float


@dataclass
class TradeState:
    direction: int
    entry: float
    stop: float
    tp1: float
    tp2: float
    tp3: float
    source: str
    opened_at: str
    tp1_hit: bool = False
    tp2_hit: bool = False


@dataclass
class SymbolState:
    last_bar: int | None = None
    bars: list[Candle] = field(default_factory=list)
    hidden: list[FVG] = field(default_factory=list)
    trade: TradeState | None = None
    wins: int = 0
    losses: int = 0
    blocked: int = 0
    filtered_ifvg: int = 0


def _tr(bars: list[Candle], i: int) -> float:
    candle = bars[i]
    if i == 0:
        return candle.high - candle.low
    previous_close = bars[i - 1].close
    return max(
        candle.high - candle.low,
        abs(candle.high - previous_close),
        abs(candle.low - previous_close),
    )


def _rma(values: list[float], length: int) -> list[float]:
    result = [float("nan")] * len(values)
    if len(values) < length:
        return result
    current = sum(values[:length]) / length
    result[length - 1] = current
    for i in range(length, len(values)):
        current = (current * (length - 1) + values[i]) / length
        result[i] = current
    return result


def _atr_series(bars: list[Candle], length: int = ATR_LEN) -> list[float]:
    return _rma([_tr(bars, i) for i in range(len(bars))], length)


class SmartManyIFVGScanner:
    """IFVG-only scanner using the Smart Many Pine rules on confirmed 15m bars."""

    def __init__(
        self,
        market_data: Any,
        timeframe: str = TIMEFRAME,
        notify: Callable[[str], None] | None = None,
        notify_signal: Callable[[dict], None] | None = None,
        filter_mode: str = FILTER_MODE,
        entry_mode: str = ENTRY_MODE,
        line_price_mode: str = LINE_PRICE_MODE,
    ):
        if timeframe != TIMEFRAME:
            raise ValueError("Botkeep Smart Many IFVG engine is fixed to confirmed 15m candles.")
        if filter_mode not in (*FILTERS, "Custom"):
            raise ValueError("Unsupported Smart Many IFVG filter mode.")
        if entry_mode not in ("IFVG Line", "Confirmation Close"):
            raise ValueError("Unsupported IFVG entry mode.")
        if line_price_mode not in ("Broken Boundary", "Confirmation Close", "Midpoint"):
            raise ValueError("Unsupported IFVG line price mode.")
        self.market_data = market_data
        self.timeframe = timeframe
        self.notify = notify or (lambda _: None)
        self.notify_signal = notify_signal
        self.filter_mode = filter_mode
        self.entry_mode = entry_mode
        self.line_price_mode = line_price_mode
        self.states: dict[str, SymbolState] = {}

    def _thresholds(self) -> tuple[float, float, float, float]:
        if self.filter_mode == "Custom":
            return (
                CUSTOM_MIN_GAP_ATR, CUSTOM_MIN_BODY_RATIO,
                CUSTOM_MIN_RANGE_ATR, CUSTOM_BREAK_ATR,
            )
        return FILTERS[self.filter_mode]

    def _line_price(self, top: float, bottom: float, confirm_close: float, direction: int) -> float:
        if self.line_price_mode == "Confirmation Close":
            return confirm_close
        if self.line_price_mode == "Midpoint":
            return (top + bottom) / 2.0
        return top if direction == 1 else bottom

    def _ifvg_step(self, state: SymbolState, candle: Candle, idx: int, atr: float):
        if not math.isfinite(atr) or atr <= 0:
            return None

        # Match Pine: age existing FVGs first, then expire old structures.
        for item in state.hidden:
            item.age += 1
        state.hidden = [item for item in state.hidden if item.age <= MAX_FVG_AGE]

        history = state.bars
        candle_range = max(candle.high - candle.low, 1e-12)
        body_ratio = abs(candle.close - candle.open) / candle_range
        range_atr_ratio = candle_range / atr
        min_gap = MIN_GAP_TICKS * 0.0  # Pine default is zero ticks; exchange tick is not required.

        if idx >= 2:
            old = history[idx - 2]
            # Pine raw bullish FVG: low > high[2].
            if candle.low > old.high and candle.low - old.high >= min_gap:
                state.hidden.append(FVG(
                    candle.low, old.high, 1, 0,
                    (candle.low - old.high) / atr, body_ratio, range_atr_ratio,
                ))
            # Pine raw bearish FVG: high < low[2].
            if candle.high < old.low and old.low - candle.high >= min_gap:
                state.hidden.append(FVG(
                    old.low, candle.high, -1, 0,
                    (old.low - candle.high) / atr, body_ratio, range_atr_ratio,
                ))

        state.hidden = state.hidden[-MAX_HIDDEN_FVG:]
        min_gap_atr, min_body, min_range, break_buffer_atr = self._thresholds()
        clean_break_buffer = atr * break_buffer_atr
        detected = None

        # Pine checks newest stored FVG first and consumes one inversion per candle.
        for index in range(len(state.hidden) - 1, -1, -1):
            fvg = state.hidden[index]
            bullish = fvg.direction == -1 and candle.close > fvg.top + clean_break_buffer
            bearish = fvg.direction == 1 and candle.close < fvg.bottom - clean_break_buffer
            if not (bullish or bearish):
                continue

            quality_pass = (
                self.filter_mode == "Off"
                or (
                    fvg.gap_atr >= min_gap_atr
                    and fvg.body_ratio >= min_body
                    and fvg.range_atr >= min_range
                )
            )
            if quality_pass:
                direction = 1 if bullish else -1
                detected = {
                    "top": fvg.top,
                    "bottom": fvg.bottom,
                    "confirm_close": candle.close,
                    "direction": direction,
                }
            else:
                state.filtered_ifvg += 1
            state.hidden.pop(index)
            break

        if detected is None:
            return None

        direction = int(detected["direction"])
        line_price = self._line_price(
            float(detected["top"]), float(detected["bottom"]),
            float(detected["confirm_close"]), direction,
        )
        entry = (
            float(detected["confirm_close"])
            if self.entry_mode == "Confirmation Close"
            else line_price
        )
        stop_distance = atr * SL_ATR_MULT
        stop = entry - direction * stop_distance
        return {
            "direction": direction,
            "source": "SMART MANY IFVG",
            "entry": entry,
            "stop": stop,
        }

    def _emit_signal(self, symbol: str, signal: dict, when: str, registered: bool) -> None:
        direction = int(signal["direction"])
        entry, stop = float(signal["entry"]), float(signal["stop"])
        risk = abs(entry - stop)
        payload = {
            "symbol": symbol,
            "side": "BUY" if direction == 1 else "SELL",
            "entry": entry,
            "stop": stop,
            "tp1": entry + direction * risk * TP_R[0],
            "tp2": entry + direction * risk * TP_R[1],
            "tp3": entry + direction * risk * TP_R[2],
            "source": str(signal.get("source", "SMART MANY IFVG")),
            "timeframe": self.timeframe,
            "time": when,
            "demo_registered": registered,
        }
        if self.notify_signal:
            self.notify_signal(payload)
        else:
            self.notify(
                f"🚨 سیگنال {payload['source']} | {payload['side']} | {symbol} | ۱۵ دقیقه\n"
                f"ورود: {entry:g}\nحد ضرر: {stop:g}\n"
                f"TP1: {payload['tp1']:g}\nTP2: {payload['tp2']:g}\nTP3: {payload['tp3']:g}\n"
                + ("معامله دمو ثبت شد؛ معاملات واقعی خاموش" if registered
                   else "معامله دمو ثبت نشد؛ معاملات واقعی خاموش")
            )

    def _close_demo(self, symbol: str, trade: TradeState, price: float, when: str, kind: str):
        position = runtime.account.get_open_position(symbol, METHOD)
        if position:
            runtime.account._close_fraction(position, 1.0, price)
            if kind == "TP3":
                position.tp3_done = True
            position.closed = True
        runtime.closed_trade_events.append({
            "symbol": symbol,
            "side": "BUY" if trade.direction == 1 else "SELL",
            "method": METHOD,
            "type": "POSITION_CLOSED",
            "exit_type": kind,
            "entry": trade.entry,
            "price": price,
            "opened_at": trade.opened_at,
            "time": when,
            "realized_pnl": position.realized_pnl if position else 0.0,
            "outcome": (
                "WIN" if (position.realized_pnl > 0 if position else kind == "TP3")
                else "LOSS" if (position.realized_pnl < 0 if position else kind != "TP3")
                else "BREAKEVEN"
            ),
        })
        runtime.persist_demo_state()

    def _manage_trade(self, symbol: str, state: SymbolState, candle: Candle, when: str):
        trade = state.trade
        if trade is None or (trade.opened_at and when <= trade.opened_at):
            return
        position = runtime.account.get_open_position(symbol, METHOD)
        if position is None or position.closed:
            state.trade = None
            return

        long_side = trade.direction == 1
        stop_hit = candle.low <= trade.stop if long_side else candle.high >= trade.stop
        hit1 = candle.high >= trade.tp1 if long_side else candle.low <= trade.tp1
        hit2 = candle.high >= trade.tp2 if long_side else candle.low <= trade.tp2
        hit3 = candle.high >= trade.tp3 if long_side else candle.low <= trade.tp3

        # Conservative rule: protective SL wins if SL and a target share one candle.
        if stop_hit:
            exit_price = trade.stop
            stop_kind = (
                "TP1_TRAILING_STOP" if trade.tp2_hit
                else "BREAK_EVEN_STOP" if trade.tp1_hit
                else "SL"
            )
            self._close_demo(symbol, trade, exit_price, when, stop_kind)
            if stop_kind == "SL":
                state.losses += 1
            else:
                state.wins += 1
            state.trade = None
            stop_label = "حد ضرر اولیه" if stop_kind == "SL" else "حد ضرر متحرک"
            self.notify(
                f"🛑 {stop_label} فعال شد | {symbol}\nمنبع: {trade.source}\n"
                f"ورود: {trade.entry:g}\nخروج: {exit_price:g}\n"
                "حجم بسته‌شده: تمام حجم باقی‌مانده\nحساب دمو؛ معاملات واقعی خاموش"
            )
            return

        if not trade.tp1_hit and hit1:
            closed_qty = runtime.account._close_fraction(position, 1.0 / 3.0, trade.tp1)
            trade.tp1_hit = True
            position.tp1_done = True
            position.stop = position.entry
            trade.stop = position.entry
            runtime.closed_trade_events.append({
                "symbol": symbol, "side": "BUY" if long_side else "SELL",
                "method": METHOD, "type": "TP1_PARTIAL",
                "price": trade.tp1, "entry": trade.entry, "time": when,
                "quantity_closed": closed_qty, "quantity_remaining": position.quantity_remaining,
                "stop_after": trade.stop, "realized_pnl": position.realized_pnl,
            })
            runtime.persist_demo_state()
            self.notify(
                f"🎯 TP1 | {symbol} | قیمت: {trade.tp1:g}\n"
                f"بسته‌شده: {closed_qty:.8g} (۳۳٪ حجم اولیه)\n"
                f"باقی‌مانده: {position.quantity_remaining:.8g}\n"
                f"حد ضرر جدید: سر‌به‌سر {trade.stop:g}\nحساب دمو"
            )
            moved_stop_hit = candle.low <= trade.stop if long_side else candle.high >= trade.stop
            if moved_stop_hit:
                self._close_demo(symbol, trade, trade.stop, when, "BREAK_EVEN_STOP")
                state.trade = None
                self.notify(f"🛡 حد ضرر سر‌به‌سر فعال شد | {symbol}\nخروج باقی‌مانده: {trade.stop:g}\nحساب دمو")
            return

        if trade.tp1_hit and not trade.tp2_hit and hit2:
            closed_qty = runtime.account._close_fraction(position, 1.0 / 3.0, trade.tp2)
            trade.tp2_hit = True
            position.tp2_done = True
            position.stop = trade.tp1
            trade.stop = trade.tp1
            runtime.closed_trade_events.append({
                "symbol": symbol, "side": "BUY" if long_side else "SELL",
                "method": METHOD, "type": "TP2_PARTIAL",
                "price": trade.tp2, "entry": trade.entry, "time": when,
                "quantity_closed": closed_qty, "quantity_remaining": position.quantity_remaining,
                "stop_after": trade.stop, "realized_pnl": position.realized_pnl,
            })
            runtime.persist_demo_state()
            self.notify(
                f"🎯 TP2 | {symbol} | قیمت: {trade.tp2:g}\n"
                f"بسته‌شده: {closed_qty:.8g} (۳۳٪ حجم اولیه)\n"
                f"باقی‌مانده: {position.quantity_remaining:.8g}\n"
                f"حد ضرر جدید: TP1 = {trade.stop:g}\nحساب دمو"
            )
            moved_stop_hit = candle.low <= trade.stop if long_side else candle.high >= trade.stop
            if moved_stop_hit:
                self._close_demo(symbol, trade, trade.stop, when, "TP1_TRAILING_STOP")
                state.trade = None
                self.notify(f"🔒 حد ضرر متحرک فعال شد | {symbol}\nخروج باقی‌مانده: {trade.stop:g}\nحساب دمو")
            return

        if trade.tp2_hit and hit3:
            self._close_demo(symbol, trade, trade.tp3, when, "TP3")
            state.wins += 1
            state.trade = None
            self.notify(
                f"🏆 TP3 تکمیل شد | {symbol}\nمنبع: {trade.source}\n"
                f"ورود: {trade.entry:g}\nخروج: {trade.tp3:g}\n"
                "تمام حجم باقی‌مانده بسته شد؛ حساب دمو"
            )

    def _manage_legacy(self, symbol: str, candle: Candle, when: str):
        for position in list(runtime.account.positions_for_symbol(symbol, open_only=True)):
            if position.method == METHOD or (position.opened_at and when <= position.opened_at):
                continue
            events = runtime.account.process_candle(
                high=candle.high, low=candle.low, symbol=symbol, trade_id=position.trade_id
            )
            for event in events:
                runtime.closed_trade_events.append({
                    "symbol": symbol, "side": position.side.value, "trade_id": position.trade_id,
                    "method": position.method, "time": when, "entry": position.entry,
                    **event, "realized_pnl": position.realized_pnl,
                })
                self.notify(
                    f"📊 مدیریت معامله قدیمی دمو | {symbol}\n"
                    f"رویداد: {event.get('type')} | قیمت: {event.get('price', 0):g}\n"
                    "معاملات واقعی خاموش"
                )
                if position.closed:
                    runtime.closed_trade_events.append({
                        "symbol": symbol, "side": position.side.value, "trade_id": position.trade_id,
                        "method": position.method, "type": "POSITION_CLOSED",
                        "exit_type": event.get("type"), "entry": position.entry,
                        "price": event.get("price", position.stop), "opened_at": position.opened_at,
                        "time": when, "realized_pnl": position.realized_pnl,
                        "outcome": "WIN" if position.realized_pnl > 0 else "LOSS" if position.realized_pnl < 0 else "BREAKEVEN",
                    })
            if events:
                runtime.persist_demo_state()

    def _open_demo(self, symbol: str, signal: dict, when: str) -> bool:
        direction = int(signal["direction"])
        entry = float(signal["entry"])
        stop = float(signal["stop"])
        risk = abs(entry - stop)
        side = Side.LONG if direction == 1 else Side.SHORT
        try:
            # Preserve the previous maximum 1% risk and adapt quantity to free margin.
            account = runtime.account
            free_margin = float(account.free_margin)
            balance = float(account.balance or 0.0)
            leverage = float(account.leverage)
            fee_rate = float(account.fee_rate)
            if free_margin <= 0 or balance <= 0 or leverage <= 0 or entry <= 0 or risk <= 0:
                raise ValueError("No usable free demo margin for a risk-sized position.")
            margin_budget = free_margin / (1.0 + leverage * fee_rate)
            affordable_risk_cash = margin_budget * leverage * risk / entry
            affordable_risk_percent = affordable_risk_cash / balance * 100.0
            effective_risk_percent = min(1.0, affordable_risk_percent)
            if effective_risk_percent <= 0:
                raise ValueError("No usable free demo margin for a risk-sized position.")
            runtime.account.open_position(
                symbol=symbol, side=side, entry=entry, stop=stop, opened_at=when,
                risk_percent=effective_risk_percent, risk_reward=3.0, method=METHOD,
                signal_sources=(METHOD,), tp1_fraction=1.0 / 3.0, tp2_fraction=1.0 / 3.0,
            )
        except ValueError as exc:
            failed_signal = dict(signal)
            failed_signal["source"] = f"{signal.get('source', METHOD)} | معامله دمو ثبت نشد: {exc}"
            self._emit_signal(symbol, failed_signal, when, False)
            return False

        state = self.states[symbol]
        state.trade = TradeState(
            direction, entry, stop,
            entry + direction * risk * TP_R[0],
            entry + direction * risk * TP_R[1],
            entry + direction * risk * TP_R[2],
            str(signal["source"]), when,
        )
        runtime.signal_count += 1
        runtime.persist_demo_state()
        self._emit_signal(symbol, signal, when, True)
        return True

    def scan_once(self) -> dict[str, int]:
        manual = list(dict.fromkeys(runtime.manual_symbols))
        open_symbols = list(dict.fromkeys(p.symbol for p in runtime.account.open_positions))
        symbols = list(dict.fromkeys(manual + open_symbols))
        if not symbols:
            runtime.scanner_state = "WAITING_FOR_MANUAL_SYMBOLS"
            return {"symbols": 0, "signals": 0, "errors": 0}

        now = int(time.time() * 1000)
        signals = errors = 0
        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, self.timeframe, 260)
                candles = []
                for row in rows:
                    if len(row) < 6 or int(row[0]) + TF_MS > now:
                        continue
                    try:
                        candles.append(Candle(
                            int(row[0]), float(row[1]), float(row[2]), float(row[3]),
                            float(row[4]), float(row[5] or 0),
                        ))
                    except (ValueError, TypeError):
                        continue
                candles = sorted(
                    {bar.timestamp: bar for bar in candles}.values(),
                    key=lambda bar: bar.timestamp,
                )
                if not candles:
                    continue

                state = self.states.setdefault(symbol, SymbolState())
                new_candles = [
                    candle for candle in candles
                    if state.last_bar is None or candle.timestamp > state.last_bar
                ]
                if not new_candles:
                    continue

                for candle in new_candles:
                    state.bars.append(candle)
                    # Keep enough history for ATR warm-up while hidden FVG age is tracked separately.
                    if len(state.bars) > 1000:
                        state.bars = state.bars[-1000:]
                    atr_values = _atr_series(state.bars)
                    idx = len(state.bars) - 1
                    atr = atr_values[idx]
                    when = datetime.fromtimestamp(
                        (candle.timestamp + TF_MS) / 1000, timezone.utc
                    ).isoformat()

                    persisted = runtime.account.get_open_position(symbol, METHOD)
                    legacy_open = [
                        position for position in runtime.account.positions_for_symbol(symbol, open_only=True)
                        if position.method != METHOD
                    ]
                    existed = state.trade is not None or bool(legacy_open)
                    if state.trade is None and persisted:
                        direction = 1 if persisted.side is Side.LONG else -1
                        state.trade = TradeState(
                            direction, persisted.entry, persisted.stop,
                            persisted.tp1, persisted.tp2, persisted.tp3,
                            persisted.method, persisted.opened_at or when,
                            persisted.tp1_done, persisted.tp2_done,
                        )
                        existed = True

                    is_latest = candle.timestamp == candles[-1].timestamp
                    signal = self._ifvg_step(state, candle, idx, atr)
                    if state.trade is not None:
                        self._manage_trade(symbol, state, candle, when)
                    if legacy_open:
                        self._manage_legacy(symbol, candle, when)

                    if signal and existed:
                        state.blocked += 1
                    elif signal and is_latest and symbol in manual:
                        if self._open_demo(symbol, signal, when):
                            signals += 1
                    state.last_bar = candle.timestamp

            except Exception:
                errors += 1
                log.exception("Botkeep Smart Many IFVG scan failed for %s", symbol)

        runtime.selected_symbols = manual
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        return {"symbols": len(symbols), "signals": signals, "errors": errors}

    def run_forever(self, interval_seconds: int = 60):
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Botkeep 15m Smart Many IFVG scan completed: %s", summary)
            time.sleep(max(1, interval_seconds - (time.monotonic() - started)))
