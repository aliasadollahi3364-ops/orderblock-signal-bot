"""SP2L HTF Spike -> 15m confirmation strategy port for Botkeep.

Only completed HTF and 15m candles are evaluated. This module is intentionally
independent of the HOKAS Order Block/trendline engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.strategy_pine_v6 import Candle

HTF_PRIORITY = (("4h", 4), ("3h", 3), ("2h", 2), ("1h", 1))
HTF_MS = {"1h": 3_600_000, "2h": 7_200_000, "3h": 10_800_000, "4h": 14_400_000}
ENTRY_MS = 900_000


@dataclass(frozen=True)
class SP2LSetup:
    timeframe: str
    priority: int
    direction: int
    zone_top: float
    zone_bottom: float
    stop_anchor: float
    origin_timestamp: int
    origin_index: int


@dataclass(frozen=True)
class SP2LSignal:
    symbol: str
    side: str
    timestamp: int
    entry: float
    stop: float
    target: float
    timeframe: str
    zone_top: float
    zone_bottom: float
    risk_percent: float = 1.0
    risk_reward: float = 1.0


def _true_ranges(bars: list[Candle]) -> list[float]:
    out: list[float] = []
    for i, bar in enumerate(bars):
        previous = bars[i - 1].close if i else bar.close
        out.append(max(bar.high - bar.low, abs(bar.high - previous), abs(bar.low - previous)))
    return out


def _atr_rma(bars: list[Candle], length: int = 14) -> list[float | None]:
    tr = _true_ranges(bars)
    result: list[float | None] = [None] * len(bars)
    if len(tr) < length:
        return result
    value = sum(tr[:length]) / length
    result[length - 1] = value
    for i in range(length, len(tr)):
        value = (value * (length - 1) + tr[i]) / length
        result[i] = value
    return result


def _strong_flags(bars: list[Candle]) -> list[bool]:
    atr = _atr_rma(bars, 14)
    flags = []
    for i, bar in enumerate(bars):
        body = abs(bar.close - bar.open)
        candle_range = max(bar.high - bar.low, 1e-12)
        prior_atr = atr[i - 1] if i > 0 else None
        flags.append(
            prior_atr is not None and prior_atr > 0
            and body >= 0.60 * candle_range
            and body >= 0.80 * prior_atr
        )
    return flags


def detect_setup(bars: list[Candle], timeframe: str, minimum_consecutive: int = 3,
                 max_age: int = 200) -> SP2LSetup | None:
    """Return the newest valid completed-HTF spike/FVG setup for one timeframe."""
    if timeframe not in HTF_MS:
        raise ValueError(f"Unsupported SP2L HTF: {timeframe}")
    if len(bars) < 18:
        return None
    flags = _strong_flags(bars)
    for i in range(len(bars) - 1, 1, -1):
        if len(bars) - 1 - i > max_age:
            break
        current = bars[i]
        bullish_fvg = current.low > bars[i - 2].high
        bearish_fvg = current.high < bars[i - 2].low
        if not (bullish_fvg or bearish_fvg):
            continue
        direction = 1 if bullish_fvg else -1
        if (direction == 1 and current.close <= current.open) or (direction == -1 and current.close >= current.open):
            continue
        count = 0
        j = i
        while j >= 0 and flags[j] and ((bars[j].close > bars[j].open) if direction == 1 else (bars[j].close < bars[j].open)):
            count += 1
            j -= 1
        if count < minimum_consecutive:
            continue
        return SP2LSetup(
            timeframe=timeframe,
            priority=dict(HTF_PRIORITY)[timeframe],
            direction=direction,
            zone_top=current.low if direction == 1 else bars[i - 2].low,
            zone_bottom=bars[i - 2].high if direction == 1 else current.high,
            stop_anchor=bars[j + 1].open,
            origin_timestamp=current.timestamp,
            origin_index=i,
        )
    return None


def _patterns(bars: list[Candle], i: int, direction: int) -> bool:
    if i < 2:
        return False
    c, p, pp = bars[i], bars[i - 1], bars[i - 2]
    body = abs(c.close - c.open)
    rng = max(c.high - c.low, 1e-12)
    upper = c.high - max(c.open, c.close)
    lower = min(c.open, c.close) - c.low
    bullish_engulf = c.close > c.open and p.close < p.open and c.close >= p.open and c.open <= p.close
    bearish_engulf = c.close < c.open and p.close > p.open and c.close <= p.open and c.open >= p.close
    bullish_pin = lower >= max(body, 1e-12) * 2 and upper <= rng * 0.25
    bearish_pin = upper >= max(body, 1e-12) * 2 and lower <= rng * 0.25
    midpoint = (pp.open + pp.close) / 2
    morning_star = (
        pp.close < pp.open and abs(p.close - p.open) <= max(pp.close - pp.open, 1e-12) * 0.5
        and c.close > c.open and c.close > midpoint
    )
    evening_star = (
        pp.close > pp.open and abs(p.close - p.open) <= max(pp.close - pp.open, 1e-12) * 0.5
        and c.close < c.open and c.close < midpoint
    )
    return (bullish_engulf or bullish_pin or morning_star) if direction == 1 else (
        bearish_engulf or bearish_pin or evening_star
    )


def evaluate_setup(symbol: str, bars15: list[Candle], setup: SP2LSetup,
                   tick_size: float = 1e-8) -> SP2LSignal | None:
    """Track zone touch/invalidation and emit only on a confirmed 15m pattern."""
    if len(bars15) < 3 or tick_size <= 0:
        return None
    htf_ms = HTF_MS[setup.timeframe]
    expiry_ms = setup.origin_timestamp + 200 * htf_ms
    touched = False
    latest: SP2LSignal | None = None
    for i, candle in enumerate(bars15):
        if candle.timestamp < setup.origin_timestamp + htf_ms:
            continue
        if candle.timestamp > expiry_ms:
            break
        if setup.direction == 1:
            if candle.close < setup.zone_bottom:
                touched = False
                continue
            if candle.low <= setup.zone_top and candle.high >= setup.zone_bottom:
                touched = True
            if touched and _patterns(bars15, i, 1):
                entry = candle.close
                stop = setup.stop_anchor - 5 * tick_size
                if stop < entry:
                    latest = SP2LSignal(symbol, "BUY", candle.timestamp, entry, stop,
                                        entry + (entry - stop), setup.timeframe,
                                        setup.zone_top, setup.zone_bottom)
                    break
        else:
            if candle.close > setup.zone_top:
                touched = False
                continue
            if candle.high >= setup.zone_bottom and candle.low <= setup.zone_top:
                touched = True
            if touched and _patterns(bars15, i, -1):
                entry = candle.close
                stop = setup.stop_anchor + 5 * tick_size
                if stop > entry:
                    latest = SP2LSignal(symbol, "SELL", candle.timestamp, entry, stop,
                                        entry - (stop - entry), setup.timeframe,
                                        setup.zone_top, setup.zone_bottom)
                    break
    return latest


def select_signal(symbol: str, bars15: list[Candle],
                  htf_bars: dict[str, list[Candle]], tick_size: float = 1e-8) -> SP2LSignal | None:
    """Choose the highest-priority HTF setup (4H > 3H > 2H > 1H)."""
    setups = []
    for timeframe, priority in HTF_PRIORITY:
        setup = detect_setup(htf_bars.get(timeframe, []), timeframe)
        if setup is not None:
            setups.append((priority, setup))
    for _, setup in sorted(setups, key=lambda item: item[0], reverse=True):
        signal = evaluate_setup(symbol, bars15, setup, tick_size)
        if signal is not None:
            return signal
    return None


def aggregate_hourly(rows: list[list[float]], hours: int) -> list[Candle]:
    """Aggregate aligned, fully populated 1h candles into 2h/3h/4h candles."""
    if hours not in (2, 3, 4):
        raise ValueError("Only 2h, 3h and 4h aggregation is supported.")
    groups: dict[int, list[Candle]] = {}
    span = hours * HTF_MS["1h"]
    for row in rows:
        if len(row) < 6:
            continue
        ts = int(row[0])
        bar = Candle(ts, *map(float, row[1:6]))
        groups.setdefault(ts // span, []).append(bar)
    result = []
    for bucket, group in sorted(groups.items()):
        group.sort(key=lambda x: x.timestamp)
        start = bucket * span
        if len(group) != hours or group[0].timestamp != start:
            continue
        if any(group[i].timestamp - group[i - 1].timestamp != HTF_MS["1h"] for i in range(1, hours)):
            continue
        result.append(Candle(start, group[0].open, max(x.high for x in group),
                             min(x.low for x in group), group[-1].close,
                             sum(x.volume for x in group)))
    return result


def closed_rows(rows: list[list[float]], interval_ms: int, now_ms: int) -> list[list[float]]:
    return [row for row in rows if len(row) >= 6 and int(row[0]) + interval_ms <= now_ms]
