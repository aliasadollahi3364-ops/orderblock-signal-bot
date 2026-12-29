"""IFVG Sniper + Valid H1 Order Block — faithful Botkeep Python port.

Only confirmed 15-minute candles are evaluated. H1 order blocks are built
from completed hourly candles and exposed only after the hour closes.
All orders are simulated in the demo ledger; no live order API is called.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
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
ATR_LENGTH = 14
# Stop settings copied from IFVG Sniper 2.txt (Pine defaults).
SL_MODE = "خودکار"
SL_PIVOT_LENGTH, SL_LOOKBACK, SL_BUFFER_TICKS = 5, 20, 5
TP_RR = (1.0, 2.0, 5.0)
TP1_FRACTION, TP2_FRACTION = 0.40, 0.30
MOVE_BE, MOVE_TP1 = True, True
WICK_RATIO = max(1.0, float(os.getenv("BOTKEEP_IFVG_WICK_RATIO", "2.0")))
OB_NEED_FVG = os.getenv("BOTKEEP_IFVG_OB_NEED_FVG", "true").lower() == "true"
OB_NEED_SWEEP = os.getenv("BOTKEEP_IFVG_OB_NEED_SWEEP", "false").lower() == "true"
SWEEP_LOOKBACK = max(3, min(50, int(os.getenv("BOTKEEP_IFVG_SWEEP_LOOKBACK", "10"))))
OB_FIRST_ONLY = os.getenv("BOTKEEP_IFVG_OB_FIRST_ONLY", "true").lower() == "true"

# New controls added in the user's updated Pine source.
USE_IFVG = os.getenv("BOTKEEP_IFVG_USE_IFVG", "true").lower() == "true"
USE_RETEST = os.getenv("BOTKEEP_IFVG_USE_OB_RETEST", "true").lower() == "true"
USE_EMA = os.getenv("BOTKEEP_IFVG_USE_EMA", "false").lower() == "true"
EMA_LENGTH = max(1, int(os.getenv("BOTKEEP_IFVG_EMA_LENGTH", "200")))
EMA_TIMEFRAME = os.getenv("BOTKEEP_IFVG_EMA_TIMEFRAME", "60")
TP1_FRACTION = min(0.98, max(0.01, float(os.getenv("BOTKEEP_IFVG_TP1_PERCENT", "40")) / 100))
TP2_FRACTION = min(0.98, max(0.01, float(os.getenv("BOTKEEP_IFVG_TP2_PERCENT", "30")) / 100))


def _rma(values: list[float], length: int) -> list[float]:
    out = [float("nan")] * len(values)
    if length <= 0:
        return out
    start = None
    for i in range(length-1, len(values)):
        window = values[i-length+1:i+1]
        if all(math.isfinite(v) for v in window):
            start = i-length+1
            current = sum(window)/length
            out[i] = current
            break
    if start is None:
        return out
    for i in range(start+length, len(values)):
        if math.isfinite(values[i]):
            current = (current*(length-1)+values[i])/length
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


def _timeframe_ms(timeframe: str) -> int:
    """Convert common TradingView timeframe strings to milliseconds."""
    value = timeframe.strip().upper()
    if value in {"D", "1D"}:
        return 86_400_000
    if value in {"W", "1W"}:
        return 604_800_000
    if value in {"M", "1M"}:
        return 2_592_000_000
    match = re.fullmatch(r"(\d+)([SMHDW]?)", value)
    if not match:
        raise ValueError(f"Unsupported EMA timeframe: {timeframe}")
    amount = int(match.group(1))
    unit = match.group(2) or "M"
    scale = {"S": 1_000, "M": 60_000, "H": 3_600_000,
             "D": 86_400_000, "W": 604_800_000}[unit]
    return amount * scale


def _ccxt_timeframe(timeframe: str) -> str:
    """Translate Pine timeframe inputs to common CCXT timeframe notation."""
    value = timeframe.strip().upper()
    if value in {"D", "1D"}:
        return "1d"
    if value in {"W", "1W"}:
        return "1w"
    if value in {"M", "1M"}:
        return "1M"
    match = re.fullmatch(r"(\d+)([SMHDW]?)", value)
    if not match:
        raise ValueError(f"Unsupported EMA timeframe: {timeframe}")
    amount = int(match.group(1))
    unit = match.group(2) or "M"
    if unit == "M":
        return f"{amount // 60}h" if amount >= 60 and amount % 60 == 0 else f"{amount}m"
    return f"{amount}{unit.lower()}"


def _ema_filter_value(rows: list[list[float]], chart_timestamp: int,
                      timeframe: str, length: int) -> float:
    """Return EMA of the previous fully closed EMA-timeframe candle.

    This mirrors request.security(..., ta.ema(close, length)[1],
    lookahead=barmerge.lookahead_on) without using an unfinished candle.
    """
    interval = _timeframe_ms(timeframe)
    bucket_start = (chart_timestamp // interval) * interval
    completed = []
    for row in rows:
        if len(row) < 6:
            continue
        ts = int(row[0])
        if ts + interval <= bucket_start:
            close = float(row[4])
            if math.isfinite(close) and close > 0:
                completed.append((ts, close))
    completed.sort()
    if len(completed) < length:
        return float("nan")
    values = _ema([close for _, close in completed], length)
    return values[-1] if values else float("nan")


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
    gains, losses = [float("nan")], [float("nan")]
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
    bull_score: float | None = None
    bear_score: float | None = None
    pb_score: float | None = None
    ps_score: float | None = None
    swing_high: float | None = None
    swing_low: float | None = None
    pb_top: float | None = None
    pb_bot: float | None = None
    pb_time: int | None = None
    pb_bar: int | None = None
    pb_break: int | None = None
    ps_top: float | None = None
    ps_bot: float | None = None
    ps_time: int | None = None
    ps_bar: int | None = None
    ps_break: int | None = None


@dataclass
class SymbolState:
    last_bar: int | None = None
    bars: list[Candle] = field(default_factory=list)
    fvgs: list[FVG] = field(default_factory=list)
    ob: OBState = field(default_factory=OBState)
    processed_h1: int | None = None
    bull_touched: bool = False
    bear_touched: bool = False
    last_bull_start: int | None = None
    last_bear_start: int | None = None
    bull_used_start: int | None = None
    bear_used_start: int | None = None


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
    """Build confirmed H1 OBs and rank every opposing-candle candidate (0-100)."""
    c = h1[idx]
    switches = runtime.ifvg_settings
    need_fvg = switches.get("ob_need_fvg", OB_NEED_FVG)
    need_sweep = switches.get("ob_need_sweep", OB_NEED_SWEEP)
    sweep_lookback = max(3, min(50, int(switches.get("sweep_lookback", SWEEP_LOOKBACK))))
    min_score = max(0.0, min(100.0, float(switches.get("ob_min_score", 60))))
    score_volume = switches.get("ob_score_volume", True)
    score_sweep = switches.get("ob_score_sweep", True)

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
    bull_break = state.swing_high is not None and c.close > state.swing_high
    bear_break = state.swing_low is not None and c.close < state.swing_low

    def rank_candidate(source_idx: int, offset: int, direction: int, broken_level: float):
        source = h1[source_idx]
        atr_source = atrs[source_idx]
        atr_break = atrs[idx]
        if not math.isfinite(atr_source) or atr_source <= 0 or not math.isfinite(atr_break) or atr_break <= 0:
            return None
        candle_range = max(source.high-source.low, 1e-12)
        body_ratio = abs(source.close-source.open)/candle_range
        zone_atr = candle_range/atr_source
        recency_score = max(0.0, 1.0-(offset-1)/max(OB_SEARCH, 1))
        body_score = min(body_ratio/0.60, 1.0)
        zone_score = 1.0-min(zone_atr/2.0, 1.0)
        volume_window = h1[max(0, source_idx-19):source_idx+1]
        avg_volume = sum(x.volume for x in volume_window)/len(volume_window) if volume_window else 0.0
        volume_ratio = source.volume/avg_volume if avg_volume > 0 else 1.0
        volume_score = min(volume_ratio/2.0, 1.0) if score_volume else 0.5
        break_strength = max(
            ((c.close-broken_level) if direction == 1 else (broken_level-c.close))/atr_break,
            0.0,
        )
        break_score = min(break_strength/1.5, 1.0)
        later = h1[source_idx+1:min(idx+1, source_idx+sweep_lookback+1)]
        if direction == 1:
            swept = bool(later) and source.low < min(x.low for x in later)
        else:
            swept = bool(later) and source.high > max(x.high for x in later)
        sweep_score = (1.0 if swept else 0.0) if score_sweep else 0.5
        if need_sweep and not swept:
            return None
        score = (
            20.0*body_score + 20.0*zone_score + 15.0*recency_score
            + 15.0*volume_score + 15.0*break_score + 15.0*sweep_score
        )
        return score

    if bull_break:
        broken_level = state.swing_high
        state.swing_high = None
        best_idx, best_score = None, -1.0
        for offset in range(1, min(OB_SEARCH, idx)+1):
            source_idx = idx-offset
            source = h1[source_idx]
            if source.close >= source.open:
                continue
            score = rank_candidate(source_idx, offset, 1, broken_level)
            if score is not None and score > best_score:
                best_idx, best_score = source_idx, score
        if best_idx is not None and best_score >= min_score:
            source = h1[best_idx]
            state.pb_top, state.pb_bot = source.open, source.low
            state.pb_time, state.pb_bar, state.pb_break = source.timestamp, best_idx, idx
            state.pb_score = best_score

    if bear_break:
        broken_level = state.swing_low
        state.swing_low = None
        best_idx, best_score = None, -1.0
        for offset in range(1, min(OB_SEARCH, idx)+1):
            source_idx = idx-offset
            source = h1[source_idx]
            if source.close <= source.open:
                continue
            score = rank_candidate(source_idx, offset, -1, broken_level)
            if score is not None and score > best_score:
                best_idx, best_score = source_idx, score
        if best_idx is not None and best_score >= min_score:
            source = h1[best_idx]
            state.ps_top, state.ps_bot = source.high, source.open
            state.ps_time, state.ps_bar, state.ps_break = source.timestamp, best_idx, idx
            state.ps_score = best_score

    atr = atrs[idx]
    if state.pb_time is not None and state.pb_bar is not None and state.pb_break is not None:
        d = idx-state.pb_bar
        strong = any(
            math.isfinite(atrs[k]) and atrs[k] > 0
            and h1[k].close-h1[k].open >= atrs[k]*OB_MIN_DISPLACEMENT
            for k in range(state.pb_bar+1, idx+1)
        )
        gap = not need_fvg
        if need_fvg and d >= 2:
            gap = any(h1[k].low > h1[k-2].high for k in range(state.pb_bar+2, idx+1))
        if c.close < state.pb_bot:
            state.pb_time = state.pb_bar = state.pb_break = None
            state.pb_score = None
        elif strong and gap:
            state.bull_top, state.bull_bot = state.pb_top, state.pb_bot
            state.bull_start, state.bull_age = state.pb_time, 0
            state.bull_score = state.pb_score
            state.pb_time = state.pb_bar = state.pb_break = None
            state.pb_score = None
        elif idx-state.pb_break >= 2:
            state.pb_time = state.pb_bar = state.pb_break = None
            state.pb_score = None

    if state.ps_time is not None and state.ps_bar is not None and state.ps_break is not None:
        d = idx-state.ps_bar
        strong = any(
            math.isfinite(atrs[k]) and atrs[k] > 0
            and h1[k].open-h1[k].close >= atrs[k]*OB_MIN_DISPLACEMENT
            for k in range(state.ps_bar+1, idx+1)
        )
        gap = not need_fvg
        if need_fvg and d >= 2:
            gap = any(h1[k].high < h1[k-2].low for k in range(state.ps_bar+2, idx+1))
        if c.close > state.ps_top:
            state.ps_time = state.ps_bar = state.ps_break = None
            state.ps_score = None
        elif strong and gap:
            state.bear_top, state.bear_bot = state.ps_top, state.ps_bot
            state.bear_start, state.bear_age = state.ps_time, 0
            state.bear_score = state.ps_score
            state.ps_time = state.ps_bar = state.ps_break = None
            state.ps_score = None
        elif idx-state.ps_break >= 2:
            state.ps_time = state.ps_bar = state.ps_break = None
            state.ps_score = None

    if state.bull_bot is not None and c.close < state.bull_bot:
        state.bull_top = state.bull_bot = state.bull_start = None
        state.bull_score = None
        state.bull_age = 100000
    if state.bear_top is not None and c.close > state.bear_top:
        state.bear_top = state.bear_bot = state.bear_start = None
        state.bear_score = None
        state.bear_age = 100000
    if state.bull_age > OB_MAX_AGE:
        state.bull_top = state.bull_bot = state.bull_start = None
        state.bull_score = None
    if state.bear_age > OB_MAX_AGE:
        state.bear_top = state.bear_bot = state.bear_start = None
        state.bear_score = None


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

    def _signal_on_bar(self, state: SymbolState, idx: int, ob: OBState,
                       allow_signal: bool, atrs: list[float],
                       rsi_values: list[float], adx_values: list[float],
                       ema_value: float = float("nan"),
                       diagnostics: dict[str, int] | None = None) -> dict | None:
        bars = state.bars
        candle = bars[idx]
        atr = atrs[idx]
        if not math.isfinite(atr) or atr <= 0:
            if diagnostics is not None and allow_signal:
                diagnostics["atr_not_ready"] = diagnostics.get("atr_not_ready", 0) + 1
            return None
        if diagnostics is not None and allow_signal:
            diagnostics["atr_ready"] = diagnostics.get("atr_ready", 0) + 1
        safe_atr = max(atr, 1e-12)
        switches = runtime.ifvg_settings
        use_rsi = switches.get("use_rsi", USE_RSI)
        use_adx = switches.get("use_adx", USE_ADX)
        use_ema = switches.get("use_ema", USE_EMA)
        use_near_ob = switches.get("near_ob", NEAR_OB)
        use_ifvg = switches.get("use_ifvg", USE_IFVG)
        use_retest = switches.get("use_ob_retest", USE_RETEST)
        use_quality = switches.get("use_quality_filter", True)
        use_engulf = switches.get("use_engulf", True)
        use_pin = switches.get("use_pin", True)
        rsi_buy_ok = not use_rsi or (math.isfinite(rsi_values[idx]) and rsi_values[idx] <= RSI_BUY_MAX)
        rsi_sell_ok = not use_rsi or (math.isfinite(rsi_values[idx]) and rsi_values[idx] >= RSI_SELL_MIN)
        adx_ok = not use_adx or (math.isfinite(adx_values[idx]) and adx_values[idx] >= ADX_MINIMUM)
        ema_buy_ok = not use_ema or (math.isfinite(ema_value) and candle.close > ema_value)
        ema_sell_ok = not use_ema or (math.isfinite(ema_value) and candle.close < ema_value)
        bull_near = (ob.bull_top is not None and ob.bull_bot is not None
                     and candle.close >= ob.bull_bot-safe_atr*NEAR_DISTANCE
                     and candle.close <= ob.bull_top+safe_atr*NEAR_DISTANCE)
        bear_near = (ob.bear_top is not None and ob.bear_bot is not None
                     and candle.close <= ob.bear_top+safe_atr*NEAR_DISTANCE
                     and candle.close >= ob.bear_bot-safe_atr*NEAR_DISTANCE)
        bull_allowed = not use_near_ob or bull_near
        bear_allowed = not use_near_ob or bear_near

        for fvg in state.fvgs:
            fvg.age += 1
        state.fvgs = [fvg for fvg in state.fvgs if fvg.age <= MAX_AGE]
        if idx >= 2:
            middle = bars[idx-1]
            middle_range = max(middle.high-middle.low, 1e-12)
            body_ratio = abs(middle.close-middle.open)/middle_range
            range_ratio = middle_range/safe_atr
            if candle.low > bars[idx-2].high:
                state.fvgs.append(FVG(candle.low, bars[idx-2].high, 1, 0,
                                      (candle.low-bars[idx-2].high)/safe_atr,
                                      body_ratio, range_ratio))
            if candle.high < bars[idx-2].low:
                state.fvgs.append(FVG(bars[idx-2].low, candle.high, -1, 0,
                                      (bars[idx-2].low-candle.high)/safe_atr,
                                      body_ratio, range_ratio))
        while len(state.fvgs) > MAX_MEMORY:
            state.fvgs.pop(0)

        min_gap, min_body, min_range, break_buffer = _quality(FILTER_MODE)
        buy_signal = sell_signal = False
        buy_source = sell_source = ""
        for fvg in reversed(state.fvgs[:]):
            quality_ok = (not use_quality or FILTER_MODE == "خاموش") or (
                fvg.gap_atr >= min_gap and fvg.body_ratio >= min_body
                and fvg.range_atr >= min_range)
            buffer = safe_atr*break_buffer
            bullish_inversion = fvg.direction == -1 and candle.close > fvg.top+buffer
            bearish_inversion = fvg.direction == 1 and candle.close < fvg.bottom-buffer
            if bullish_inversion or bearish_inversion:
                if diagnostics is not None and allow_signal:
                    diagnostics["ifvg_inversions"] = diagnostics.get("ifvg_inversions", 0) + 1
                    if not quality_ok:
                        diagnostics["ifvg_quality_rejected"] = diagnostics.get("ifvg_quality_rejected", 0) + 1
                    elif not use_ifvg:
                        diagnostics["ifvg_engine_disabled"] = diagnostics.get("ifvg_engine_disabled", 0) + 1
                    else:
                        side_near = bull_allowed if bullish_inversion else bear_allowed
                        side_rsi = rsi_buy_ok if bullish_inversion else rsi_sell_ok
                        side_ema = ema_buy_ok if bullish_inversion else ema_sell_ok
                        if not side_near:
                            diagnostics["ifvg_distance_rejected"] = diagnostics.get("ifvg_distance_rejected", 0) + 1
                        if not side_rsi:
                            diagnostics["ifvg_rsi_rejected"] = diagnostics.get("ifvg_rsi_rejected", 0) + 1
                        if not adx_ok:
                            diagnostics["ifvg_adx_rejected"] = diagnostics.get("ifvg_adx_rejected", 0) + 1
                        if not side_ema:
                            diagnostics["ifvg_ema_rejected"] = diagnostics.get("ifvg_ema_rejected", 0) + 1
                if allow_signal and quality_ok and not buy_signal and not sell_signal:
                    if use_ifvg and bullish_inversion and bull_allowed and rsi_buy_ok and adx_ok and ema_buy_ok:
                        buy_signal = True
                        buy_source = "IFVG + VALID H1 ORDER BLOCK"
                    if use_ifvg and bearish_inversion and bear_allowed and rsi_sell_ok and adx_ok and ema_sell_ok:
                        sell_signal = True
                        sell_source = "IFVG + VALID H1 ORDER BLOCK"
                state.fvgs.remove(fvg)

        # H1 OB retest/rejection engine, matching the updated Pine source.
        bull_start_changed = ob.bull_start is not None and ob.bull_start != state.last_bull_start
        bear_start_changed = ob.bear_start is not None and ob.bear_start != state.last_bear_start
        if bull_start_changed or ob.bull_top is None or ob.bull_bot is None or candle.close < ob.bull_bot:
            state.bull_touched = False
        if bear_start_changed or ob.bear_top is None or ob.bear_bot is None or candle.close > ob.bear_top:
            state.bear_touched = False
        state.last_bull_start = ob.bull_start
        state.last_bear_start = ob.bear_start

        if ob.bull_top is not None and ob.bull_bot is not None and candle.low <= ob.bull_top and candle.close >= ob.bull_bot:
            state.bull_touched = True
        if ob.bear_top is not None and ob.bear_bot is not None and candle.high >= ob.bear_bot and candle.close <= ob.bear_top:
            state.bear_touched = True

        # Optional candle confirmation for H1 OB rejection, matching Pine:
        # Engulfing and Pin Bar are OR-combined; disabling both removes this gate.
        body_size = abs(candle.close - candle.open)
        upper_wick = candle.high - max(candle.open, candle.close)
        lower_wick = min(candle.open, candle.close) - candle.low
        previous = bars[idx - 1] if idx > 0 else None
        bull_engulf = bool(
            previous is not None and candle.close > candle.open
            and previous.close < previous.open
            and candle.close >= previous.open and candle.open <= previous.close
        )
        bear_engulf = bool(
            previous is not None and candle.close < candle.open
            and previous.close > previous.open
            and candle.close <= previous.open and candle.open >= previous.close
        )
        candle_range = candle.high - candle.low
        bull_pin = bool(
            candle_range > 0 and lower_wick >= body_size * WICK_RATIO
            and upper_wick <= candle_range * 0.25
        )
        bear_pin = bool(
            candle_range > 0 and upper_wick >= body_size * WICK_RATIO
            and lower_wick <= candle_range * 0.25
        )
        no_pattern = not use_engulf and not use_pin
        bull_pattern = no_pattern or (use_engulf and bull_engulf) or (use_pin and bull_pin)
        bear_pattern = no_pattern or (use_engulf and bear_engulf) or (use_pin and bear_pin)
        first_only = switches.get("ob_first_only", OB_FIRST_ONLY)
        bull_reject = (state.bull_touched and ob.bull_top is not None
                       and candle.close > ob.bull_top and candle.close > candle.open
                       and bull_pattern and (not first_only or ob.bull_start != state.bull_used_start))
        bear_reject = (state.bear_touched and ob.bear_bot is not None
                       and candle.close < ob.bear_bot and candle.close < candle.open
                       and bear_pattern and (not first_only or ob.bear_start != state.bear_used_start))

        if diagnostics is not None and allow_signal:
            if ob.bull_top is not None or ob.bear_top is not None:
                diagnostics["valid_h1_ob"] = diagnostics.get("valid_h1_ob", 0) + 1
            if state.bull_touched or state.bear_touched:
                diagnostics["ob_touched"] = diagnostics.get("ob_touched", 0) + 1
            if (bull_reject or bear_reject) and (
                not (rsi_buy_ok if bull_reject else rsi_sell_ok) or not adx_ok
                or not (ema_buy_ok if bull_reject else ema_sell_ok)
            ):
                diagnostics["ob_filter_rejected"] = diagnostics.get("ob_filter_rejected", 0) + 1
            if (state.bull_touched or state.bear_touched) and not (bull_pattern or bear_pattern):
                diagnostics["ob_candle_pattern_rejected"] = diagnostics.get("ob_candle_pattern_rejected", 0) + 1
            if (bull_reject or bear_reject) and use_retest:
                diagnostics["ob_rejection_candidates"] = diagnostics.get("ob_rejection_candidates", 0) + 1
        ob_buy = bool(use_retest and allow_signal and not (buy_signal or sell_signal)
                      and bull_reject and rsi_buy_ok and adx_ok and ema_buy_ok)
        ob_sell = bool(use_retest and allow_signal and not (buy_signal or sell_signal)
                       and bear_reject and rsi_sell_ok and adx_ok and ema_sell_ok)
        if bull_reject:
            state.bull_touched = False
            state.bull_used_start = ob.bull_start
        if bear_reject:
            state.bear_touched = False
            state.bear_used_start = ob.bear_start
        if ob_buy:
            buy_signal, buy_source = True, "H1 ORDER BLOCK RETEST"
        if ob_sell:
            sell_signal, sell_source = True, "H1 ORDER BLOCK RETEST"

        if not (buy_signal or sell_signal):
            return None
        direction = 1 if buy_signal else -1
        entry = candle.close

        # Match Pine's structural stop: valid H1 OB edge first in Auto/OB
        # mode; otherwise last confirmed 15m swing, then rolling 20-bar extreme.
        tick_size = max(entry * 1e-8, 1e-12)
        try:
            markets = getattr(self.market_data, "_markets", None) or self.market_data.load_markets()
            market = markets.get(getattr(self, "_active_symbol", ""))
            if market is not None and hasattr(self.market_data, "_market_tick_size"):
                tick_size = max(float(self.market_data._market_tick_size(market, entry)), 1e-12)
        except Exception:
            log.debug("Could not resolve exchange tick size; using conservative fallback", exc_info=True)

        swing_high = swing_low = None
        pivot_len = SL_PIVOT_LENGTH
        last_confirmable = idx - pivot_len
        for pivot_idx in range(pivot_len, last_confirmable + 1):
            window = bars[pivot_idx-pivot_len:pivot_idx+pivot_len+1]
            pivot = bars[pivot_idx]
            if len(window) != pivot_len*2+1:
                continue
            if pivot.high == max(x.high for x in window):
                swing_high = pivot.high
            if pivot.low == min(x.low for x in window):
                swing_low = pivot.low

        recent = bars[max(0, idx-SL_LOOKBACK+1):idx+1]
        recent_high = max(x.high for x in recent)
        recent_low = min(x.low for x in recent)
        if direction == 1:
            swing_sl = swing_low if swing_low is not None and swing_low < entry else recent_low
            ob_sl = ob.bull_bot
            ob_valid = ob_sl is not None and ob_sl < entry
        else:
            swing_sl = swing_high if swing_high is not None and swing_high > entry else recent_high
            ob_sl = ob.bear_top
            ob_valid = ob_sl is not None and ob_sl > entry

        use_ob_stop = SL_MODE != "سقف/کف" and ob_valid
        sl_base = ob_sl if use_ob_stop else swing_sl
        raw_stop = sl_base - direction * SL_BUFFER_TICKS * tick_size
        risk = max((entry - raw_stop) * direction, tick_size)
        stop = entry - direction * risk
        return {
            "direction": direction, "entry": entry, "stop": stop,
            "risk": risk,
            "tp1": entry+direction*risk*TP_RR[0],
            "tp2": entry+direction*risk*TP_RR[1],
            "tp3": entry+direction*risk*TP_RR[2],
            "source": buy_source if direction == 1 else sell_source,
            "ob_score": ob.bull_score if direction == 1 else ob.bear_score,
            "stop_basis": "H1_OB" if use_ob_stop else "SWING",
        }

    def open_kimchi_position(self, item: dict[str, Any]) -> bool:
        """Register a one-sided Kimchi signal in the same demo ledger and risk model."""
        base = str(item.get("symbol", "")).split("/", 1)[0].upper()
        requested = next((s for s in runtime.manual_symbols
                          if str(s).upper().replace("/", "").replace(":USDT", "").replace("-", "").startswith(base)), None)
        if not requested:
            log.info("Kimchi demo entry skipped; %s is not in the manual symbol list.", base)
            return False
        direction = -1 if float(item.get("gap_pct", 0)) >= 3.0 else 1 if float(item.get("gap_pct", 0)) <= -3.0 else 0
        if direction == 0:
            return False
        already_notified = False
        storage = runtime.storage
        try:
            # One entry per base/direction per UTC day. This check happens before
            # resolving/fetching WEEX so repeated 30s polls do not hit the ticker API.
            day = datetime.now(timezone.utc).date().isoformat()
            identity = hashlib.sha256(f"KIMCHI|{base}|{direction}|{day}".encode("utf-8")).hexdigest()
            if storage is not None and hasattr(storage, "claim_signal_notification"):
                already_notified = not storage.claim_signal_notification(identity, datetime.now(timezone.utc).isoformat())
                if storage.signal_was_opened(identity):
                    return False
            if any(
                p.method == "KIMCHI" and not p.closed
                and p.symbol.split("/", 1)[0].upper() == base
                for p in runtime.account.open_positions
            ):
                return False
            candidate = self.market_data.resolve_manual_symbol(requested)
            symbol = candidate.symbol

            rows = self.market_data.fetch_ohlcv(symbol, TIMEFRAME, 600)
            now_ms = int(time.time() * 1000)
            candles = []
            for row in rows:
                if len(row) < 6:
                    continue
                ts = int(row[0])
                if ts + TF_MS > now_ms:
                    continue
                o, h, low, close, volume = map(float, row[1:6])
                if (not all(math.isfinite(x) for x in (o, h, low, close, volume))
                        or min(o, h, low, close) <= 0 or volume < 0):
                    continue
                candles.append(Candle(ts, o, h, low, close, volume))
            candles = sorted({x.timestamp: x for x in candles}.values(), key=lambda x: x.timestamp)
            if len(candles) < 50:
                raise ValueError("برای محاسبه استاپ ساختاری حداقل ۵۰ کندل بسته‌شده ۱۵ دقیقه‌ای لازم است.")

            atrs = _atr(candles, ATR_LENGTH)
            atr = atrs[-1]
            if not math.isfinite(atr) or atr <= 0:
                raise ValueError("ATR معتبر برای ساخت حد ضرر در دسترس نیست.")
            h1 = _confirmed_h1(candles)
            if len(h1) < 20:
                raise ValueError("تاریخچه کافی کندل یک‌ساعته برای بررسی اردربلاک وجود ندارد.")
            h1_atrs = _atr(h1, 14)
            ob_builder = OBState()
            h1_state_after_close: list[OBState] = []
            for hidx in range(len(h1)):
                _update_ob(ob_builder, h1, h1_atrs, hidx)
                h1_state_after_close.append(OBState(**vars(ob_builder)))
            candle = candles[-1]
            hour_of_previous_close = candle.timestamp // H1_MS - 1
            h1_by_open = {bar.timestamp // H1_MS: i for i, bar in enumerate(h1)}
            h1_index = h1_by_open.get(hour_of_previous_close)
            ob = h1_state_after_close[h1_index] if h1_index is not None else OBState()

            entry = float(candidate.last_price or candle.close)
            if not math.isfinite(entry) or entry <= 0:
                raise ValueError("قیمت ورود WEEX معتبر نیست.")
            tick_size = max(entry * 1e-8, 1e-12)
            try:
                markets = getattr(self.market_data, "_markets", None) or self.market_data.load_markets()
                market = markets.get(symbol)
                if market is not None and hasattr(self.market_data, "_market_tick_size"):
                    tick_size = max(float(self.market_data._market_tick_size(market, entry)), 1e-12)
            except Exception:
                log.debug("Could not resolve WEEX tick size for Kimchi entry.", exc_info=True)

            pivot_len = SL_PIVOT_LENGTH
            swing_high = swing_low = None
            last_confirmable = len(candles) - 1 - pivot_len
            for pivot_idx in range(pivot_len, last_confirmable + 1):
                window = candles[pivot_idx-pivot_len:pivot_idx+pivot_len+1]
                pivot = candles[pivot_idx]
                if len(window) != pivot_len * 2 + 1:
                    continue
                if pivot.high == max(x.high for x in window):
                    swing_high = pivot.high
                if pivot.low == min(x.low for x in window):
                    swing_low = pivot.low
            recent = candles[max(0, len(candles)-SL_LOOKBACK):]
            recent_high = max(x.high for x in recent)
            recent_low = min(x.low for x in recent)
            if direction == 1:
                swing_sl = swing_low if swing_low is not None and swing_low < entry else recent_low
                ob_sl = ob.bull_bot
                ob_valid = ob_sl is not None and ob_sl < entry
            else:
                swing_sl = swing_high if swing_high is not None and swing_high > entry else recent_high
                ob_sl = ob.bear_top
                ob_valid = ob_sl is not None and ob_sl > entry
            use_ob_stop = SL_MODE != "سقف/کف" and ob_valid
            sl_base = ob_sl if use_ob_stop else swing_sl
            raw_stop = sl_base - direction * SL_BUFFER_TICKS * tick_size
            risk = (entry - raw_stop) * direction
            if not math.isfinite(risk) or risk <= 0:
                raise ValueError("استاپ ساختاری در سمت معتبر ورود قرار نگرفت؛ معامله دمو رد شد.")
            risk = max(risk, tick_size)
            stop = entry - direction * risk
            signal = {
                "direction": direction, "entry": entry, "stop": stop,
                "tp1": entry + direction * risk * TP_RR[0],
                "tp2": entry + direction * risk * TP_RR[1],
                "tp3": entry + direction * risk * TP_RR[2],
            }
            risk_percent = 10.0 * risk / entry
            position = runtime.account.open_position(
                symbol, Side.LONG if direction == 1 else Side.SHORT,
                entry, stop, opened_at=datetime.now(timezone.utc).isoformat(),
                risk_percent=risk_percent, risk_reward=TP_RR[2],
                method="KIMCHI", signal_sources=("KIMCHI",),
                tp1_fraction=TP1_FRACTION, tp2_fraction=TP2_FRACTION,
            )
            position.tp1, position.tp2, position.tp3 = signal["tp1"], signal["tp2"], signal["tp3"]
            if storage is not None and hasattr(storage, "mark_signal_opened"):
                storage.mark_signal_opened(identity)
            runtime.signal_count += 1
            runtime.persist_demo_state()
            self.notify(
                f"🌏 معامله دمو کیمچی ثبت شد | {symbol}\n"
                f"جهت: {'LONG' if direction == 1 else 'SHORT'} | اختلاف: {float(item['gap_pct']):+.2f}%\n"
                f"ورود WEEX: {entry:g}\nحد ضرر ساختاری: {stop:g}\n"
                f"TP1: {position.tp1:g} | TP2: {position.tp2:g} | TP3: {position.tp3:g}\n"
                f"مدیریت: {TP1_FRACTION*100:.0f}% در TP1، {TP2_FRACTION*100:.0f}% در TP2، باقی‌مانده در TP3؛ "
                "پس از TP1 استاپ ورود و پس از TP2 استاپ TP1. فقط دمو."
            )
            return True
        except Exception as exc:
            log.warning("Kimchi demo entry skipped for %s: %s", base, exc)
            if not already_notified:
                self.notify(f"⚠️ سیگنال کیمچی {base} بود، اما معامله دمو ثبت نشد: {exc}")
            return False

    def _manage(self, symbol: str, candle: Candle, when: str, method: str = METHOD) -> None:
        position = runtime.account.get_open_position(symbol, method)
        if position is None or position.closed or (position.opened_at and when <= position.opened_at):
            return
        long_side = position.side is Side.LONG
        stop_hit = candle.low <= position.stop if long_side else candle.high >= position.stop
        if stop_hit:
            price = position.stop
            runtime.account._close_fraction(position, 1.0, price)
            position.closed = True
            self._closed(position, when, "SL", price)
            return

        def reached(target: float) -> bool:
            return candle.high >= target if long_side else candle.low <= target

        # Pine keeps all three exit orders active. Process every target reached
        # on this completed candle, while giving the currently active stop priority.
        if not position.tp1_done and reached(position.tp1):
            runtime.account._close_fraction(position, TP1_FRACTION, position.tp1)
            position.tp1_done = True
            if MOVE_BE:
                position.stop = position.entry
            self.notify(f"🎯 TP1 فعال شد | {symbol}\\nقیمت: {position.tp1:g}\\n{TP1_FRACTION*100:.0f}٪ حجم بسته شد؛ استاپ: {position.stop:g}")
            moved_stop_hit = candle.low <= position.stop if long_side else candle.high >= position.stop
            if moved_stop_hit:
                runtime.account._close_fraction(position, 1.0, position.stop)
                position.closed = True
                self._closed(position, when, "BREAK_EVEN_STOP", position.stop)
                runtime.persist_demo_state()
                return

        if position.tp1_done and not position.tp2_done and reached(position.tp2):
            runtime.account._close_fraction(position, TP2_FRACTION, position.tp2)
            position.tp2_done = True
            if MOVE_TP1:
                position.stop = position.tp1
            self.notify(f"🎯 TP2 فعال شد | {symbol}\\nقیمت: {position.tp2:g}\\n{TP2_FRACTION*100:.0f}٪ دیگر بسته شد؛ استاپ: {position.stop:g}")
            moved_stop_hit = candle.low <= position.stop if long_side else candle.high >= position.stop
            if moved_stop_hit:
                runtime.account._close_fraction(position, 1.0, position.stop)
                position.closed = True
                self._closed(position, when, "TP1_TRAILING_STOP", position.stop)
                runtime.persist_demo_state()
                return

        if position.tp2_done and not position.tp3_done and reached(position.tp3):
            runtime.account._close_fraction(position, 1.0, position.tp3)
            position.tp3_done = True
            position.closed = True
            self._closed(position, when, "TP3", position.tp3)
        runtime.persist_demo_state()

    def _closed(self, pos, when: str, exit_type: str, price: float):
        # The ledger's realized_pnl includes exit fees but the entry fee is
        # deducted from balance at open; include it for the final trade result.
        entry_fee = pos.quantity_initial * pos.entry * runtime.account.fee_rate
        net_pnl = pos.realized_pnl - entry_fee
        margin = float(pos.margin_allocated or 0.0)
        if margin <= 0:
            margin = (pos.quantity_initial * pos.entry) / max(runtime.account.leverage, 1e-12)
        pnl_percent = net_pnl / margin * 100.0 if margin > 0 else 0.0
        outcome = "WIN" if net_pnl > 1e-9 else "LOSS" if net_pnl < -1e-9 else "BREAKEVEN"
        runtime.closed_trade_events.append({
            "symbol": pos.symbol, "side": pos.side.value, "method": pos.method,
            "type": "POSITION_CLOSED", "exit_type": exit_type, "entry": pos.entry,
            "price": price, "opened_at": pos.opened_at, "time": when,
            "realized_pnl": net_pnl, "entry_fee": entry_fee,
            "margin_return_pct": pnl_percent, "outcome": outcome,
        })
        runtime.persist_demo_state()
        outcome_label = {"WIN": "سودده 🟢", "LOSS": "ضررده 🔴", "BREAKEVEN": "سربه‌سر ⚪"}[outcome]
        exit_labels = {
            "TP3": "حد سود سوم",
            "SL": "حد ضرر اولیه",
            "BREAK_EVEN_STOP": "استاپ سربه‌سر پس از TP1",
            "TP1_TRAILING_STOP": "استاپ محافظتی TP1 پس از TP2",
        }
        self.notify(
            f"📊 نتیجه نهایی معامله | {pos.symbol}\n"
            f"استراتژی: {pos.method} | جهت: {pos.side.value}\n"
            f"نتیجه: {outcome_label} | علت بسته‌شدن: {exit_labels.get(exit_type, exit_type)}\n"
            f"ورود: {pos.entry:g} | خروج نهایی: {price:g}\n"
            f"برآیند خالص با احتساب کارمزد ورود و خروج: {net_pnl:+.4f} USDT\n"
            f"بازده نسبت به مارجین مصرف‌شده: {pnl_percent:+.2f}%\n"
            f"کارمزد ورود: {entry_fee:.4f} USDT (کارمزد خروج در برآیند لحاظ شده)\n"
            f"موجودی حساب دمو: {float(runtime.account.balance or 0):.2f} USDT\n"
            "معاملات واقعی: خاموش"
        )

    def _open(self, symbol: str, signal: dict, when: str) -> bool:
        # The same confirmed candle can be revisited on every scan and after a
        # restart. Claim its stable identity before opening or notifying.
        identity = "|".join((
            METHOD, symbol, str(signal["direction"]), str(signal.get("source", "")), when,
        ))
        signal_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        storage = runtime.storage
        if storage is not None and hasattr(storage, "claim_signal_notification"):
            already_notified = not storage.claim_signal_notification(signal_id, when)
            if storage.signal_was_opened(signal_id):
                log.info("Already-opened signal suppressed: %s %s %s", symbol, signal.get("source"), when)
                return False
        else:
            already_notified = signal_id in runtime.seen_signal_ids
            if signal_id in runtime.opened_signal_ids:
                return False
            runtime.seen_signal_ids.add(signal_id)

        # A previous attempt may have emitted the signal alert but failed to
        # reserve demo margin. Retry registration on later scans without
        # sending the same alert again.
        if runtime.account.get_open_position(symbol, METHOD) is not None:
            return False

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
                risk_percent=risk_percent, risk_reward=TP_RR[2],
                method=METHOD, signal_sources=(METHOD,),
                tp1_fraction=TP1_FRACTION, tp2_fraction=TP2_FRACTION,
            )
            pos.tp1, pos.tp2, pos.tp3 = signal["tp1"], signal["tp2"], signal["tp3"]
        except ValueError as exc:
            signal = dict(signal)
            signal["registration_error"] = str(exc)
            if not already_notified:
                self._emit(symbol, signal, when, False)
            return False
        if storage is not None and hasattr(storage, "mark_signal_opened"):
            storage.mark_signal_opened(signal_id)
        else:
            runtime.opened_signal_ids.add(signal_id)
        runtime.signal_count += 1
        runtime.persist_demo_state()
        if not already_notified:
            self._emit(symbol, signal, when, True)
        return True

    def _emit(self, symbol: str, s: dict, when: str, registered: bool):
        payload = {
            "symbol": symbol, "side": "BUY" if s["direction"] == 1 else "SELL",
            "entry": s["entry"], "stop": s["stop"], "tp1": s["tp1"],
            "tp2": s["tp2"], "tp3": s["tp3"], "source": s["source"],
            "ob_score": s.get("ob_score"), "stop_basis": s.get("stop_basis", "PINE_STRUCTURAL"),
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
        active_symbols = [p.symbol for p in runtime.account.open_positions if p.method in {METHOD, "KIMCHI"}]
        symbols = list(dict.fromkeys(manual + active_symbols))
        signals = errors = 0
        diagnostics: dict[str, int] = {
            "symbols": len(symbols), "data_empty": 0, "candles_insufficient": 0,
            "h1_insufficient": 0, "atr_ready": 0, "atr_not_ready": 0,
            "valid_h1_ob": 0, "ifvg_inversions": 0, "ifvg_quality_rejected": 0,
            "ifvg_engine_disabled": 0, "ifvg_distance_rejected": 0,
            "ifvg_rsi_rejected": 0, "ifvg_adx_rejected": 0, "ifvg_ema_rejected": 0,
            "ob_touched": 0, "ob_rejection_candidates": 0,
            "ob_filter_rejected": 0, "ob_candle_pattern_rejected": 0,
            "demo_open_attempts": 0, "demo_open_success": 0, "demo_open_rejected": 0,
        }
        for symbol in symbols:
            try:
                rows = self.market_data.fetch_ohlcv(symbol, TIMEFRAME, 600)
                ema_rows = []
                if runtime.ifvg_settings.get("use_ema", USE_EMA):
                    try:
                        ema_rows = self.market_data.fetch_ohlcv(symbol, _ccxt_timeframe(EMA_TIMEFRAME), 500)
                    except Exception:
                        log.exception("EMA timeframe data unavailable for %s (%s)", symbol, EMA_TIMEFRAME)
                now_ms = int(time.time()*1000)
                candles = []
                for row in rows:
                    if len(row) < 6:
                        continue
                    ts = int(row[0])
                    if ts + TF_MS > now_ms:
                        continue
                    o, h, low, close, volume = map(float, row[1:6])
                    if (not all(math.isfinite(x) for x in (o,h,low,close,volume))
                            or min(o,h,low,close) <= 0 or volume < 0):
                        continue
                    candles.append(Candle(ts,o,h,low,close,volume))
                candles = sorted({x.timestamp:x for x in candles}.values(), key=lambda x:x.timestamp)
                if not candles:
                    diagnostics["data_empty"] += 1
                    continue
                if len(candles) < 50:
                    diagnostics["candles_insufficient"] += 1

                # Rebuild from confirmed history so FVG age and H1 structure survive restarts.
                state = SymbolState()
                atrs = _atr(candles, ATR_LENGTH)
                rsi_values = _rsi([x.close for x in candles], RSI_LENGTH)
                _, _, adx_values = _dmi(candles, ADX_LENGTH)
                h1 = _confirmed_h1(candles)
                if len(h1) < 20:
                    diagnostics["h1_insufficient"] += 1
                h1_atrs = _atr(h1, 14)
                h1_state_after_close: list[OBState] = []
                ob_builder = OBState()
                for hidx in range(len(h1)):
                    _update_ob(ob_builder, h1, h1_atrs, hidx)
                    h1_state_after_close.append(OBState(**vars(ob_builder)))
                h1_by_open = {bar.timestamp//H1_MS: i for i, bar in enumerate(h1)}

                for idx, candle in enumerate(candles):
                    hour_of_previous_close = candle.timestamp//H1_MS - 1
                    hidx = h1_by_open.get(hour_of_previous_close)
                    confirmed_ob = h1_state_after_close[hidx] if hidx is not None else OBState()
                    state.bars = candles[:idx+1]
                    state.ob = confirmed_ob
                    allow_signal = (
                        idx == len(candles)-1 and symbol in manual
                        and runtime.account.get_open_position(symbol, METHOD) is None
                    )
                    ema_value = float("nan")
                    if runtime.ifvg_settings.get("use_ema", USE_EMA) and idx == len(candles)-1 and ema_rows:
                        try:
                            ema_value = _ema_filter_value(ema_rows, candle.timestamp, EMA_TIMEFRAME, EMA_LENGTH)
                        except (TypeError, ValueError, IndexError):
                            log.exception("EMA calculation failed for %s", symbol)
                    self._active_symbol = symbol
                    signal = self._signal_on_bar(
                        state, idx, confirmed_ob, allow_signal, atrs, rsi_values, adx_values,
                        ema_value=ema_value,
                        diagnostics=diagnostics if idx == len(candles)-1 else None,
                    )
                    when = datetime.fromtimestamp(
                        (candle.timestamp+TF_MS)/1000, timezone.utc).isoformat()
                    for active_method in (METHOD, "KIMCHI"):
                        if runtime.account.get_open_position(symbol, active_method) is not None:
                            self._manage(symbol, candle, when, active_method)
                    if idx == len(candles)-1 and signal is not None and allow_signal:
                        diagnostics["demo_open_attempts"] += 1
                        if self._open(symbol, signal, when):
                            signals += 1
                            diagnostics["demo_open_success"] += 1
                        else:
                            diagnostics["demo_open_rejected"] += 1
            except Exception:
                errors += 1
                log.exception("IFVG + H1 Order Block scan failed for %s", symbol)

        runtime.selected_symbols = manual
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        summary = {"symbols": len(symbols), "signals": signals, "errors": errors}
        log.info("IFVG diagnostic 15m: %s", diagnostics)
        return summary

    def run_forever(self, interval_seconds: int=60):
        while True:
            started=time.monotonic()
            summary=self.scan_once()
            log.info("Botkeep 15m IFVG + Valid H1 OB scan completed: %s",summary)
            time.sleep(max(1,interval_seconds-(time.monotonic()-started)))
