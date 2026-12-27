"""Botkeep-only IFVG Sniper engine ported from the supplied Pine Script v6.
Runs on confirmed 15m candles and uses the existing demo ledger only.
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
from app.order_block_h1 import detect_h1_order_blocks, ob_retest_signal, zone_distance_atr

log = logging.getLogger(__name__)

TIMEFRAME = "15m"
TIMEFRAME_MS = 15 * 60 * 1000
ATR_LENGTH = 14
SL_ATR_MULTIPLIER = 1.5
FILTER_MODE = "Balanced"
MIN_GAP_ATR = 0.25
MIN_BODY_RATIO = 0.50
MIN_RANGE_ATR = 0.60
BREAK_BUFFER_ATR = 0.05
MAX_HIDDEN_FVG = 120
MAX_FVG_AGE = 60
MIN_GAP_TICKS = 0
FINAL_RR = 5.0
TP1_R = 1.0
TP2_R = 2.0
TP1_FRACTION = 0.40
TP2_FRACTION = 0.30


@dataclass
class HiddenFVG:
    top: float
    bottom: float
    direction: int
    age: int
    gap_atr: float
    body_ratio: float
    range_atr: float


@dataclass
class SymbolState:
    last_bar: int | None = None
    true_ranges: list[float] = field(default_factory=list)
    atr: float | None = None
    hidden: list[HiddenFVG] = field(default_factory=list)
    filtered_ifvg: int = 0
    # Historical Pine trade state rebuilt at process start to prevent overlapping entries.
    shadow_trade: tuple[int, float, float, float] | None = None


def _candles_from_ohlcv(rows: list[list[float]]) -> list[Candle]:
    candles: list[Candle] = []
    for row in rows:
        if len(row) < 6:
            continue
        candle = Candle(
            timestamp=int(row[0]), open=float(row[1]), high=float(row[2]),
            low=float(row[3]), close=float(row[4]), volume=float(row[5] or 0.0),
        )
        if not candles or candle.timestamp > candles[-1].timestamp:
            candles.append(candle)
    return candles


def _true_range(candle: Candle, previous_close: float | None) -> float:
    if previous_close is None:
        return candle.high - candle.low
    return max(
        candle.high - candle.low,
        abs(candle.high - previous_close),
        abs(candle.low - previous_close),
    )


class IFVGSniperScanner:
    """Closed-candle IFVG inversion scanner for Botkeep's 15m deployment."""

    def __init__(
        self,
        market_data: Any,
        timeframe: str = TIMEFRAME,
        notify: Callable[[str], None] | None = None,
    ):
        if timeframe != TIMEFRAME:
            raise ValueError("Botkeep IFVG Sniper Engine is fixed to 15m.")
        self.market_data = market_data
        self.timeframe = timeframe
        self.timeframe_ms = TIMEFRAME_MS
        self.notify = notify or (lambda message: None)
        self._states: dict[str, SymbolState] = {}
        self._used_ob: dict[tuple[str, int], bool] = {}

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
                    "TP3": ("حد سود سوم", "۳۰٪ حجم باقی‌مانده"),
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
                    f"🛑 خروج از معامله IFVG | {position.symbol}\n"
                    f"نوع خروج: {event_type}\nقیمت: {event_price:g}\n"
                    f"سود/زیان تحقق‌یافته: {position.realized_pnl:+.4f} USDT\n"
                    "حساب دمو؛ معاملات واقعی خاموش"
                )

        if position.closed and events:
            final_event = events[-1]
            runtime.closed_trade_events.append({
                "symbol": position.symbol,
                "side": position.side.value,
                "trade_id": position.trade_id,
                "method": position.method,
                "type": "POSITION_CLOSED",
                "exit_type": final_event.get("type", "CLOSED"),
                "entry": position.entry,
                "price": float(final_event.get("price", position.stop)),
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
            (candle.timestamp + self.timeframe_ms) / 1000, timezone.utc
        ).isoformat()
        for position in list(runtime.account.positions_for_symbol(symbol, open_only=True)):
            # Do not evaluate a position against candles that predate its entry.
            if position.opened_at and event_time <= position.opened_at:
                continue
            events = runtime.account.process_candle(
                high=candle.high, low=candle.low, symbol=symbol,
                trade_id=position.trade_id,
            )
            if events:
                self._notify_position_events(position, events, event_time)

    @staticmethod
    def _quality_pass(item: HiddenFVG) -> bool:
        return (
            item.gap_atr >= MIN_GAP_ATR
            and item.body_ratio >= MIN_BODY_RATIO
            and item.range_atr >= MIN_RANGE_ATR
        )

    def _advance(self, symbol: str, candle: Candle, previous_close: float | None,
                 allow_entry: bool, simulate_historical: bool = False
                 ) -> tuple[dict[str, float | str] | None, float | None]:
        state = self._states.setdefault(symbol, SymbolState())
        tr = _true_range(candle, previous_close)
        state.true_ranges.append(tr)
        if len(state.true_ranges) == ATR_LENGTH:
            state.atr = sum(state.true_ranges) / ATR_LENGTH
        elif len(state.true_ranges) > ATR_LENGTH and state.atr is not None:
            state.atr = (state.atr * (ATR_LENGTH - 1) + tr) / ATR_LENGTH
            state.true_ranges = state.true_ranges[-ATR_LENGTH:]

        atr = state.atr
        safe_atr = atr if atr is not None and atr > 0 else 1e-8

        # Pine updates ages and expires old structures before checking this bar.
        for item in state.hidden:
            item.age += 1
        state.hidden = [item for item in state.hidden if item.age <= MAX_FVG_AGE]

        candle_range = max(candle.high - candle.low, 1e-8)
        body_ratio = abs(candle.close - candle.open) / candle_range
        range_atr = candle_range / safe_atr

        # A three-candle gap is recorded on the third, confirmed candle.
        # direction=+1 is bullish FVG; direction=-1 is bearish FVG.
        # The source Pine stores only gaps whose raw size meets minGapTicks (0 by default).
        # The caller supplies sequential candles via state._previous_candle.
        history = getattr(state, "_history", [])
        if len(history) >= 2:
            two_back = history[-2]
            if candle.low > two_back.high:
                gap = candle.low - two_back.high
                if gap >= MIN_GAP_TICKS * 1e-8:
                    state.hidden.append(HiddenFVG(
                        candle.low, two_back.high, 1, 0,
                        gap / safe_atr, body_ratio, range_atr,
                    ))
            if candle.high < two_back.low:
                gap = two_back.low - candle.high
                if gap >= MIN_GAP_TICKS * 1e-8:
                    state.hidden.append(HiddenFVG(
                        two_back.low, candle.high, -1, 0,
                        gap / safe_atr, body_ratio, range_atr,
                    ))
        if len(state.hidden) > MAX_HIDDEN_FVG:
            state.hidden = state.hidden[-MAX_HIDDEN_FVG:]

        found: dict[str, float | str] | None = None
        # The Pine engine consumes the most recent qualifying inversion only;
        # if the first inverted structure fails quality, it is discarded too.
        for index in range(len(state.hidden) - 1, -1, -1):
            item = state.hidden[index]
            buffer = safe_atr * BREAK_BUFFER_ATR
            bullish = item.direction == -1 and candle.close > item.top + buffer
            bearish = item.direction == 1 and candle.close < item.bottom - buffer
            if not (bullish or bearish):
                continue

            if self._quality_pass(item):
                direction = 1 if bullish else -1
                # Pine default: Broken Boundary line and IFVG Line entry.
                entry = item.top if direction == 1 else item.bottom
                found = {
                    "side": "BUY" if direction == 1 else "SELL",
                    "entry": entry,
                    "atr": atr if atr is not None else safe_atr,
                    "top": item.top,
                    "bottom": item.bottom,
                    "gap_atr": item.gap_atr,
                }
            else:
                state.filtered_ifvg += 1
            state.hidden.pop(index)
            break

        history.append(candle)
        setattr(state, "_history", history[-3:])

        # Rebuild the Pine engine's one-active-trade state while warming history.
        # An inversion found while another trade is active is consumed but blocked.
        shadow_before = state.shadow_trade
        signal_to_open = None
        created_shadow = False
        if found is not None and shadow_before is None and atr is not None and atr > 0:
            direction = 1 if found["side"] == "BUY" else -1
            entry = float(found["entry"])
            risk = atr * SL_ATR_MULTIPLIER
            stop = entry - direction * risk
            target = entry + direction * risk * FINAL_RR
            if all(math.isfinite(value) and value > 0 for value in (entry, stop, risk, target)):
                if allow_entry:
                    signal_to_open = dict(found)
                    signal_to_open["stop"] = stop
                    signal_to_open["risk"] = risk
                elif simulate_historical:
                    state.shadow_trade = (direction, entry, stop, target)
                    created_shadow = True

        # Like the Pine source, a trade that reaches TP/SL on this candle remains
        # active during this candle's IFVG check; its exit is processed afterward.
        if shadow_before is not None:
            direction, entry, stop, target = shadow_before
            hit_sl = candle.low <= stop if direction == 1 else candle.high >= stop
            hit_tp = candle.high >= target if direction == 1 else candle.low <= target
            if hit_sl or hit_tp:  # Conservative SL-first priority, as in Pine.
                state.shadow_trade = None

        return signal_to_open, atr

    def _open_signal(self, symbol: str, signal: dict[str, float | str], candle: Candle) -> None:
        side = str(signal["side"])
        entry = float(signal["entry"])
        stop = float(signal["stop"])
        method = str(signal.get("method", "IFVG_SNIPER"))
        source = "OB_H1" if method == "OB_H1_RETEST" else "IFVG"
        direction = 1.0 if side == "BUY" else -1.0
        event_time = datetime.fromtimestamp(
            (candle.timestamp + self.timeframe_ms) / 1000, timezone.utc
        ).isoformat()

        # The Pine source allows only one active trade model at a time per chart.
        # Apply the same one-open-position rule per symbol in this scanner.
        if runtime.account.positions_for_symbol(symbol, open_only=True):
            return

        demo_side = Side.LONG if side == "BUY" else Side.SHORT
        try:
            position = runtime.account.open_position(
                symbol=symbol,
                side=demo_side,
                entry=entry,
                stop=stop,
                opened_at=event_time,
                risk_percent=1.0,
                risk_reward=FINAL_RR,
                method=method,
                signal_sources=(source,),
                tp1_fraction=TP1_FRACTION,
                tp2_fraction=TP2_FRACTION,
            )
            runtime.persist_demo_state()
            targets = (position.tp1, position.tp2, position.tp3)
            result = "معامله در حساب دمو ثبت شد."
        except ValueError as exc:
            targets = (
                entry + direction * float(signal["risk"]) * TP1_R,
                entry + direction * float(signal["risk"]) * TP2_R,
                entry + direction * float(signal["risk"]) * FINAL_RR,
            )
            result = f"معامله دمو ثبت نشد: {exc}"

        self.notify(
            f"🎯 سیگنال {'برگشت از OB H1' if source == 'OB_H1' else 'IFVG Sniper'} {side} | {symbol} | ۱۵ دقیقه\n"
            f"فیلتر: {FILTER_MODE} | امتیاز OB: {float(signal.get('ob_score', 0)):.0f}/100\n"
            f"ورود: {entry:g}\n"
            f"حد ضرر (ATR × {SL_ATR_MULTIPLIER:g}): {stop:g}\n"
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

        signals = errors = 0
        now_ms = int(time.time() * 1000)
        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, self.timeframe, 220)
                candles = [
                    candle for candle in _candles_from_ohlcv(rows)
                    if candle.timestamp + self.timeframe_ms <= now_ms
                ]
                if not candles:
                    continue

                state = self._states.setdefault(symbol, SymbolState())
                # Use only fully closed H1 candles for structure and OB confirmation.
                h1_rows = self.market_data.fetch_ohlcv(symbol, "1h", 220)
                h1_now = int(time.time() * 1000)
                h1_candles = [
                    item for item in _candles_from_ohlcv(h1_rows)
                    if item.timestamp + 60 * 60 * 1000 <= h1_now
                ]
                bull_ob, bear_ob = detect_h1_order_blocks(h1_candles)
                previous_close: float | None = None
                rebuilding = state.last_bar is None
                if not rebuilding:
                    # State is already warm; only append candles newer than the cursor.
                    prior = [c for c in candles if c.timestamp <= state.last_bar]
                    previous_close = prior[-1].close if prior else None
                    new_candles = [c for c in candles if c.timestamp > state.last_bar]
                else:
                    new_candles = candles
                if not new_candles:
                    continue

                # On first boot, rebuild FVG and active-trade memory from history,
                # but only manage persisted demo positions on the newest closed bar.
                for index, candle in enumerate(new_candles):
                    is_latest = index == len(new_candles) - 1
                    open_before = runtime.account.positions_for_symbol(symbol, open_only=True)
                    allow_entry = symbol in manual_symbols and is_latest and not open_before
                    signal, current_atr = self._advance(
                        symbol, candle, previous_close,
                        allow_entry=allow_entry,
                        simulate_historical=(rebuilding and not is_latest),
                    )
                    if not rebuilding or is_latest:
                        self._manage_positions(symbol, candle)

                    # Pine nearOB gate: IFVG is allowed only beside a same-side H1 zone.
                    if signal is not None:
                        is_buy = signal["side"] == "BUY"
                        matching_ob = bull_ob if is_buy else bear_ob
                        distance = (
                            zone_distance_atr(matching_ob, candle.close, current_atr)
                            if matching_ob is not None and current_atr else None
                        )
                        if matching_ob is None or distance is None or distance > 0.50:
                            signal = None
                        else:
                            signal["ob_score"] = matching_ob.score
                            signal["method"] = "IFVG_SNIPER"

                    # Independent first-retest route from a confirmed H1 OB.
                    if signal is None and allow_entry and current_atr:
                        pos = next((p for p, item in enumerate(candles)
                                    if item.timestamp == candle.timestamp), -1)
                        prior = candles[pos - 1] if pos > 0 else None
                        retest_candidates = [
                            zone for zone in (bull_ob, bear_ob)
                            if zone is not None and not self._used_ob.get((symbol, zone.origin_time), False)
                            and ob_retest_signal(zone, prior, candle)
                        ]
                        if retest_candidates:
                            candidate_ob = max(retest_candidates, key=lambda zone: zone.score)
                            direction = candidate_ob.direction
                            side = "BUY" if direction == 1 else "SELL"
                            boundary = candidate_ob.bottom if direction == 1 else candidate_ob.top
                            stop = boundary - direction * max(current_atr * 0.05, 1e-12)
                            risk = (candle.close - stop) * direction
                            if risk > 0:
                                signal = {
                                    "side": side,
                                    "entry": candle.close,
                                    "stop": stop,
                                    "risk": risk,
                                    "atr": current_atr,
                                    "ob_score": candidate_ob.score,
                                    "method": "OB_H1_RETEST",
                                }
                                self._used_ob[(symbol, candidate_ob.origin_time)] = True

                    if signal is not None:
                        self._open_signal(symbol, signal, candle)
                        signals += 1
                    previous_close = candle.close
                    state.last_bar = candle.timestamp

            except Exception:
                errors += 1
                log.exception("Botkeep IFVG Sniper scan failed for %s", symbol)

        runtime.selected_symbols = list(manual_symbols)
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        return {"symbols": len(symbols), "signals": signals, "errors": errors}

    def run_forever(self, interval_seconds: int = 60) -> None:
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Botkeep 15m IFVG Sniper scan completed: %s", summary)
            elapsed = time.monotonic() - started
            time.sleep(max(1, interval_seconds - elapsed))
