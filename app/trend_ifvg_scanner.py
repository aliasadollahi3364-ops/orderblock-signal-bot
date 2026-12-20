"""Botkeep unified Trend Targets + IFVG scanner; Pine v6 settings ported to Python.
Runs only on confirmed 15m candles. Uses the shared demo ledger, never live orders.
"""
from __future__ import annotations
import logging, math, time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from app.demo import Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle

log = logging.getLogger(__name__)
TIMEFRAME = "15m"
TF_MS = 900_000

# Values mirror the uploaded TT PRO + IFVG Sniper Pine source.
ST_FACTOR, ST_ATR = 4.0, 7
WMA_LEN, EMA_LEN = 25, 18
ADX_LEN, ADX_MIN = 14, 27.0
EMA_CONFIRM, VOL_LEN, VOL_MULT = 50, 20, 1.4
BREAKOUT_LEN, BODY_MIN, CLOSE_POS_MIN, COOLDOWN = 8, .55, .70, 10
PULLBACK_ON, PULLBACK_ATR, MAX_ENTRY_ATR, PULLBACK_WAIT = True, .25, .50, 12
RANGE_LEN, RANGE_ATR_LEN, RANGE_MAX_ATR = 8, 14, 3.0
ATR_LEN, TREND_SL_ATR, IFVG_SL_ATR = 14, 3.5, 2.0
TP_R = (1.0, 2.0, 3.0)
FVG_MEMORY, FVG_AGE = 120, 60
FVG_GAP_ATR, FVG_BODY, FVG_RANGE_ATR, FVG_BREAK_ATR = .25, .50, .60, .05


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
    trend: int = 0
    pending_pullback: int = 0
    pending_pullback_bar: int = -1
    last_trend_signal_bar: int = -10_000
    range_active: bool = False
    range_top: float = 0.0
    range_bottom: float = 0.0
    last_range_break_bar: int = -10_000
    breakout_pending_dir: int = 0
    breakout_bar: int = -1
    breakout_high: float = 0.0
    breakout_low: float = 0.0
    trade: TradeState | None = None
    wins: int = 0
    losses: int = 0
    blocked: int = 0
    filtered_ifvg: int = 0


def _tr(bars: list[Candle], i: int) -> float:
    c = bars[i]
    if i == 0:
        return c.high - c.low
    p = bars[i - 1].close
    return max(c.high - c.low, abs(c.high - p), abs(c.low - p))


def _rma(vals: list[float], n: int) -> list[float]:
    out = [float("nan")] * len(vals)
    if len(vals) < n:
        return out
    cur = sum(vals[:n]) / n
    out[n - 1] = cur
    for i in range(n, len(vals)):
        cur = (cur * (n - 1) + vals[i]) / n
        out[i] = cur
    return out


def _ema(vals: list[float], n: int) -> list[float]:
    out = [float("nan")] * len(vals)
    alpha = 2 / (n + 1)
    cur = None
    for i, v in enumerate(vals):
        if not math.isfinite(v):
            continue
        cur = v if cur is None else alpha * v + (1 - alpha) * cur
        out[i] = cur
    return out


def _sma(vals: list[float], n: int) -> list[float]:
    out = [float("nan")] * len(vals)
    for i in range(n - 1, len(vals)):
        out[i] = sum(vals[i - n + 1:i + 1]) / n
    return out


def _wma(vals: list[float], n: int) -> list[float]:
    out = [float("nan")] * len(vals)
    den = n * (n + 1) / 2
    for i in range(n - 1, len(vals)):
        out[i] = sum(vals[i - n + 1 + j] * (j + 1) for j in range(n)) / den
    return out


def _indicators(bars: list[Candle]) -> dict[str, list[float]]:
    trs = [_tr(bars, i) for i in range(len(bars))]
    atr7 = _rma(trs, ST_ATR)
    atr14 = _rma(trs, ATR_LEN)
    rangeatr = _rma(trs, RANGE_ATR_LEN)

    # Pine's custom two-band baseline and EMA(WMA(avg(bands),25),18).
    lower = [float("nan")] * len(bars)
    upper = [float("nan")] * len(bars)
    for i, c in enumerate(bars):
        if not math.isfinite(atr7[i]):
            continue
        mid = (c.high + c.low) / 2
        lo = mid - ST_FACTOR * atr7[i]
        up = mid + ST_FACTOR * atr7[i]
        if i:
            plo = lower[i - 1] if math.isfinite(lower[i - 1]) else 0.0
            pup = upper[i - 1] if math.isfinite(upper[i - 1]) else 0.0
            prevclose = bars[i - 1].close
            lo = lo if (lo > plo or prevclose < plo) else plo
            up = up if (up < pup or prevclose > pup) else pup
        lower[i] = lo
        upper[i] = up
    midbands = [
        (a + b) / 2 if math.isfinite(a) and math.isfinite(b) else float("nan")
        for a, b in zip(lower, upper)
    ]
    tl = _ema(_wma(midbands, WMA_LEN), EMA_LEN)
    ema50 = _ema([b.close for b in bars], EMA_CONFIRM)
    volavg = _sma([b.volume for b in bars], VOL_LEN)

    # Wilder directional movement / ADX.
    plus, minus = [], []
    for i, c in enumerate(bars):
        if i == 0:
            plus.append(0.0)
            minus.append(0.0)
            continue
        upmove = c.high - bars[i - 1].high
        downmove = bars[i - 1].low - c.low
        plus.append(upmove if upmove > downmove and upmove > 0 else 0.0)
        minus.append(downmove if downmove > upmove and downmove > 0 else 0.0)
    smtr = _rma(trs, ADX_LEN)
    smp = _rma(plus, ADX_LEN)
    smm = _rma(minus, ADX_LEN)
    dip = [
        100 * p / t if math.isfinite(p) and math.isfinite(t) and t > 0 else float("nan")
        for p, t in zip(smp, smtr)
    ]
    dim = [
        100 * m / t if math.isfinite(m) and math.isfinite(t) and t > 0 else float("nan")
        for m, t in zip(smm, smtr)
    ]
    dx = [
        100 * abs(p - m) / (p + m)
        if math.isfinite(p) and math.isfinite(m) and p + m > 0 else float("nan")
        for p, m in zip(dip, dim)
    ]
    adx = [float("nan")] * len(bars)
    valid = [(i, x) for i, x in enumerate(dx) if math.isfinite(x)]
    if len(valid) >= ADX_LEN:
        start = valid[ADX_LEN - 1][0]
        cur = sum(x for _, x in valid[:ADX_LEN]) / ADX_LEN
        adx[start] = cur
        for i in range(start + 1, len(bars)):
            if math.isfinite(dx[i]):
                cur = (cur * (ADX_LEN - 1) + dx[i]) / ADX_LEN
                adx[i] = cur
    return {
        "atr": atr14, "range_atr": rangeatr, "tl": tl, "ema": ema50,
        "volavg": volavg, "di_plus": dip, "di_minus": dim, "adx": adx,
    }


class TrendIFVGUnifiedScanner:
    """Confirmed-candle unified Trend Targets + IFVG scanner for Botkeep."""

    def __init__(
        self,
        market_data: Any,
        timeframe: str = TIMEFRAME,
        notify: Callable[[str], None] | None = None,
        notify_signal: Callable[[dict], None] | None = None,
    ):
        if timeframe != TIMEFRAME:
            raise ValueError("Botkeep unified engine is fixed to confirmed 15m candles.")
        self.market_data = market_data
        self.timeframe = timeframe
        self.notify = notify or (lambda _: None)
        self.notify_signal = notify_signal
        self.states: dict[str, SymbolState] = {}

    def _emit_signal(self, symbol: str, signal: dict, when: str, registered: bool) -> None:
        direction = int(signal["direction"])
        entry, stop = float(signal["entry"]), float(signal["stop"])
        risk = abs(entry - stop)
        if self.notify_signal:
            self.notify_signal({
                "symbol": symbol, "side": "BUY" if direction == 1 else "SELL",
                "entry": entry, "stop": stop,
                "tp1": entry + direction * risk,
                "tp2": entry + direction * risk * 2,
                "tp3": entry + direction * risk * 3,
                "source": str(signal.get("source", "TT_IFVG")),
                "timeframe": self.timeframe, "time": when,
                "demo_registered": registered,
            })
        else:
            self.notify(
                f"🚨 سیگنال {signal.get('source', 'TT_IFVG')} "
                f"{'BUY' if direction == 1 else 'SELL'} | {symbol} | ۱۵ دقیقه\n"
                f"ورود: {entry:g}\nحد ضرر: {stop:g}\n"
                f"TP1: {entry + direction * risk:g}\n"
                f"TP2: {entry + direction * risk * 2:g}\n"
                f"TP3: {entry + direction * risk * 3:g}\n"
                + ("معامله دمو ثبت شد؛ معاملات واقعی خاموش" if registered
                   else "معامله دمو ثبت نشد؛ معاملات واقعی خاموش")
            )

    def _close_demo(self, symbol: str, tr: TradeState, price: float, when: str, kind: str):
        pos = runtime.account.get_open_position(symbol, "TT_IFVG_UNIFIED")
        if pos:
            runtime.account._close_fraction(pos, 1.0, price)
            if kind == "TP3":
                pos.tp3_done = True
            pos.closed = True
        runtime.closed_trade_events.append({
            "symbol": symbol, "side": "BUY" if tr.direction == 1 else "SELL",
            "method": "TT_IFVG_UNIFIED", "type": "POSITION_CLOSED",
            "exit_type": kind, "entry": tr.entry, "price": price,
            "opened_at": tr.opened_at, "time": when,
            "realized_pnl": pos.realized_pnl if pos else 0.0,
            "outcome": "WIN" if (pos.realized_pnl > 0 if pos else kind == "TP3") else "LOSS" if (pos.realized_pnl < 0 if pos else kind != "TP3") else "BREAKEVEN",
        })
        runtime.persist_demo_state()

    def _manage_trade(self, symbol: str, state: SymbolState, c: Candle, when: str):
        tr = state.trade
        if tr is None:
            return
        if tr.opened_at and when <= tr.opened_at:
            return
        pos = runtime.account.get_open_position(symbol, "TT_IFVG_UNIFIED")
        if pos is None or pos.closed:
            state.trade = None
            return

        long_side = tr.direction == 1
        stop_hit = c.low <= tr.stop if long_side else c.high >= tr.stop
        hit1 = c.high >= tr.tp1 if long_side else c.low <= tr.tp1
        hit2 = c.high >= tr.tp2 if long_side else c.low <= tr.tp2
        hit3 = c.high >= tr.tp3 if long_side else c.low <= tr.tp3

        # Protective stop always wins if it and a target are touched in one candle.
        if stop_hit:
            exit_price = tr.stop
            stop_kind = (
                "TP1_TRAILING_STOP" if tr.tp2_hit
                else "BREAK_EVEN_STOP" if tr.tp1_hit
                else "SL"
            )
            self._close_demo(symbol, tr, exit_price, when, stop_kind)
            if stop_kind == "SL":
                state.losses += 1
            else:
                state.wins += 1
            state.trade = None
            stop_label = "حد ضرر اولیه" if stop_kind == "SL" else "حد ضرر متحرک"
            self.notify(
                f"🛑 {stop_label} فعال شد | {symbol}\nمنبع: {tr.source}\n"
                f"ورود: {tr.entry:g}\nخروج: {exit_price:g}\n"
                f"حجم بسته‌شده: تمام حجم باقی‌مانده\n"
                "حساب دمو؛ معاملات واقعی خاموش"
            )
            return

        # One profit stage per confirmed candle. _close_fraction uses a fraction
        # of original quantity, so 1/3 + 1/3 leaves exactly 1/3 for TP3.
        if not tr.tp1_hit and hit1:
            closed_qty = runtime.account._close_fraction(pos, 1.0 / 3.0, tr.tp1)
            tr.tp1_hit = True
            pos.tp1_done = True
            pos.stop = pos.entry
            tr.stop = pos.entry
            runtime.closed_trade_events.append({
                "symbol": symbol, "side": "BUY" if long_side else "SELL",
                "method": "TT_IFVG_UNIFIED", "type": "TP1_PARTIAL",
                "price": tr.tp1, "entry": tr.entry, "time": when,
                "quantity_closed": closed_qty, "quantity_remaining": pos.quantity_remaining,
                "stop_after": tr.stop, "realized_pnl": pos.realized_pnl,
            })
            runtime.persist_demo_state()
            self.notify(
                f"🎯 TP1 | {symbol} | قیمت: {tr.tp1:g}\n"
                f"بسته‌شده: {closed_qty:.8g} (۳۳٪ حجم اولیه)\n"
                f"باقی‌مانده: {pos.quantity_remaining:.8g}\n"
                f"حد ضرر جدید: سر‌به‌سر {tr.stop:g}\nحساب دمو"
            )
            # If the same candle also crossed the newly raised stop, protect
            # the remainder conservatively rather than assuming an intrabar path.
            moved_stop_hit = c.low <= tr.stop if long_side else c.high >= tr.stop
            if moved_stop_hit:
                self._close_demo(symbol, tr, tr.stop, when, "BREAK_EVEN_STOP")
                state.trade = None
                self.notify(
                    f"🛡 حد ضرر سر‌به‌سر فعال شد | {symbol}\n"
                    f"خروج باقی‌مانده: {tr.stop:g}\nحساب دمو"
                )
            return

        if tr.tp1_hit and not tr.tp2_hit and hit2:
            closed_qty = runtime.account._close_fraction(pos, 1.0 / 3.0, tr.tp2)
            tr.tp2_hit = True
            pos.tp2_done = True
            pos.stop = tr.tp1
            tr.stop = tr.tp1
            runtime.closed_trade_events.append({
                "symbol": symbol, "side": "BUY" if long_side else "SELL",
                "method": "TT_IFVG_UNIFIED", "type": "TP2_PARTIAL",
                "price": tr.tp2, "entry": tr.entry, "time": when,
                "quantity_closed": closed_qty, "quantity_remaining": pos.quantity_remaining,
                "stop_after": tr.stop, "realized_pnl": pos.realized_pnl,
            })
            runtime.persist_demo_state()
            self.notify(
                f"🎯 TP2 | {symbol} | قیمت: {tr.tp2:g}\n"
                f"بسته‌شده: {closed_qty:.8g} (۳۳٪ حجم اولیه)\n"
                f"باقی‌مانده: {pos.quantity_remaining:.8g}\n"
                f"حد ضرر جدید: TP1 = {tr.stop:g}\nحساب دمو"
            )
            moved_stop_hit = c.low <= tr.stop if long_side else c.high >= tr.stop
            if moved_stop_hit:
                self._close_demo(symbol, tr, tr.stop, when, "TP1_TRAILING_STOP")
                state.trade = None
                self.notify(
                    f"🔒 حد ضرر متحرک فعال شد | {symbol}\n"
                    f"خروج باقی‌مانده: {tr.stop:g}\nحساب دمو"
                )
            return

        if tr.tp2_hit and hit3:
            self._close_demo(symbol, tr, tr.tp3, when, "TP3")
            state.wins += 1
            state.trade = None
            self.notify(
                f"🏆 TP3 تکمیل شد | {symbol}\nمنبع: {tr.source}\n"
                f"ورود: {tr.entry:g}\nخروج: {tr.tp3:g}\n"
                "تمام حجم باقی‌مانده بسته شد؛ حساب دمو"
            )

    def _manage_legacy(self, symbol: str, c: Candle, when: str):
        # Keep pre-existing Botkeep positions on their original ledger exit rules.
        for pos in list(runtime.account.positions_for_symbol(symbol, open_only=True)):
            if pos.method == "TT_IFVG_UNIFIED":
                continue
            if pos.opened_at and when <= pos.opened_at:
                continue
            events = runtime.account.process_candle(
                high=c.high, low=c.low, symbol=symbol, trade_id=pos.trade_id
            )
            for event in events:
                runtime.closed_trade_events.append({
                    "symbol": symbol, "side": pos.side.value, "trade_id": pos.trade_id,
                    "method": pos.method, "time": when, "entry": pos.entry,
                    **event, "realized_pnl": pos.realized_pnl,
                })
                self.notify(
                    f"📊 مدیریت معامله قدیمی دمو | {symbol}\n"
                    f"رویداد: {event.get('type')} | قیمت: {event.get('price', 0):g}\n"
                    "معاملات واقعی خاموش"
                )
                if pos.closed:
                    runtime.closed_trade_events.append({
                        "symbol": symbol, "side": pos.side.value, "trade_id": pos.trade_id,
                        "method": pos.method, "type": "POSITION_CLOSED",
                        "exit_type": event.get("type"), "entry": pos.entry,
                        "price": event.get("price", pos.stop), "opened_at": pos.opened_at,
                        "time": when, "realized_pnl": pos.realized_pnl,
                        "outcome": "WIN" if pos.realized_pnl > 0 else "LOSS" if pos.realized_pnl < 0 else "BREAKEVEN",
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
            # Keep Pine's 1% risk as a ceiling, but scale the demo quantity
            # down when free margin cannot support the full risk-sized position.
            # Include the entry fee in the available-margin budget so the
            # balance does not become negative immediately after booking.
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
                risk_percent=effective_risk_percent, risk_reward=3.0, method="TT_IFVG_UNIFIED",
                signal_sources=("TT_IFVG_UNIFIED",), tp1_fraction=1.0 / 3.0,
                tp2_fraction=1.0 / 3.0,
            )
        except ValueError as exc:
            failed_signal = dict(signal)
            failed_signal["source"] = f"{signal.get('source', 'TT_IFVG')} | معامله دمو ثبت نشد: {exc}"
            self._emit_signal(symbol, failed_signal, when, False)
            return False
        state = self.states[symbol]
        state.trade = TradeState(
            direction, entry, stop, entry + direction * risk,
            entry + direction * risk * 2, entry + direction * risk * 3,
            str(signal["source"]), when,
        )
        runtime.signal_count += 1
        runtime.persist_demo_state()
        self._emit_signal(symbol, signal, when, True)
        return True

    def _ifvg_step(
        self, state: SymbolState, c: Candle, idx: int, atr: float, tl: float,
        range_long: bool, range_short: bool,
    ):
        for item in state.hidden:
            item.age += 1
        state.hidden = [x for x in state.hidden if x.age <= FVG_AGE]
        history = state.bars
        candle_range = max(c.high - c.low, 1e-12)
        body_ratio = abs(c.close - c.open) / candle_range
        range_ratio = candle_range / atr
        if idx >= 2:
            old = history[idx - 2]
            if c.low > old.high:
                state.hidden.append(FVG(
                    c.low, old.high, 1, 0, (c.low - old.high) / atr,
                    body_ratio, range_ratio,
                ))
            if c.high < old.low:
                state.hidden.append(FVG(
                    old.low, c.high, -1, 0, (old.low - c.high) / atr,
                    body_ratio, range_ratio,
                ))
        state.hidden = state.hidden[-FVG_MEMORY:]
        detected = None
        # Pine checks the newest inversion first and consumes only that candidate.
        for j in range(len(state.hidden) - 1, -1, -1):
            fvg = state.hidden[j]
            buffer = atr * FVG_BREAK_ATR
            bullish = fvg.direction == -1 and c.close > fvg.top + buffer
            bearish = fvg.direction == 1 and c.close < fvg.bottom - buffer
            if not (bullish or bearish):
                continue
            if (
                fvg.gap_atr >= FVG_GAP_ATR
                and fvg.body_ratio >= FVG_BODY
                and fvg.range_atr >= FVG_RANGE_ATR
            ):
                direction = 1 if bullish else -1
                line_price = fvg.top if direction == 1 else fvg.bottom
                detected = {"line": line_price, "confirm_close": c.close}
            else:
                state.filtered_ifvg += 1
            state.hidden.pop(j)
            break
        # The Pine source classifies IFVG BUY/SELL by line position vs. tL,
        # independently from the bullish/bearish inversion's visual direction.
        if detected and math.isfinite(tl) and not state.range_active and not state.breakout_pending_dir and not (range_long or range_short):
            direction = 1 if detected["line"] >= tl else -1
            entry = detected["line"]
            return {
                "direction": direction, "source": "IFVG", "entry": entry,
                "stop": entry - direction * atr * IFVG_SL_ATR,
            }
        return None

    def _advance(self, state: SymbolState, c: Candle, idx: int, ind: dict):
        bars = state.bars
        close, high, low, op = c.close, c.high, c.low, c.open
        atr, range_atr, tl = ind["atr"][idx], ind["range_atr"][idx], ind["tl"][idx]
        if not math.isfinite(atr) or atr <= 0:
            return None
        prev_tl = ind["tl"][idx - 1] if idx else float("nan")
        if math.isfinite(prev_tl):
            prevprev = ind["tl"][idx - 2] if idx >= 2 else float("nan")
            if close > 0 and tl > prev_tl and (not math.isfinite(prevprev) or prev_tl <= prevprev):
                state.trend = 1
            elif tl < prev_tl and (not math.isfinite(prevprev) or prev_tl >= prevprev):
                state.trend = -1

        # Smart Range: highest(high[2], rangeLen), lowest(low[2], rangeLen).
        range_long = range_short = False
        if idx >= RANGE_LEN + 1 and not state.range_active and state.breakout_pending_dir == 0:
            sample = bars[idx - RANGE_LEN - 1:idx - 1]
            top = max(x.high for x in sample)
            bottom = min(x.low for x in sample)
            if (
                math.isfinite(range_atr) and 0 < top - bottom <= range_atr * RANGE_MAX_ATR
                and idx - RANGE_LEN - 1 > state.last_range_break_bar
            ):
                state.range_active = True
                state.range_top, state.range_bottom = top, bottom
        if state.range_active:
            if close > state.range_top:
                state.range_active = False
                state.last_range_break_bar = idx
                state.breakout_pending_dir = 1
                state.breakout_bar, state.breakout_high, state.breakout_low = idx, high, low
            elif close < state.range_bottom:
                state.range_active = False
                state.last_range_break_bar = idx
                state.breakout_pending_dir = -1
                state.breakout_bar, state.breakout_high, state.breakout_low = idx, high, low
        if state.breakout_pending_dir and idx == state.breakout_bar + 1:
            range_long = state.breakout_pending_dir == 1 and close > state.breakout_high and close > op
            range_short = state.breakout_pending_dir == -1 and close < state.breakout_low and close < op
            state.breakout_pending_dir = 0
        elif state.breakout_pending_dir and idx > state.breakout_bar + 1:
            state.breakout_pending_dir = 0

        adx, dip, dim = ind["adx"][idx], ind["di_plus"][idx], ind["di_minus"][idx]
        ema, volavg = ind["ema"][idx], ind["volavg"][idx]
        trend_candidate = None
        if all(math.isfinite(x) for x in (adx, dip, dim, ema, volavg)):
            volume_ok = c.volume > volavg * VOL_MULT
            bull_trend = close > ema and dip > dim
            bear_trend = close < ema and dim > dip
            strong = adx > ADX_MIN
            candle_range = max(high - low, 1e-12)
            body = abs(close - op) / candle_range
            close_pos = (close - low) / candle_range
            bull_quality = close > op and body >= BODY_MIN and close_pos >= CLOSE_POS_MIN
            bear_quality = close < op and body >= BODY_MIN and close_pos <= 1 - CLOSE_POS_MIN
            bull_break = idx >= BREAKOUT_LEN and close > max(x.high for x in bars[idx - BREAKOUT_LEN:idx])
            bear_break = idx >= BREAKOUT_LEN and close < min(x.low for x in bars[idx - BREAKOUT_LEN:idx])
            cooldown = idx - state.last_trend_signal_bar > COOLDOWN
            range_confirm = range_long or range_short
            normal_allowed = not state.range_active and not state.breakout_pending_dir and not range_confirm and cooldown
            long_setup = (
                state.trend == 1 and bull_trend and strong and volume_ok
                and bull_break and bull_quality and normal_allowed
            )
            short_setup = (
                state.trend == -1 and bear_trend and strong and volume_ok
                and bear_break and bear_quality and normal_allowed
            )
            long_setup = long_setup or (
                range_long and state.trend == 1 and bull_trend and strong and volume_ok and bull_quality
            )
            short_setup = short_setup or (
                range_short and state.trend == -1 and bear_trend and strong and volume_ok and bear_quality
            )
            if state.pending_pullback == 0:
                if long_setup:
                    state.pending_pullback, state.pending_pullback_bar = 1, idx
                elif short_setup:
                    state.pending_pullback, state.pending_pullback_bar = -1, idx
            pull_long = pull_short = False
            if state.pending_pullback == 1:
                waited = idx - state.pending_pullback_bar
                invalid = waited > PULLBACK_WAIT or state.trend != 1 or close < tl - atr * PULLBACK_ATR
                if invalid:
                    state.pending_pullback = 0
                elif (
                    waited > 0 and low <= tl + atr * PULLBACK_ATR and close > tl
                    and abs(close - tl) <= atr * MAX_ENTRY_ATR
                    and bull_quality and bull_trend and strong and volume_ok
                ):
                    pull_long, state.pending_pullback = True, 0
            elif state.pending_pullback == -1:
                waited = idx - state.pending_pullback_bar
                invalid = waited > PULLBACK_WAIT or state.trend != -1 or close > tl + atr * PULLBACK_ATR
                if invalid:
                    state.pending_pullback = 0
                elif (
                    waited > 0 and high >= tl - atr * PULLBACK_ATR and close < tl
                    and abs(close - tl) <= atr * MAX_ENTRY_ATR
                    and bear_quality and bear_trend and strong and volume_ok
                ):
                    pull_short, state.pending_pullback = True, 0
            if not PULLBACK_ON:
                pull_long, pull_short = long_setup, short_setup
            trend_direction = 1 if pull_long else -1 if pull_short else 0
            if trend_direction:
                trend_candidate = {
                    "direction": trend_direction, "source": "TREND TARGETS",
                    "entry": close,
                    "stop": low - atr * TREND_SL_ATR if trend_direction == 1 else high + atr * TREND_SL_ATR,
                }

        # IFVG memory advances on every confirmed candle, even when Trend Targets wins priority.
        ifvg_candidate = self._ifvg_step(state, c, idx, atr, tl, range_long, range_short)
        return trend_candidate or ifvg_candidate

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
                    c for c in candles if state.last_bar is None or c.timestamp > state.last_bar
                ]
                if not new_candles:
                    continue
                for c in new_candles:
                    state.bars.append(c)
                    bars = state.bars
                    ind = _indicators(bars)
                    idx = len(bars) - 1
                    when = datetime.fromtimestamp((c.timestamp + TF_MS) / 1000, timezone.utc).isoformat()
                    existed = state.trade is not None
                    persisted = runtime.account.get_open_position(symbol, "TT_IFVG_UNIFIED")
                    legacy_open = [
                        p for p in runtime.account.positions_for_symbol(symbol, open_only=True)
                        if p.method != "TT_IFVG_UNIFIED"
                    ]
                    if state.trade is None and persisted:
                        direction = 1 if persisted.side is Side.LONG else -1
                        state.trade = TradeState(
                            direction, persisted.entry, persisted.stop,
                            persisted.tp1, persisted.tp2, persisted.tp3, persisted.method,
                            persisted.opened_at or when, persisted.tp1_done, persisted.tp2_done,
                        )
                        existed = True
                    existed = existed or bool(legacy_open)
                    is_latest = c.timestamp == candles[-1].timestamp
                    signal = self._advance(state, c, idx, ind)
                    if state.trade is not None:
                        self._manage_trade(symbol, state, c, when)
                    if legacy_open:
                        self._manage_legacy(symbol, c, when)
                    if signal and existed:
                        state.blocked += 1
                    elif signal and is_latest and symbol in manual:
                        if self._open_demo(symbol, signal, when):
                            signals += 1
                            if signal["source"] == "TREND TARGETS":
                                state.last_trend_signal_bar = idx
                    state.last_bar = c.timestamp
            except Exception:
                errors += 1
                log.exception("Botkeep unified TT/IFVG scan failed for %s", symbol)
        runtime.selected_symbols = manual
        runtime.last_scan_at = datetime.now(timezone.utc)
        runtime.scanner_state = "RUNNING" if errors == 0 else "RUNNING_WITH_ERRORS"
        return {"symbols": len(symbols), "signals": signals, "errors": errors}

    def run_forever(self, interval_seconds: int = 60):
        while True:
            started = time.monotonic()
            summary = self.scan_once()
            log.info("Botkeep 15m unified Trend Targets + IFVG scan completed: %s", summary)
            time.sleep(max(1, interval_seconds - (time.monotonic() - started)))
