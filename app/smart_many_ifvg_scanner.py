"""IFVG Sniper + Valid H1 Order Block — faithful Botkeep Python port.

Only confirmed 15-minute candles are evaluated. H1 order blocks are built
from completed hourly candles and exposed only after the hour closes.
All orders are simulated in the demo ledger; no live order API is called.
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
H1_MS = 3_600_000
METHOD = "IFVG_H1_OB"

# Pine inputs (exact defaults from the supplied source).
MAX_MEMORY, MAX_AGE = 120, 60
FILTER_MODE = "متعادل"
CUSTOM_GAP, CUSTOM_BODY, CUSTOM_RANGE, CUSTOM_BREAK = 0.25, 0.50, 0.60, 0.05
PIVOT_LENGTH, OB_SEARCH, OB_MAX_AGE = 3, 10, 100
OB_MIN_DISPLACEMENT = 0.8
NEAR_OB, NEAR_DISTANCE = True, 0.50
USE_RSI, RSI_LENGTH, RSI_BUY_MAX, RSI_SELL_MIN = True, 14, 75.0, 25.0
USE_ADX, ADX_LENGTH, ADX_MINIMUM = True, 14, 20.0
ATR_LENGTH, SL_MULTIPLIER = 14, 1.5
TP_RR = (1.0, 2.0, 3.0)
TP1_FRACTION, TP2_FRACTION = 0.33, 0.33
MOVE_BE, MOVE_TP1 = True, True


def _rma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    if len(values) < length:
        return out
    seed = values[:length]
    if not all(math.isfinite(v) for v in seed):
        return out
    current = sum(seed) / length
    out[length - 1] = current
    for i in range(length, len(values)):
        if math.isfinite(values[i]):
            current = (current * (length - 1) + values[i]) / length
            out[i] = current
    return out


def _ema(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    alpha, current = 2.0 / (length + 1), float("nan")
    for i, value in enumerate(values):
        if math.isfinite(value):
            current = value if not math.isfinite(current) else alpha * value + (1-alpha) * current
            out[i] = current
    return out


def _sma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    for i in range(length - 1, len(values)):
        w = values[i-length+1:i+1]
        if all(math.isfinite(v) for v in w):
            out[i] = sum(w) / length
    return out


def _tr(bars: list[Candle]) -> list[float]:
    result = []
    for i, c in enumerate(bars):
        result.append(c.high-c.low if i == 0 else max(
            c.high-c.low, abs(c.high-bars[i-1].close), abs(c.low-bars[i-1].close)))
    return result


def _atr(bars: list[Candle], length: int) -> list[float]:
    return _rma(_tr(bars), length)


def _rsi(closes: list[float], length: int) -> list[float]:
    gains, losses = [0.0], [0.0]
    for i in range(1, len(closes)):
        change = closes[i] - closes[i-1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain, avg_loss = _rma(gains, length), _rma(losses, length)
    out = [float("nan")] * len(closes)
    for i in range(len(closes)):
        if math.isfinite(avg_gain[i]) and math.isfinite(avg_loss[i]):
            out[i] = 100.0 if avg_loss[i] == 0 else 100.0 - 100.0/(1.0+avg_gain[i]/avg_loss[i])
    return out


def _dmi(bars: list[Candle], length: int):
    plus_dm, minus_dm = [0.0], [0.0]
    for i in range(1, len(bars)):
        up = bars[i].high - bars[i-1].high
        down = bars[i-1].low - bars[i].low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    tr = _rma(_tr(bars), length)
    p, m = _rma(plus_dm, length), _rma(minus_dm, length)
    plus, minus, dx = [], [], []
    for i in range(len(bars)):
        if not all(math.isfinite(x) for x in (tr[i], p[i], m[i])) or tr[i] <= 0:
            plus.append(float("nan")); minus.append(float("nan")); dx.append(float("nan"))
        else:
            pi, mi = 100*p[i]/tr[i], 100*m[i]/tr[i]
            plus.append(pi); minus.append(mi)
            dx.append(100*abs(pi-mi)/(pi+mi) if pi+mi else 0.0)
    return plus, minus, _rma(dx, length)


def _confirmed_h1(bars: list[Candle]) -> list[Candle]:
    """Aggregate 15m candles; ignore incomplete hours and gaps."""
    groups: dict[int, list[Candle]] = {}
    for c in bars:
        groups.setdefault(c.timestamp // H1_MS, []).append(c)
    result = []
    for hour, group in sorted(groups.items()):
        group.sort(key=lambda x: x.timestamp)
        if len(group) != 4 or any(group[i].timestamp - group[i-1].timestamp != TF_MS for i in range(1, 4)):
            continue
        if group[0].timestamp % H1_MS != 0:
            continue
        result.append(Candle(hour*H1_MS, group[0].open,
                             max(x.high for x in group), min(x.low for x in group),
                             group[-1].close, sum(x.volume for x in group)))
    return result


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
class OBState:
    bull_top: float | None = None
    bull_bot: float | None = None
    bear_top: float | None = None
    bear_bot: float | None = None
    bull_start: int | None = None
    bear_start: int | None = None
    bull_age: int = 100000
    bear_age: int = 100000
    swing_high: float | None = None
    swing_low: float | None = None


@dataclass
class SymbolState:
    last_bar: int | None = None
    bars: list[Candle] = field(default_factory=list)
    fvgs: list[FVG] = field(default_factory=list)
    ob: OBState = field(default_factory=OBState)
    processed_h1: int | None = None


def _quality(mode: str):
    if mode == "خاموش":
        return 0.0, 0.0, 0.0, 0.0
    if mode == "آزاد":
        return 0.15, 0.40, 0.40, 0.0
    if mode == "متعادل":
        return 0.25, 0.50, 0.60, 0.05
    if mode == "سخت‌گیرانه":
        return 0.40, 0.60, 0.85, 0.10
    return CUSTOM_GAP, CUSTOM_BODY, CUSTOM_RANGE, CUSTOM_BREAK


def _update_ob(state: OBState, h1: list[Candle], atrs: list[float], idx: int) -> None:
    """Mirror f_orderblocks() on closed H1 bars."""
    c = h1[idx]
    ph_idx = idx - PIVOT_LENGTH
    if ph_idx >= PIVOT_LENGTH and ph_idx + PIVOT_LENGTH < len(h1):
        window = h1[ph_idx-PIVOT_LENGTH:ph_idx+PIVOT_LENGTH+1]
        pivot = h1[ph_idx]
        if pivot.high == max(x.high for x in window) and sum(x.high == pivot.high for x in window) == 1:
            state.swing_high = pivot.high
        if pivot.low == min(x.low for x in window) and sum(x.low == pivot.low for x in window) == 1:
            state.swing_low = pivot.low

    state.bull_age += 1
    state.bear_age += 1
    atr = atrs[idx]
    if not math.isfinite(atr):
        return
    body = abs(c.close-c.open)
    strong_bull = c.close > c.open and body >= atr*OB_MIN_DISPLACEMENT
    strong_bear = c.close < c.open and body >= atr*OB_MIN_DISPLACEMENT
    bull_break = (state.swing_high is not None and c.close > state.swing_high
                  and idx > 0 and h1[idx-1].close <= state.swing_high and strong_bull)
    bear_break = (state.swing_low is not None and c.close < state.swing_low
                  and idx > 0 and h1[idx-1].close >= state.swing_low and strong_bear)
    if bull_break:
        for j in range(1, OB_SEARCH+1):
            k = idx-j
            if k >= 0 and h1[k].close < h1[k].open:
                state.bull_top, state.bull_bot = h1[k].open, h1[k].low
                state.bull_start, state.bull_age = h1[k].timestamp, 0
                break
    if bear_break:
        for j in range(1, OB_SEARCH+1):
            k = idx-j
            if k >= 0 and h1[k].close > h1[k].open:
                state.bear_top, state.bear_bot = h1[k].high, h1[k].open
                state.bear_start, state.bear_age = h1[k].timestamp, 0
                break
    if state.bull_bot is not None and c.close < state.bull_bot:
        state.bull_top = state.bull_bot = state.bull_start = None
        state.bull_age = 100000
    if state.bear_top is not None and c.close > state.bear_top:
        state.bear_top = state.bear_bot = state.bear_start = None
        state.bear_age = 100000
    if state.bull_age > OB_MAX_AGE:
        state.bull_top = state.bull_bot = state.bull_start = None
    if state.bear_age > OB_MAX_AGE:
        state.bear_top = state.bear_bot = state.bear_start = None


class IFVGH1OBScanner:
    """Only the uploaded IFVG + confirmed H1 OB strategy; no legacy engines."""

    def __init__(self, market_data: Any, timeframe: str = TIMEFRAME,
                 notify: Callable[[str], None] | None = None,
                 notify_signal: Callable[[dict], None] | None = None):
        if timeframe != TIMEFRAME:
            raise ValueError("Botkeep IFVG + H1 OB is fixed to confirmed 15m candles.")
        self.market_data, self.timeframe = market_data, timeframe
        self.notify = notify or (lambda _: None)
        self.notify_signal = notify_signal

    def _signal_on_bar(self, state: SymbolState, idx: int, h1_bars: list[Candle],
                       h1_states: list[OBState]) -> dict | None:
        bars = state.bars
        c = bars[idx]
        atrs = _atr(bars, ATR_LENGTH)
        rsi = _rsi([x.close for x in bars], RSI_LENGTH)
        plus, minus, adx = _dmi(bars, ADX_LENGTH)
        atr = atrs[idx]
        if not math.isfinite(atr) or atr <= 0:
            return None
        safe_atr = max(atr, 1e-12)
        rsi_ok_buy = not USE_RSI or (math.isfinite(rsi[idx]) and rsi[idx] <= RSI_BUY_MAX)
        rsi_ok_sell = not USE_RSI or (math.isfinite(rsi[idx]) and rsi[idx] >= RSI_SELL_MIN)
        adx_ok = not USE_ADX or (math.isfinite(adx[idx]) and adx[idx] >= ADX_MINIMUM)
        ob = h1_states[idx]
        bull_near = (ob.bull_top is not None and ob.bull_bot is not None
                     and c.close >= ob.bull_bot-safe_atr*NEAR_DISTANCE
                     and c.close <= ob.bull_top+safe_atr*NEAR_DISTANCE)
        bear_near = (ob.bear_top is not None and ob.bear_bot is not None
                     and c.close <= ob.bear_top+safe_atr*NEAR_DISTANCE
                     and c.close >= ob.bear_bot-safe_atr*NEAR_DISTANCE)
        bull_allowed = not NEAR_OB or bull_near
        bear_allowed = not NEAR_OB or bear_near

        # Age existing FVGs before detecting the new three-candle formations.
        for f in state.fvgs:
            f.age += 1
        state.fvgs = [f for f in state.fvgs if f.age <= MAX_AGE]
        if idx >= 2:
            middle = bars[idx-1]
            candle_range = max(middle.high-middle.low, 1e-12)
            body_ratio = abs(middle.close-middle.open)/candle_range
            range_ratio = candle_range/safe_atr
            if c.low > bars[idx-2].high:
                state.fvgs.append(FVG(c.low, bars[idx-2].high, 1, 0,
                                      (c.low-bars[idx-2].high)/safe_atr,
                                      body_ratio, range_ratio))
            if c.high < bars[idx-2].low:
                state.fvgs.append(FVG(bars[idx-2].low, c.high, -1, 0,
                                      (bars[idx-2].low-c.high)/safe_atr,
                                      body_ratio, range_ratio))
        state.fvgs = state.fvgs[-MAX_MEMORY:]
        min_gap, min_body, min_range, break_buffer = _quality(FILTER_MODE)
        buy = sell = False
        for f in reversed(state.fvgs):
            quality = FILTER_MODE == "خاموش" or (
                f.gap_atr >= min_gap and f.body_ratio >= min_body and f.range_atr >= min_range)
            buffer = safe_atr*break_buffer
            bull_inversion = f.direction == -1 and c.close > f.top+buffer
            bear_inversion = f.direction == 1 and c.close < f.bottom-buffer
            if bull_inversion or bear_inversion:
                if quality and runtime.account.get_open_position_for_source if False else False:
                    pass
                if quality and not buy and not sell and runtime.account.get_open_position(state_symbol_placeholder := "", METHOD) is None:
                    if bull_inversion and bull_allowed and rsi_ok_buy and adx_ok:
                        buy = True
                    if bear_inversion and bear_allowed and rsi_ok_sell and adx_ok:
                        sell = True
                state.fvgs.remove(f)
        if not (buy or sell):
            return None
        direction = 1 if buy else -1
        entry = c.close
        risk = safe_atr*SL_MULTIPLIER
        stop = entry-risk if direction == 1 else entry+risk
        return {
            "direction": direction, "entry": entry, "stop": stop,
            "tp1": entry+direction*risk*TP_RR[0],
            "tp2": entry+direction*risk*TP_RR[1],
            "tp3": entry+direction*risk*TP_RR[2],
            "source": "IFVG + VALID H1 ORDER BLOCK",
        }

    def _manage(self, symbol: str, candle: Candle, when: str) -> None:
        pos = runtime.account.get_open_position(symbol, METHOD)
        if pos is None or pos.closed or (pos.opened_at and when <= pos.opened_at):
            return
        long_side = pos.side is Side.LONG
        stop_hit = candle.low <= pos.stop if long_side else candle.high >= pos.stop
        if stop_hit:
            price = pos.stop
            runtime.account._close_fraction(pos, 1.0, price)
            pos.closed = True
            self._closed(pos, when, "SL", price)
            self.notify(f"🛑 حد ضرر فعال شد | {symbol}\nخروج: {price:g}\nمعامله دمو؛ معاملات واقعی خاموش")
            return
        target_hit = lambda price: candle.high >= price if long_side else candle.low <= price
        if not pos.tp1_done and target_hit(pos.tp1):
            runtime.account._close_fraction(pos, TP1_FRACTION, pos.tp1)
            pos.tp1_done = True
            if MOVE_BE:
                pos.stop = pos.entry
            self.notify(f"🎯 TP1 فعال شد | {symbol}\nقیمت: {pos.tp1:g}\n۳۳٪ حجم بسته شد؛ استاپ: {pos.stop:g}")
            moved_hit = candle.low <= pos.stop if long_side else candle.high >= pos.stop
            if moved_hit:
                runtime.account._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                self._closed(pos, when, "BREAK_EVEN_STOP", pos.stop)
                runtime.persist_demo_state()
                return
        elif pos.tp1_done and not pos.tp2_done and target_hit(pos.tp2):
            runtime.account._close_fraction(pos, TP2_FRACTION, pos.tp2)
            pos.tp2_done = True
            if MOVE_TP1:
                pos.stop = pos.tp1
            self.notify(f"🎯 TP2 فعال شد | {symbol}\nقیمت: {pos.tp2:g}\n۳۳٪ دیگر بسته شد؛ استاپ: {pos.stop:g}")
            moved_hit = candle.low <= pos.stop if long_side else candle.high >= pos.stop
            if moved_hit:
                runtime.account._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                self._closed(pos, when, "TP1_TRAILING_STOP", pos.stop)
                runtime.persist_demo_state()
                return
        elif pos.tp2_done and not pos.tp3_done and target_hit(pos.tp3):
            runtime.account._close_fraction(pos, 1.0, pos.tp3)
            pos.tp3_done = True
            pos.closed = True
            self._closed(pos, when, "TP3", pos.tp3)
            self.notify(f"🏆 TP3 تکمیل شد | {symbol}\nقیمت خروج: {pos.tp3:g}\nباقی‌مانده بسته شد")
        runtime.persist_demo_state()

    def _closed(self, pos, when: str, exit_type: str, price: float):
        runtime.closed_trade_events.append({
            "symbol": pos.symbol, "side": pos.side.value, "method": METHOD,
            "type": "POSITION_CLOSED", "exit_type": exit_type, "entry": pos.entry,
            "price": price, "opened_at": pos.opened_at, "time": when,
            "realized_pnl": pos.realized_pnl,
            "outcome": "WIN" if pos.realized_pnl > 1e-9 else "LOSS" if pos.realized_pnl < -1e-9 else "BREAKEVEN",
        })
        runtime.persist_demo_state()

    def _open(self, symbol: str, signal: dict, when: str) -> bool:
        direction = signal["direction"]
        side = Side.LONG if direction == 1 else Side.SHORT
        entry, stop = signal["entry"], signal["stop"]
        risk_distance = abs(entry-stop)
        # Pine default quantity is 10% of equity. Convert that notional sizing
        # into the demo ledger's risk-percent sizing convention.
        risk_percent = 10.0*risk_distance/entry
        try:
            pos = runtime.account.open_position(
                symbol, side, entry, stop, opened_at=when,
                risk_percent=risk_percent, risk_reward=3.0,
                method=METHOD, signal_sources=(METHOD,),
                tp1_fraction=TP1_FRACTION, tp2_fraction=TP2_FRACTION,
            )
            pos.tp1, pos.tp2, pos.tp3 = signal["tp1"], signal["tp2"], signal["tp3"]
        except ValueError as exc:
            signal = dict(signal)
            signal["registration_error"] = str(exc)
            self._emit(symbol, signal, when, False)
            return False
        runtime.signal_count += 1
        runtime.persist_demo_state()
        self._emit(symbol, signal, when, True)
        return True

    def _emit(self, symbol: str, s: dict, when: str, registered: bool):
        payload = {
            "symbol": symbol, "side": "BUY" if s["direction"] == 1 else "SELL",
            "entry": s["entry"], "stop": s["stop"], "tp1": s["tp1"],
            "tp2": s["tp2"], "tp3": s["tp3"], "source": s["source"],
            "timeframe": TIMEFRAME, "time": when, "demo_registered": registered,
        }
        if self.notify_signal:
            self.notify_signal(payload)
        else:
            self.notify(
                f"🚨 {payload['source']} | {payload['side']} | {symbol} | ۱۵ دقیقه\n"
                f"ورود: {payload['entry']:g}\nحد ضرر: {payload['stop']:g}\n"
                f"TP1: {payload['tp1']:g}\nTP2: {payload['tp2']:g}\nTP3: {payload['tp3']:g}\n"
                + ("در حساب دمو ثبت شد؛ معاملات واقعی خاموش" if registered else
                   f"ثبت دمو ناموفق: {s.get('registration_error','نامشخص')}؛ معاملات واقعی خاموش")
            )

    def scan_once(self) -> dict[str, int]:
        manual = list(dict.fromkeys(runtime.manual_symbols))
        active = [p.symbol for p in runtime.account.open_positions if p.method == METHOD]
        symbols = list(dict.fromkeys(manual+active))
        signals = errors = 0
        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, TIMEFRAME, 600)
                now = int(time.time()*1000)
                bars = []
                for row in rows:
                    if len(row) < 6:
                        continue
                    ts = int(row[0])
                    if ts+TF_MS > now:
                        continue
                    o,h,l,c,v = map(float,row[1:6])
                    if not all(math.isfinite(x) for x in (o,h,l,c,v)) or min(o,h,l,c)<=0 or v<0:
                        continue
                    bars.append(Candle(ts,o,h,l,c,v))
                bars = sorted({x.timestamp:x for x in bars}.values(),key=lambda x:x.timestamp)
                if not bars:
                    continue
                state = SymbolState()
                h1 = _confirmed_h1(bars)
                h1_atr = _atr(h1,14)
                h1_states: list[OBState] = []
                ob = state.ob
                for hi in range(len(h1)):
                    _update_ob(ob,h1,h1_atr,hi)
                    # security(...)[1] with lookahead_on: only previous completed H1 state is visible.
                    h1_states.append(OBState(**vars(ob)))
                h1_index = {b.timestamp//H1_MS:i for i,b in enumerate(h1)}
                start = max(0,len(bars)-min(len(bars),600))
                for idx in range(start,len(bars)):
                    candle=bars[idx]
                    hour=(candle.timestamp//H1_MS)-1
                    hi=h1_index.get(hour)
                    if hi is None:
                        h1_states_for_bar=OBState()
                    else:
                        h1_states_for_bar=h1_states[hi]
                    # Keep a per-symbol history and FVG memory across new bars.
                    # State is reconstructed below from all confirmed candles on each scan.
                    state.bars=bars[:idx+1]
                    state.ob=h1_states_for_bar
                    signal=self._signal_on_bar(state,idx,h1,h1_states)
                    when=datetime.fromtimestamp((candle.timestamp+TF_MS)/1000,timezone.utc).isoformat()
                    self._manage(symbol,candle,when)
                    if idx==len(bars)-1 and signal and symbol in manual and runtime.account.get_open_position(symbol,METHOD) is None:
                        if self._open(symbol,signal,when):
                            signals+=1
            except Exception:
                errors+=1
                log.exception("IFVG H1 OB scan failed for %s",symbol)
        runtime.selected_symbols=manual
        runtime.last_scan_at=datetime.now(timezone.utc)
        runtime.scanner_state="RUNNING" if errors==0 else "RUNNING_WITH_ERRORS"
        return {"symbols":len(symbols),"signals":signals,"errors":errors}

    def run_forever(self, interval_seconds: int=60):
        while True:
            started=time.monotonic()
            summary=self.scan_once()
            log.info("Botkeep 15m IFVG + Valid H1 OB scan completed: %s",summary)
            time.sleep(max(1,interval_seconds-(time.monotonic()-started)))
