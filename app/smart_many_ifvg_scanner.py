"""Botkeep Trend Targets PRO - Smart Range scanner.

Faithful Python implementation of the uploaded Pine v6 script.
Only confirmed 15m candles are evaluated. No legacy OB, IFVG, RSI or
trendline entry logic is used. The demo ledger is the only execution venue.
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
METHOD = "TT_SMART_RANGE"

# Exact uploaded Pine defaults.
ST_FACTOR = 12.0
ST_ATR_PERIOD = 90
WMA_LENGTH = 40
EMA_LENGTH = 14
ADX_LENGTH = 14
ADX_MINIMUM = 23.0
EMA_CONFIRM_LENGTH = 50
VOLUME_LENGTH = 20
VOLUME_MULTIPLIER = 1.2
BREAKOUT_LENGTH = 5
RANGE_ENABLED = True
RANGE_LEN = 8
RANGE_ATR_LENGTH = 14
MAX_RANGE_ATR = 3.0
ATR_PERIOD = 14
SL_MULTIPLIER = 5.0
TP_MULTIPLIERS = (0.5, 1.0, 1.5)


def _rma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    if length <= 0 or len(values) < length:
        return out
    seed = values[:length]
    if not all(math.isfinite(x) for x in seed):
        return out
    current = sum(seed) / length
    out[length - 1] = current
    for i in range(length, len(values)):
        value = values[i]
        if not math.isfinite(value):
            continue
        current = (current * (length - 1) + value) / length
        out[i] = current
    return out


def _ema(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    alpha = 2.0 / (length + 1.0)
    current = float("nan")
    for i, value in enumerate(values):
        if not math.isfinite(value):
            continue
        current = value if not math.isfinite(current) else alpha * value + (1-alpha) * current
        out[i] = current
    return out


def _sma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        if all(math.isfinite(x) for x in window):
            out[i] = sum(window) / length
    return out


def _wma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    denom = length * (length + 1) / 2
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        if all(math.isfinite(x) for x in window):
            out[i] = sum(v * (j+1) for j, v in enumerate(window)) / denom
    return out


def _true_ranges(bars: list[Candle]) -> list[float]:
    out = []
    for i, c in enumerate(bars):
        if i == 0:
            out.append(c.high - c.low)
        else:
            pc = bars[i-1].close
            out.append(max(c.high-c.low, abs(c.high-pc), abs(c.low-pc)))
    return out


def _atr(bars: list[Candle], length: int) -> list[float]:
    return _rma(_true_ranges(bars), length)


def _dmi(bars: list[Candle], length: int):
    plus_dm = [0.0]
    minus_dm = [0.0]
    for i in range(1, len(bars)):
        up = bars[i].high - bars[i-1].high
        down = bars[i-1].low - bars[i].low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    tr = _rma(_true_ranges(bars), length)
    plus = _rma(plus_dm, length)
    minus = _rma(minus_dm, length)
    di_plus, di_minus, dx = [], [], []
    for i in range(len(bars)):
        if not all(math.isfinite(x) for x in (tr[i], plus[i], minus[i])) or tr[i] <= 0:
            di_plus.append(float("nan")); di_minus.append(float("nan")); dx.append(float("nan"))
            continue
        p = 100.0 * plus[i] / tr[i]
        m = 100.0 * minus[i] / tr[i]
        di_plus.append(p); di_minus.append(m)
        dx.append(100.0 * abs(p-m) / (p+m) if p+m else 0.0)
    return di_plus, di_minus, _rma(dx, length)


def _cross_up(a0: float, a1: float, b0: float, b1: float) -> bool:
    return all(math.isfinite(x) for x in (a0, a1, b0, b1)) and a0 <= b0 and a1 > b1


def _cross_down(a0: float, a1: float, b0: float, b1: float) -> bool:
    return all(math.isfinite(x) for x in (a0, a1, b0, b1)) and a0 >= b0 and a1 < b1


@dataclass
class RangeState:
    active: bool = False
    top: float | None = None
    bottom: float | None = None
    last_break_bar: int | None = None
    breakout_pending: bool = False
    breakout_direction: int = 0
    breakout_bar: int | None = None
    breakout_high: float | None = None
    breakout_low: float | None = None


@dataclass
class SymbolState:
    last_bar: int | None = None
    bars: list[Candle] = field(default_factory=list)
    range_state: RangeState = field(default_factory=RangeState)
    trend: int = 0
    last_signal_trend: int = 0


class TrendTargetsSmartRangeScanner:
    """Compatibility class name retained for the Botkeep launcher only.

    Strategy contents are exclusively the uploaded Trend Targets PRO Smart
    Range Pine script; no IFVG/FVG implementation remains.
    """

    def __init__(
        self, market_data: Any, timeframe: str = TIMEFRAME,
        notify: Callable[[str], None] | None = None,
        notify_signal: Callable[[dict], None] | None = None,
    ):
        if timeframe != TIMEFRAME:
            raise ValueError("Botkeep Trend Targets PRO is fixed to confirmed 15m candles.")
        self.market_data = market_data
        self.timeframe = timeframe
        self.notify = notify or (lambda _: None)
        self.notify_signal = notify_signal
        self.states: dict[str, SymbolState] = {}

    def _indicators(self, bars: list[Candle]) -> dict[str, list[float]]:
        atr_st = _atr(bars, ST_ATR_PERIOD)
        lower, upper = [], []
        for i, c in enumerate(bars):
            if not math.isfinite(atr_st[i]):
                lower.append(float("nan")); upper.append(float("nan"))
                continue
            mid = (c.high + c.low) / 2.0
            raw_l, raw_u = mid - ST_FACTOR*atr_st[i], mid + ST_FACTOR*atr_st[i]
            if i == 0 or not math.isfinite(lower[i-1]):
                lower.append(raw_l); upper.append(raw_u)
            else:
                prev_l, prev_u = lower[i-1], upper[i-1]
                lower.append(raw_l if raw_l > prev_l or bars[i-1].close < prev_l else prev_l)
                upper.append(raw_u if raw_u < prev_u or bars[i-1].close > prev_u else prev_u)
        midpoint = [(a+b)/2 if math.isfinite(a) and math.isfinite(b) else float("nan")
                    for a,b in zip(lower, upper)]
        baseline = _ema(_wma(midpoint, WMA_LENGTH), EMA_LENGTH)
        atr_range = _atr(bars, RANGE_ATR_LENGTH)
        atr_target = _atr(bars, ATR_PERIOD)
        ema_confirm = _ema([c.close for c in bars], EMA_CONFIRM_LENGTH)
        volume_avg = _sma([c.volume for c in bars], VOLUME_LENGTH)
        di_plus, di_minus, adx = _dmi(bars, ADX_LENGTH)
        return {
            "baseline": baseline, "range_atr": atr_range, "atr": atr_target,
            "ema": ema_confirm, "volume_avg": volume_avg,
            "di_plus": di_plus, "di_minus": di_minus, "adx": adx,
        }

    def _step(self, state: SymbolState, candle: Candle, idx: int,
              ind: dict[str, list[float]]) -> dict | None:
        bars = state.bars
        baseline = ind["baseline"]
        if idx > 0 and _cross_up(baseline[idx-1], baseline[idx],
                                 baseline[idx-2] if idx > 1 else float("nan"),
                                 baseline[idx-1]):
            state.trend = 1
        if idx > 0 and _cross_down(baseline[idx-1], baseline[idx],
                                   baseline[idx-2] if idx > 1 else float("nan"),
                                   baseline[idx-1]):
            state.trend = -1

        rs = state.range_state
        range_confirm_long = range_confirm_short = False
        # Pine range candidate uses highest(high[2], rangeLen)/lowest(low[2], rangeLen).
        if idx >= RANGE_LEN + 1 and math.isfinite(ind["range_atr"][idx]):
            prior = bars[idx-RANGE_LEN-1:idx-1]
            candidate_top = max(x.high for x in prior)
            candidate_bottom = min(x.low for x in prior)
            width = candidate_top - candidate_bottom
            valid_width = 0 < width <= ind["range_atr"][idx] * MAX_RANGE_ATR
            candidate_start = idx - RANGE_LEN - 1
            valid_history = rs.last_break_bar is None or candidate_start > rs.last_break_bar
            if (RANGE_ENABLED and not rs.active and not rs.breakout_pending
                    and valid_width and valid_history):
                rs.active = True
                rs.top, rs.bottom = candidate_top, candidate_bottom

        if RANGE_ENABLED and rs.active:
            if candle.close > rs.top:
                rs.active = False
                rs.last_break_bar = idx
                rs.breakout_pending = True
                rs.breakout_direction = 1
                rs.breakout_bar = idx
                rs.breakout_high, rs.breakout_low = candle.high, candle.low
            elif candle.close < rs.bottom:
                rs.active = False
                rs.last_break_bar = idx
                rs.breakout_pending = True
                rs.breakout_direction = -1
                rs.breakout_bar = idx
                rs.breakout_high, rs.breakout_low = candle.high, candle.low

        if (rs.breakout_pending and rs.breakout_bar is not None
                and idx == rs.breakout_bar + 1):
            range_confirm_long = (rs.breakout_direction == 1 and
                                  candle.close > rs.breakout_high and candle.close > candle.open)
            range_confirm_short = (rs.breakout_direction == -1 and
                                   candle.close < rs.breakout_low and candle.close < candle.open)
            rs.breakout_pending = False
            rs.breakout_direction = 0
        elif rs.breakout_pending and rs.breakout_bar is not None and idx > rs.breakout_bar + 1:
            rs.breakout_pending = False
            rs.breakout_direction = 0

        values = [ind[k][idx] for k in ("adx", "ema", "volume_avg", "di_plus", "di_minus", "atr")]
        if not all(math.isfinite(x) for x in values):
            return None
        adx, ema, volume_avg, di_plus, di_minus, atr = values
        volume_ok = candle.volume > volume_avg * VOLUME_MULTIPLIER
        bull_confirm = candle.close > ema and di_plus > di_minus
        bear_confirm = candle.close < ema and di_minus > di_plus
        strong = adx > ADX_MINIMUM
        prior = bars[max(0, idx-BREAKOUT_LENGTH):idx]
        bull_breakout = len(prior) == BREAKOUT_LENGTH and candle.close > max(x.high for x in prior)
        bear_breakout = len(prior) == BREAKOUT_LENGTH and candle.close < min(x.low for x in prior)
        normal_long = (state.trend == 1 and bull_confirm and strong and volume_ok
                       and bull_breakout and not rs.active and not rs.breakout_pending)
        normal_short = (state.trend == -1 and bear_confirm and strong and volume_ok
                        and bear_breakout and not rs.active and not rs.breakout_pending)
        range_long = range_confirm_long and state.trend == 1 and bull_confirm and strong and volume_ok
        range_short = range_confirm_short and state.trend == -1 and bear_confirm and strong and volume_ok
        long_setup, short_setup = normal_long or range_long, normal_short or range_short
        if allow_signal and long_setup and state.last_signal_trend != 1:
            state.last_signal_trend = 1
            entry = candle.close
            stop = candle.low - atr * SL_MULTIPLIER
            risk = abs(entry - stop)
            return {"direction": 1, "entry": entry, "stop": stop,
                    "tp1": entry+risk*TP_MULTIPLIERS[0],
                    "tp2": entry+risk*TP_MULTIPLIERS[1],
                    "tp3": entry+risk*TP_MULTIPLIERS[2],
                    "source": "TREND TARGETS PRO"}
        if allow_signal and short_setup and state.last_signal_trend != -1:
            state.last_signal_trend = -1
            entry = candle.close
            stop = candle.high + atr * SL_MULTIPLIER
            risk = abs(entry - stop)
            return {"direction": -1, "entry": entry, "stop": stop,
                    "tp1": entry-risk*TP_MULTIPLIERS[0],
                    "tp2": entry-risk*TP_MULTIPLIERS[1],
                    "tp3": entry-risk*TP_MULTIPLIERS[2],
                    "source": "TREND TARGETS PRO"}
        return None

    def _has_open_trade_for_symbol(self, candle: Candle, state: SymbolState) -> bool:
        # The caller checks the persisted ledger; this hook keeps _step deterministic.
        return False

    def _emit_signal(self, symbol: str, signal: dict, when: str, registered: bool) -> None:
        payload = {
            "symbol": symbol, "side": "BUY" if signal["direction"] == 1 else "SELL",
            "entry": signal["entry"], "stop": signal["stop"],
            "tp1": signal["tp1"], "tp2": signal["tp2"], "tp3": signal["tp3"],
            "source": signal["source"], "timeframe": self.timeframe,
            "time": when, "demo_registered": registered,
        }
        if self.notify_signal:
            self.notify_signal(payload)
        else:
            self.notify(
                f"🚨 {payload['source']} | {payload['side']} | {symbol} | ۱۵ دقیقه\n"
                f"ورود: {payload['entry']:g}\nحد ضرر: {payload['stop']:g}\n"
                f"TP1: {payload['tp1']:g}\nTP2: {payload['tp2']:g}\nTP3: {payload['tp3']:g}\n"
                + ("معامله دمو ثبت شد؛ معاملات واقعی خاموش" if registered
                   else "معامله دمو ثبت نشد؛ معاملات واقعی خاموش")
            )

    def _open_demo(self, symbol: str, signal: dict, when: str) -> bool:
        direction = int(signal["direction"])
        side = Side.LONG if direction == 1 else Side.SHORT
        entry, stop = float(signal["entry"]), float(signal["stop"])
        risk = abs(entry-stop)
        try:
            account = runtime.account
            free_margin, balance = float(account.free_margin), float(account.balance or 0)
            leverage, fee_rate = float(account.leverage), float(account.fee_rate)
            if min(free_margin, balance, leverage, entry, risk) <= 0:
                raise ValueError("No usable free demo margin.")
            margin_budget = free_margin / (1.0 + leverage*fee_rate)
            affordable_risk_cash = margin_budget * leverage * risk / entry
            risk_pct = min(1.0, affordable_risk_cash / balance * 100.0)
            if risk_pct <= 0:
                raise ValueError("No usable free demo margin.")
            pos = account.open_position(
                symbol=symbol, side=side, entry=entry, stop=stop, opened_at=when,
                risk_percent=risk_pct, risk_reward=1.5, method=METHOD,
                signal_sources=(METHOD,), tp1_fraction=0.0 + 0.01, tp2_fraction=0.01,
            )
            # Pine targets are 0.5R / 1R / 1.5R. TP1 and TP2 are alerts only;
            # the stop remains fixed and the remaining position closes at SL or TP3.
            pos.tp1, pos.tp2, pos.tp3 = signal["tp1"], signal["tp2"], signal["tp3"]
        except ValueError as exc:
            failed = dict(signal)
            failed["source"] = f"{signal['source']} | ثبت دمو ناموفق: {exc}"
            self._emit_signal(symbol, failed, when, False)
            return False
        runtime.signal_count += 1
        runtime.persist_demo_state()
        self._emit_signal(symbol, signal, when, True)
        return True

    def _manage_position(self, symbol: str, candle: Candle, when: str) -> None:
        position = runtime.account.get_open_position(symbol, METHOD)
        if position is None or position.closed or (position.opened_at and when <= position.opened_at):
            return
        long_side = position.side is Side.LONG
        stop_hit = candle.low <= position.stop if long_side else candle.high >= position.stop
        tp1_hit = candle.high >= position.tp1 if long_side else candle.low <= position.tp1
        tp2_hit = candle.high >= position.tp2 if long_side else candle.low <= position.tp2
        tp3_hit = candle.high >= position.tp3 if long_side else candle.low <= position.tp3
        # Pine's explicit priority: SL first, then TP milestones, then TP3.
        if stop_hit:
            price, exit_type = position.stop, "SL"
            runtime.account._close_fraction(position, 1.0, price)
            position.closed = True
            self.notify(f"🛑 حد ضرر فعال شد | {symbol}\nقیمت خروج: {price:g}\nحساب دمو؛ معاملات واقعی خاموش")
            self._record_close(position, when, exit_type, price)
            return
        if not position.tp1_done and tp1_hit:
            position.tp1_done = True
            self.notify(f"🎯 TP1 فعال شد | {symbol}\nقیمت: {position.tp1:g}\nحد ضرر بدون تغییر؛ حساب دمو")
        if not position.tp2_done and tp2_hit:
            position.tp2_done = True
            self.notify(f"🎯 TP2 فعال شد | {symbol}\nقیمت: {position.tp2:g}\nحد ضرر بدون تغییر؛ حساب دمو")
        if tp3_hit:
            price = position.tp3
            runtime.account._close_fraction(position, 1.0, price)
            position.tp3_done = True
            position.closed = True
            self.notify(f"🏆 TP3 تکمیل شد | {symbol}\nقیمت خروج: {price:g}\nتمام حجم دمو بسته شد")
            self._record_close(position, when, "TP3", price)
        runtime.persist_demo_state()

    def _record_close(self, position, when: str, exit_type: str, price: float) -> None:
        pnl = float(position.realized_pnl)
        runtime.closed_trade_events.append({
            "symbol": position.symbol, "side": position.side.value, "method": METHOD,
            "type": "POSITION_CLOSED", "exit_type": exit_type,
            "entry": position.entry, "price": price, "opened_at": position.opened_at,
            "time": when, "realized_pnl": pnl,
            "outcome": "WIN" if pnl > 1e-9 else "LOSS" if pnl < -1e-9 else "BREAKEVEN",
        })
        runtime.persist_demo_state()

    def scan_once(self) -> dict[str, int]:
        manual = list(dict.fromkeys(runtime.manual_symbols))
        open_symbols = [p.symbol for p in runtime.account.open_positions
                        if p.method == METHOD]
        symbols = list(dict.fromkeys(manual + open_symbols))
        if not symbols:
            runtime.scanner_state = "WAITING_FOR_MANUAL_SYMBOLS"
            return {"symbols": 0, "signals": 0, "errors": 0}
        now = int(time.time()*1000)
        signals = errors = 0
        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, self.timeframe, 260)
                candles = []
                for row in rows:
                    if len(row) < 6:
                        continue
                    ts = int(row[0])
                    if ts + TF_MS > now:
                        continue
                    vals = [float(x) for x in row[1:6]]
                    if not all(math.isfinite(x) for x in vals):
                        continue
                    o,h,l,c,v = vals
                    if min(o,h,l,c) <= 0 or v < 0 or h < max(o,c,l) or l > min(o,c,h):
                        continue
                    candles.append(Candle(ts,o,h,l,c,v))
                candles = sorted({x.timestamp:x for x in candles}.values(), key=lambda x:x.timestamp)
                if not candles:
                    continue
                state = self.states.setdefault(symbol, SymbolState())
                # Rebuild state from the available confirmed history after process restart.
                new_bars = [b for b in candles if state.last_bar is None or b.timestamp > state.last_bar]
                if not new_bars:
                    continue
                state.bars.extend(new_bars)
                state.bars = state.bars[-1000:]
                indicators = self._indicators(state.bars)
                start_idx = len(state.bars)-len(new_bars)
                for idx in range(start_idx, len(state.bars)):
                    candle = state.bars[idx]
                    when = datetime.fromtimestamp((candle.timestamp+TF_MS)/1000, timezone.utc).isoformat()
                    open_position = runtime.account.get_open_position(symbol, METHOD)\n                    signal = self._step(state, candle, idx, indicators, allow_signal=(open_position is None))
                    self._manage_position(symbol, candle, when)
                    if signal and idx == len(state.bars)-1 and symbol in manual:
                        if runtime.account.get_open_position(symbol, METHOD) is None:
                            if self._open_demo(symbol, signal, when):
                                signals += 1
                    state.last_bar = candle.timestamp
            except Exception:
                errors += 1
                log.exception("Botkeep Trend Targets PRO scan failed for %s", symbol)
        runtime.selected_symbols = manual
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        return {"symbols": len(symbols), "signals": signals, "errors": errors}

    def run_forever(self, interval_seconds: int = 60):
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Botkeep 15m Trend Targets PRO Smart Range scan completed: %s", summary)
            time.sleep(max(1, interval_seconds-(time.monotonic()-started)))
