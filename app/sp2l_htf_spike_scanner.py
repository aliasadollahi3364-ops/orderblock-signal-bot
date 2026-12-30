"""SP2L HTF Spike engine: independent 1H-4H setups with 15m confirmation."""
from __future__ import annotations

import hashlib
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from app.demo import Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle

log = logging.getLogger(__name__)
METHOD = "SP2L_HTF_SPIKE"
ENTRY_TF = "15m"
TF_MS = 900_000
HTF = {"1H": ("1h", 3_600_000), "2H": ("2h", 7_200_000),
       "3H": ("3h", 10_800_000), "4H": ("4h", 14_400_000)}
PRIORITY = ("4H", "3H", "2H", "1H")
ATR_LEN = 14
BODY_RATIO = 0.60
BODY_ATR = 0.80
MIN_SPIKE_BARS = 3
SETUP_MAX_BARS = 200
# Cover the full 200-bar lifetime of a 4H setup plus ATR warm-up when
# rebuilding HTF state after a process restart (1000 hourly bars = 250 x 4H).
HTF_HISTORY_HOURS = 1000
SL_BUFFER_TICKS = 5
TP3_R = 5.0
TP1_FRACTION = 0.40
TP2_FRACTION = 0.30


@dataclass
class SpikeSetup:
    timeframe: str
    direction: int
    spike_time: int
    stop_origin: float
    zone_top: float
    zone_bottom: float
    fill_time: int | None = None
    fill_seen: bool = False
    last_confirmation_time: int = 0
    born_time: int = 0
    last_processed_time: int = 0


def _valid_candles(rows: list[list[float]], interval: int, now_ms: int) -> list[Candle]:
    out = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            ts = int(row[0])
            o, h, lo, c, v = map(float, row[1:6])
        except (TypeError, ValueError):
            continue
        if ts + interval > now_ms or not all(math.isfinite(x) for x in (o, h, lo, c, v)):
            continue
        if min(o, h, lo, c) <= 0 or v < 0 or h < max(o, c, lo) or lo > min(o, c, h):
            continue
        out.append(Candle(ts, o, h, lo, c, v))
    return sorted({x.timestamp: x for x in out}.values(), key=lambda x: x.timestamp)



def _aggregate_hourly(rows: list[list[float]], hours: int) -> list[list[float]]:
    """Build aligned 2H/3H/4H candles from 1H data when an exchange lacks those intervals."""
    if hours <= 1:
        return rows
    width = hours * 3_600_000
    buckets: dict[int, list[list[float]]] = {}
    for row in rows:
        if len(row) < 6:
            continue
        try:
            ts = int(row[0])
        except (TypeError, ValueError):
            continue
        bucket = (ts // width) * width
        buckets.setdefault(bucket, []).append(row)
    result = []
    for bucket, group in sorted(buckets.items()):
        group = sorted(group, key=lambda x: int(x[0]))
        if len(group) != hours:
            continue
        if any(int(group[i][0]) - int(group[i-1][0]) != 3_600_000 for i in range(1, len(group))):
            continue
        result.append([
            bucket, float(group[0][1]), max(float(x[2]) for x in group),
            min(float(x[3]) for x in group), float(group[-1][4]),
            sum(float(x[5]) for x in group),
        ])
    return result


def _atr(bars: list[Candle], length: int = ATR_LEN) -> list[float]:
    values = []
    for i, bar in enumerate(bars):
        tr = bar.high - bar.low
        if i:
            tr = max(tr, abs(bar.high - bars[i-1].close), abs(bar.low - bars[i-1].close))
        values.append(tr)
    out = [float("nan")] * len(values)
    if len(values) < length:
        return out
    current = sum(values[:length]) / length
    out[length-1] = current
    for i in range(length, len(values)):
        current = (current * (length-1) + values[i]) / length
        out[i] = current
    return out


def _spike_setup(bars: list[Candle], name: str) -> SpikeSetup | None:
    """Mirror the Pine f_spike() state machine on closed HTF candles."""
    if len(bars) < ATR_LEN + MIN_SPIKE_BARS + 2:
        return None
    atrs = _atr(bars)
    up = dn = 0
    up_origin = dn_origin = None
    up_top = up_bot = dn_top = dn_bot = None
    latest: SpikeSetup | None = None
    for i, bar in enumerate(bars):
        atr_prev = atrs[i - 1] if i > 0 else float("nan")
        body = abs(bar.close - bar.open)
        rng = bar.high - bar.low
        strong = (
            math.isfinite(atr_prev) and rng > 0
            and body >= BODY_RATIO * rng
            and body >= BODY_ATR * atr_prev
        )
        up = up + 1 if strong and bar.close > bar.open else 0
        dn = dn + 1 if strong and bar.close < bar.open else 0

        if up == 1:
            up_origin = bar.low
            up_top = up_bot = None
        if dn == 1:
            dn_origin = bar.high
            dn_top = dn_bot = None

        # Pine keeps the first qualifying FVG for the active spike run.
        if up >= MIN_SPIKE_BARS and i >= 2 and bar.low > bars[i - 2].high:
            up_top, up_bot = bar.low, bars[i - 2].high
        if dn >= MIN_SPIKE_BARS and i >= 2 and bar.high < bars[i - 2].low:
            dn_top, dn_bot = bars[i - 2].low, bar.high

        if up >= MIN_SPIKE_BARS and up_top is not None:
            latest = SpikeSetup(name, 1, bar.timestamp, float(up_origin), up_top, up_bot)
        if dn >= MIN_SPIKE_BARS and dn_top is not None:
            latest = SpikeSetup(name, -1, bar.timestamp, float(dn_origin), dn_top, dn_bot)
    return latest


def _update_fvg_confirmation(setup: SpikeSetup, candle: Candle, bullish: bool, bearish: bool) -> bool:
    """Require a 50% FVG fill first, then a confirming pattern on a later 15m candle."""
    midpoint = (setup.zone_top + setup.zone_bottom) / 2
    filled = candle.low <= midpoint if setup.direction == 1 else candle.high >= midpoint
    if filled and not setup.fill_seen:
        setup.fill_seen = True
        setup.fill_time = candle.timestamp
        return False
    if not setup.fill_seen or setup.fill_time is None or candle.timestamp <= setup.fill_time:
        return False
    return bullish if setup.direction == 1 else bearish

def _setup_born_time(setup: SpikeSetup) -> int:
    """First 15m bar that can observe the fully closed HTF spike candle."""
    htf_close = setup.spike_time + HTF[setup.timeframe][1]
    return ((htf_close - 1) // TF_MS) * TF_MS


def _setup_expired(setup: SpikeSetup, now_bar_time: int) -> bool:
    return now_bar_time - setup.born_time >= SETUP_MAX_BARS * HTF[setup.timeframe][1]


def _restore_setup_progress(
    setup: SpikeSetup, entries: list[Candle], defer_last: bool = False
) -> bool:
    """Replay candles after the persisted cursor without emitting historical signals.

    A missing 15m candle makes the intervening path unknowable, so the setup is
    discarded conservatively. The latest candle can be deferred to the normal
    live path, where its confirmation pattern is evaluated exactly once.
    """
    cursor = setup.last_processed_time or setup.born_time
    pending = [candle for candle in entries if candle.timestamp > cursor]
    if defer_last and pending:
        pending = pending[:-1]
    for candle in pending:
        if candle.timestamp != cursor + TF_MS:
            return False
        invalidated = (
            candle.close < setup.zone_bottom if setup.direction == 1
            else candle.close > setup.zone_top
        )
        if invalidated:
            return False
        if not setup.fill_seen:
            _update_fvg_confirmation(setup, candle, False, False)
        cursor = candle.timestamp
    setup.last_processed_time = cursor
    return True


def _patterns(bars: list[Candle]) -> tuple[bool, bool]:
    if len(bars) < 3:
        return False, False
    p, c2, c = bars[-3], bars[-2], bars[-1]
    body = abs(c.close-c.open)
    rng = c.high-c.low
    upper = c.high-max(c.open,c.close)
    lower = min(c.open,c.close)-c.low
    bull_eng = c.close > c.open and c2.close < c2.open and c.close >= c2.open and c.open <= c2.close
    bear_eng = c.close < c.open and c2.close > c2.open and c.close <= c2.open and c.open >= c2.close
    bull_pin = rng > 0 and lower >= 2*body and lower >= .6*rng
    bear_pin = rng > 0 and upper >= 2*body and upper >= .6*rng
    small = abs(c2.close-c2.open) <= .5*abs(p.close-p.open)
    bull_star = p.close < p.open and small and c.close > c.open and c.close > (p.open+p.close)/2
    bear_star = p.close > p.open and small and c.close < c.open and c.close < (p.open+p.close)/2
    return bull_eng or bull_pin or bull_star, bear_eng or bear_pin or bear_star


class SP2LScanner:
    def __init__(self, market_data, notify, interval_seconds: int = 60):
        self.market_data = market_data
        self.notify = notify
        self.interval_seconds = max(15, interval_seconds)
        self.setups: dict[tuple[str, str], SpikeSetup] = {}
        self.last_entry_bar: dict[str, int] = {}
        self.last_htf_bar: dict[tuple[str, str], int] = {}
        self.last_spike_time: dict[tuple[str, str], int] = {}
        self.hydrated_symbols: set[str] = set()
        store = runtime.sp2l_storage
        if store is not None:
            try:
                saved_setups, saved_cursors = store.load_sp2l_scanner_state()
                self.last_spike_time.update(saved_cursors)
                allowed = set(SpikeSetup.__dataclass_fields__)
                for item in saved_setups:
                    payload = item.get("payload", {})
                    values = {key: value for key, value in payload.items() if key in allowed}
                    setup = SpikeSetup(**values)
                    key = (str(item["symbol"]), str(item["timeframe"]))
                    if setup.timeframe in HTF:
                        self.setups[key] = setup
                log.info("Restored %s active SP2L setups and %s spike cursors from SQLite.",
                         len(self.setups), len(self.last_spike_time))
            except Exception:
                log.exception("Could not restore SP2L setup state; scanner will rebuild conservatively.")

    def _persist_setup_state(self) -> None:
        store = runtime.sp2l_storage
        if store is None:
            return
        try:
            store.save_sp2l_scanner_state(self.setups, self.last_spike_time)
        except Exception:
            log.exception("Could not persist SP2L setup state.")

    def _manage_positions(self, symbol: str, candle: Candle, when: str) -> None:
        state_changed = False
        for pos in list(runtime.sp2l_account.positions_for_symbol(symbol, open_only=True)):
            if pos.method != METHOD or (pos.opened_at and when <= pos.opened_at):
                continue
            events = runtime.sp2l_account.process_candle(
                candle.high, candle.low, symbol=symbol, trade_id=pos.trade_id
            )
            if events:
                state_changed = True
            for event in events:
                kind = str(event.get("type", ""))
                labels = {"TP1":"حد سود اول", "TP2":"حد سود دوم", "TP3":"حد سود سوم",
                          "STOP":"حد ضرر", "BREAK_EVEN_STOP":"استاپ سربه‌سر",
                          "TP1_TRAILING_STOP":"استاپ روی TP1"}
                if kind in labels:
                    self.notify(f"📊 SP2L {labels[kind]} | {symbol}\nقیمت: {float(event.get('price',0)):g}\n"
                                f"سود/زیان تحقق‌یافته تا این مرحله: {pos.realized_pnl:+.4f} USDT\nفقط دمو.")
            if pos.closed and events:
                exit_event = events[-1]
                entry_fee = pos.quantity_initial * pos.entry * runtime.sp2l_account.fee_rate
                net_pnl = pos.realized_pnl - entry_fee
                margin = float(pos.margin_allocated or 0.0)
                outcome = "WIN" if net_pnl > 1e-9 else "LOSS" if net_pnl < -1e-9 else "BREAKEVEN"
                runtime.sp2l_closed_trade_events.append({
                    "trade_id": pos.trade_id,
                    "symbol": pos.symbol, "side": pos.side.value, "method": METHOD,
                    "type": "POSITION_CLOSED", "exit_type": exit_event.get("type", "CLOSED"),
                    "entry": pos.entry, "price": float(exit_event.get("price", 0)),
                    "opened_at": pos.opened_at, "time": when, "realized_pnl": net_pnl,
                    "entry_fee": entry_fee,
                    "margin_return_pct": net_pnl / margin * 100 if margin > 0 else 0.0,
                    "outcome": outcome,
                })
                self.notify(f"🏁 پایان معامله SP2L | {symbol}\nنتیجه: {outcome}\n"
                            f"خروج: {float(exit_event.get('price',0)):g}\n"
                            f"سود/زیان خالص با کارمزد ورود: {net_pnl:+.4f} USDT\nفقط دمو.")
        if state_changed:
            runtime.persist_sp2l_state()

    def _open(self, symbol: str, setup: SpikeSetup, candle: Candle, tick_size: float | None = None) -> bool:
        direction = setup.direction
        entry = candle.close
        tick = tick_size if tick_size is not None and math.isfinite(tick_size) and tick_size > 0 else max(entry*1e-8, 1e-12)
        stop = setup.stop_origin - direction * SL_BUFFER_TICKS * tick
        risk = (entry-stop)*direction
        if not math.isfinite(risk) or risk <= max(entry*1e-8,1e-12):
            return False
        identity = hashlib.sha256(
            f"{METHOD}|{symbol}|{setup.timeframe}|{setup.spike_time}|{candle.timestamp}".encode()
        ).hexdigest()
        store = runtime.sp2l_storage
        if store is not None and not store.claim_signal_notification(identity, datetime.now(timezone.utc).isoformat()):
            return False
        try:
            pos = runtime.sp2l_account.open_position(
                symbol, Side.LONG if direction == 1 else Side.SHORT,
                entry, stop, opened_at=datetime.fromtimestamp(candle.timestamp/1000, timezone.utc).isoformat(),
                risk_percent=1.0, risk_reward=TP3_R, method=METHOD,
                signal_sources=(METHOD,), tp1_fraction=TP1_FRACTION, tp2_fraction=TP2_FRACTION,
            )
            if store is not None:
                store.mark_signal_opened(identity)
            runtime.signal_count += 1
            runtime.persist_sp2l_state()
            self.notify(
                f"🎯 سیگنال SP2L | {symbol}\nجهت: {'BUY / LONG' if direction==1 else 'SELL / SHORT'}\n"
                f"منبع: اسپایک {setup.timeframe} + پرشدن ۵۰٪ FVG + تأیید کندل ۱۵ دقیقه\n"
                f"ورود: {pos.entry:g}\nحد ضرر: {pos.stop:g}\n"
                f"TP1: {pos.tp1:g}\nTP2: {pos.tp2:g}\nTP3: {pos.tp3:g}\n"
                f"مدیریت: ۴۰٪ در TP1، ۳۰٪ در TP2، باقی‌مانده در TP3؛ استاپ پس از TP1 سربه‌سر و پس از TP2 روی TP1.\n"
                f"معامله دمو ثبت شد؛ معاملات واقعی خاموش."
            )
            return True
        except Exception as exc:
            log.warning("SP2L demo entry skipped for %s: %s", symbol, exc)
            self.notify(f"⚠️ سیگنال SP2L در {symbol} تأیید شد، اما معامله دمو ثبت نشد: {exc}")
            return False

    def scan_symbol(self, symbol: str, tick_size: float | None = None) -> None:
        now_ms = int(time.time()*1000)
        # WEEX's recent-kline endpoint supports up to 1000 candles. On the
        # first scan, use that bounded window for restart reconstruction;
        # if it does not reach setup activation, discard that setup safely.
        entry_limit = 1000 if symbol not in self.hydrated_symbols else 240
        entry_rows = self.market_data.fetch_ohlcv(symbol, ENTRY_TF, entry_limit)
        entries = _valid_candles(entry_rows, TF_MS, now_ms)
        if len(entries) >= 5:
            self.hydrated_symbols.add(symbol)
        if len(entries) < 5:
            return
        last = entries[-1]
        if self.last_entry_bar.get(symbol) == last.timestamp:
            return
        when = datetime.fromtimestamp(last.timestamp/1000, timezone.utc).isoformat()
        # WEEX/CCXT does not expose every exchange timeframe consistently.
        # Fetch 1H once, then aggregate aligned 2H/3H/4H bars locally.
        # Do this before position management: if the HTF request fails, the
        # same 15m candle will be retried without applying its OHLC twice.
        hourly_rows = self.market_data.fetch_ohlcv(symbol, "1h", HTF_HISTORY_HOURS)
        self._manage_positions(symbol, last, when)
        for name in ("1H","2H","3H","4H"):
            tf, interval = HTF[name]
            rows = hourly_rows if name == "1H" else _aggregate_hourly(hourly_rows, int(name[0]))
            bars = _valid_candles(rows, interval, now_ms)
            if len(bars) < 20:
                continue
            key = (symbol,name)
            newest = bars[-1].timestamp
            if self.last_htf_bar.get(key) != newest:
                self.last_htf_bar[key] = newest
                found = _spike_setup(bars, name)
                if found is not None and found.spike_time > self.last_spike_time.get(key, 0):
                    self.last_spike_time[key] = found.spike_time
                    # Preserve the HTF-derived activation time and durable
                    # 15m replay cursor; never refresh age on process restart.
                    found.born_time = _setup_born_time(found)
                    found.last_processed_time = found.born_time
                    if _setup_expired(found, last.timestamp):
                        self.setups.pop(key, None)
                    else:
                        self.setups[key] = found
        # Replay any bars missed while the process was offline. Keep the
        # newest closed candle for the live confirmation path below.
        for key, setup in list(self.setups.items()):
            if key[0] != symbol:
                continue
            if _setup_expired(setup, last.timestamp):
                self.setups.pop(key, None)
                continue
            if not _restore_setup_progress(setup, entries, defer_last=True):
                self.setups.pop(key, None)
        bull, bear = _patterns(entries)
        ready = []
        for name in PRIORITY:
            setup = self.setups.get((symbol,name))
            if setup is None:
                continue
            # Pine's f_update() creates a fresh setup in the isNew branch;
            # that same 15m candle is not evaluated for touch, invalidation,
            # expiry, or confirmation. Start processing from the next close.
            if setup.born_time and last.timestamp <= setup.born_time:
                setup.last_processed_time = max(setup.last_processed_time, setup.born_time)
                continue
            if _setup_expired(setup, last.timestamp):
                self.setups.pop((symbol,name),None)
                continue
            # A gap in the 15m sequence means the price path cannot be proven.
            if last.timestamp <= setup.last_processed_time:
                continue
            if last.timestamp != setup.last_processed_time + TF_MS:
                self.setups.pop((symbol,name),None)
                continue
            # Wait for price to trade through at least half the gap. This is
            # deliberately separate from the later 15m confirmation candle.
            invalidated = last.close < setup.zone_bottom if setup.direction == 1 else last.close > setup.zone_top
            if invalidated:
                self.setups.pop((symbol,name),None)
                setup.last_processed_time = last.timestamp
                continue
            if _update_fvg_confirmation(setup, last, bull, bear):
                ready.append((name,setup))
            setup.last_processed_time = last.timestamp
        if ready and not runtime.sp2l_account.get_open_position(symbol, METHOD):
            name, setup = ready[0]
            if self._open(symbol, setup, last, tick_size):
                self.setups.pop((symbol,name),None)
        self._persist_setup_state()
        # Commit the entry-candle cursor only after all data fetches, setup
        # processing, and persistence complete. A transient HTF/API error must
        # leave this candle eligible for retry on the next scan cycle.
        self.last_entry_bar[symbol] = last.timestamp

    def run_forever(self, interval_seconds: int | None = None) -> None:
        delay = max(15, int(interval_seconds or self.interval_seconds))
        while True:
            symbols = list(runtime.manual_symbols)
            for requested in symbols:
                try:
                    candidate = self.market_data.resolve_manual_symbol(requested)
                    self.scan_symbol(candidate.symbol, candidate.tick_size)
                except Exception as exc:
                    log.warning("SP2L scan failed for %s: %s", requested, exc)
            time.sleep(delay)
