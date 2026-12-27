"""Confirmed H1 order-block selection for Botkeep IFVG Sniper."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.strategy_pine_v6 import Candle


@dataclass(frozen=True)
class H1OrderBlock:
    direction: int
    top: float
    bottom: float
    origin_time: int
    score: float
    age: int


def _atr_at(bars: list[Candle], end: int, length: int = 14) -> float | None:
    if end + 1 < length:
        return None
    trs = []
    for i in range(end - length + 1, end + 1):
        prev = bars[i - 1].close if i else bars[i].close
        trs.append(max(bars[i].high - bars[i].low,
                       abs(bars[i].high - prev), abs(bars[i].low - prev)))
    return sum(trs) / len(trs)


def detect_h1_order_blocks(
    bars: Iterable[Candle],
    *,
    pivot_length: int = 3,
    search_bars: int = 10,
    max_age: int = 100,
    min_score: float = 60.0,
    min_displacement_atr: float = 0.8,
    require_fvg: bool = True,
    require_sweep: bool = False,
    sweep_lookback: int = 10,
) -> tuple[H1OrderBlock | None, H1OrderBlock | None]:
    """Return the newest active bull/bear H1 OB after BOS, displacement and FVG validation."""
    candles = list(bars)
    if len(candles) < max(40, pivot_length * 2 + 5):
        return None, None

    swing_high = swing_low = None
    bull = bear = None
    for i, candle in enumerate(candles):
        pivot_idx = i - pivot_length
        if pivot_idx >= pivot_length and i >= pivot_idx + pivot_length:
            window = candles[pivot_idx - pivot_length:pivot_idx + pivot_length + 1]
            pivot = candles[pivot_idx]
            if pivot.high == max(x.high for x in window):
                swing_high = pivot.high
            if pivot.low == min(x.low for x in window):
                swing_low = pivot.low

        # Invalidate an active zone only after a confirmed H1 close through its far edge.
        if bull and candle.close < bull.bottom:
            bull = None
        if bear and candle.close > bear.top:
            bear = None
        if bull and i - next((n for n, x in enumerate(candles) if x.timestamp == bull.origin_time), i) > max_age:
            bull = None
        if bear and i - next((n for n, x in enumerate(candles) if x.timestamp == bear.origin_time), i) > max_age:
            bear = None

        if i < 2:
            continue
        prev_close = candles[i - 1].close
        bull_break = swing_high is not None and prev_close <= swing_high < candle.close
        bear_break = swing_low is not None and prev_close >= swing_low > candle.close
        if not (bull_break or bear_break):
            continue

        direction = 1 if bull_break else -1
        broken_level = swing_high if direction == 1 else swing_low
        if direction == 1:
            swing_high = None
        else:
            swing_low = None

        best = None
        for j in range(i - 1, max(-1, i - search_bars - 1), -1):
            source = candles[j]
            if (direction == 1 and source.close >= source.open) or (direction == -1 and source.close <= source.open):
                continue
            atr_j = _atr_at(candles, j)
            if atr_j is None or atr_j <= 0:
                continue
            candle_range = max(source.high - source.low, 1e-12)
            body_ratio = abs(source.close - source.open) / candle_range
            zone_atr = candle_range / atr_j
            recency = 1.0 - (i - j - 1) / max(search_bars, 1)
            body_score = min(body_ratio / 0.60, 1.0)
            zone_score = 1.0 - min(zone_atr / 2.0, 1.0)
            vol_window = candles[max(0, j - 19):j + 1]
            avg_volume = sum(x.volume for x in vol_window) / len(vol_window) if vol_window else 0.0
            volume_ratio = source.volume / avg_volume if avg_volume > 0 else 1.0
            volume_score = min(volume_ratio / 2.0, 1.0)
            break_strength = max(
                ((candle.close - broken_level) if direction == 1 else (broken_level - candle.close)) / max(_atr_at(candles, i) or 1e-12, 1e-12),
                0.0,
            )
            break_score = min(break_strength / 1.5, 1.0)
            prior = candles[j + 1:min(len(candles), j + sweep_lookback + 1)]
            if direction == 1:
                swept = bool(prior) and source.low < min(x.low for x in prior)
            else:
                swept = bool(prior) and source.high > max(x.high for x in prior)
            sweep_score = 1.0 if swept else 0.0
            if require_sweep and not swept:
                continue
            score = (20 * body_score + 20 * zone_score + 15 * max(0.0, recency)
                     + 15 * volume_score + 15 * break_score + 15 * sweep_score)
            if best is None or score > best[0]:
                best = (score, j)
        if best is None or best[0] < min_score:
            continue

        # Confirmation must occur within two H1 bars after the BOS.
        strong_seen = False
        gap_seen = not require_fvg
        for k in range(i + 1, min(i + 3, len(candles))):
            bar = candles[k]
            atr_k = _atr_at(candles, k)
            if atr_k is None:
                continue
            displacement = (bar.close - bar.open) if direction == 1 else (bar.open - bar.close)
            strong_seen = strong_seen or displacement >= atr_k * min_displacement_atr
            if require_fvg and k >= 2:
                gap_seen = gap_seen or (
                    (bar.low > candles[k - 2].high) if direction == 1
                    else (bar.high < candles[k - 2].low)
                )
        confirmed = strong_seen and gap_seen
        if not confirmed:
            continue

        source = candles[best[1]]
        zone = H1OrderBlock(
            direction=direction,
            top=source.open if direction == 1 else source.high,
            bottom=source.low if direction == 1 else source.open,
            origin_time=source.timestamp,
            score=best[0],
            age=len(candles) - 1 - best[1],
        )
        if direction == 1:
            bull = zone
        else:
            bear = zone

    if bull and (bull.age > max_age or candles[-1].close < bull.bottom):
        bull = None
    if bear and (bear.age > max_age or candles[-1].close > bear.top):
        bear = None
    return bull, bear


def zone_distance_atr(zone: H1OrderBlock, price: float, atr: float) -> float:
    if zone.bottom <= price <= zone.top:
        return 0.0
    return min(abs(price - zone.top), abs(price - zone.bottom)) / max(atr, 1e-12)


def ob_retest_signal(
    zone: H1OrderBlock | None,
    previous: Candle | None,
    current: Candle,
    *,
    wick_ratio: float = 2.0,
) -> bool:
    if zone is None or previous is None:
        return False
    body = max(abs(current.close - current.open), 1e-12)
    upper = current.high - max(current.open, current.close)
    lower = min(current.open, current.close) - current.low
    bullish_engulf = current.close > current.open and previous.close < previous.open and current.close >= previous.open and current.open <= previous.close
    bearish_engulf = current.close < current.open and previous.close > previous.open and current.close <= previous.open and current.open >= previous.close
    bullish_pin = lower >= body * wick_ratio and upper <= (current.high - current.low) * 0.25
    bearish_pin = upper >= body * wick_ratio and lower <= (current.high - current.low) * 0.25
    if zone.direction == 1:
        touched = current.low <= zone.top and current.close >= zone.bottom
        return touched and current.close > zone.top and current.close > current.open and (bullish_engulf or bullish_pin)
    touched = current.high >= zone.bottom and current.close <= zone.top
    return touched and current.close < zone.bottom and current.close < current.open and (bearish_engulf or bearish_pin)
