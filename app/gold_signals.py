"""Independent 18K-gold signal engine using NerkhAra prices.

NerkhAra refreshes about every ten minutes. We persist each fresh observation and
build closed 1h/4h candles locally; no exchange orders are ever placed.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

logger = logging.getLogger(__name__)
BASE_URL = "https://nerkhara.com/api/v1/latest/{}.json"
POLL_SECONDS = 600
REQUEST_TIMEOUT = 8
MAX_AGE_SECONDS = 20 * 60


@dataclass(frozen=True)
class GoldMarket:
    price_toman: float
    updated_at: datetime
    usd_toman: float | None
    ounce_usd: float | None


@dataclass(frozen=True)
class GoldSignal:
    side: str
    candle_time: str
    entry: float
    entry2: float
    entry3: float
    stop: float
    tp1: float
    tp2: float
    tp3: float
    rsi: float
    trend_4h: str
    usd_toman: float | None
    ounce_usd: float | None


class NerkhAraClient:
    def __init__(self) -> None:
        self.session = requests.Session()

    def _item(self, item_id: str) -> dict:
        response = self.session.get(BASE_URL.format(item_id), timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        item = payload.get("item")
        if not isinstance(item, dict) or item.get("id") != item_id:
            raise ValueError(f"NerkhAra response missing {item_id}.")
        if item.get("stale") is True:
            raise ValueError(f"NerkhAra marked {item_id} stale.")
        return item

    @staticmethod
    def _timestamp(item: dict) -> datetime:
        raw = item.get("updated_utc")
        if not raw:
            raise ValueError("NerkhAra item has no updated_utc.")
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        stamp = stamp.astimezone(timezone.utc)
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if age < -60 or age > MAX_AGE_SECONDS:
            raise ValueError(f"NerkhAra timestamp is outside freshness window ({age:.0f}s).")
        return stamp

    def fetch(self) -> GoldMarket:
        gold = self._item("gold-18k")
        if gold.get("unit") != "IRT" or float(gold.get("price", 0)) <= 0:
            raise ValueError("Invalid 18K gold price/unit from NerkhAra.")
        updated = self._timestamp(gold)

        def optional(item_id: str, unit: str) -> float | None:
            try:
                item = self._item(item_id)
                if item.get("unit") != unit:
                    return None
                value = float(item.get("price", 0))
                return value if value > 0 else None
            except Exception:
                logger.warning("Optional NerkhAra context %s unavailable.", item_id, exc_info=True)
                return None

        return GoldMarket(
            price_toman=float(gold["price"]),
            updated_at=updated,
            usd_toman=optional("usd", "IRT"),
            ounce_usd=optional("xau", "USD"),
        )


class GoldSignalStore:
    def __init__(self, database_path: str) -> None:
        if database_path != ":memory:":
            Path(database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.database_path = database_path
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS gold_price_samples (
                    observed_at TEXT PRIMARY KEY,
                    price_toman REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS gold_signal_candles (
                    candle_time TEXT PRIMARY KEY,
                    side TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS gold_signal_progress (
                    candle_time TEXT PRIMARY KEY, side TEXT NOT NULL,
                    entry1 REAL NOT NULL, entry2 REAL NOT NULL, entry3 REAL NOT NULL,
                    stop REAL NOT NULL, tp1 REAL NOT NULL, tp2 REAL NOT NULL, tp3 REAL NOT NULL,
                    entry1_hit INTEGER NOT NULL DEFAULT 0, entry2_hit INTEGER NOT NULL DEFAULT 0,
                    entry3_hit INTEGER NOT NULL DEFAULT 0, tp1_hit INTEGER NOT NULL DEFAULT 0,
                    tp2_hit INTEGER NOT NULL DEFAULT 0, tp3_hit INTEGER NOT NULL DEFAULT 0,
                    stop_hit INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0
                )
            """)

    def _connect(self):
        return sqlite3.connect(self.database_path, timeout=30)

    def add_sample(self, market: GoldMarket) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO gold_price_samples(observed_at, price_toman) VALUES (?, ?)",
                (market.updated_at.isoformat(), market.price_toman),
            )
            cutoff = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp() - 180 * 86400, timezone.utc
            ).isoformat()
            db.execute("DELETE FROM gold_price_samples WHERE observed_at < ?", (cutoff,))

    def samples(self) -> list[tuple[datetime, float]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT observed_at, price_toman FROM gold_price_samples ORDER BY observed_at"
            ).fetchall()
        return [(datetime.fromisoformat(t), float(p)) for t, p in rows]

    def signal_sent(self, candle_time: str) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM gold_signal_candles WHERE candle_time=?", (candle_time,)
            ).fetchone() is not None

    def mark_signal(self, signal: GoldSignal) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO gold_signal_candles(candle_time, side) VALUES (?, ?)",
                (signal.candle_time, signal.side),
            )
            db.execute("""
                INSERT OR IGNORE INTO gold_signal_progress(
                    candle_time, side, entry1, entry2, entry3, stop, tp1, tp2, tp3
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (signal.candle_time, signal.side, signal.entry, signal.entry2,
                  signal.entry3, signal.stop, signal.tp1, signal.tp2, signal.tp3))

    def pending_events(self, price: float) -> list[tuple[str, str, str]]:
        events = []
        with self._connect() as db:
            rows = db.execute("""
                SELECT candle_time, side, entry1, entry2, entry3, stop, tp1, tp2, tp3,
                       entry1_hit, entry2_hit, entry3_hit, tp1_hit, tp2_hit, tp3_hit,
                       stop_hit, closed
                FROM gold_signal_progress WHERE closed=0 ORDER BY candle_time
            """).fetchall()
        for row in rows:
            stamp, side, e1, e2, e3, stop, tp1, tp2, tp3, h1, h2, h3, t1, t2, t3, sh, _ = row
            buy = side == "BUY"
            entries = [(e1, h1, "ENTRY1", 40), (e2, h2, "ENTRY2", 30), (e3, h3, "ENTRY3", 30)]
            for level, hit, key, weight in entries:
                touched = price <= level if buy else price >= level
                if not hit and touched:
                    events.append((stamp, key, f"🟡 پله {key[-1]} ورود فعال شد ({weight}٪ سرمایه)\nقیمت فعلی: {format_toman(price)}\nقیمت پله: {format_toman(level)}"))
            any_entry = bool(h1 or h2 or h3 or any((price <= level if buy else price >= level) for level, _, _, _ in entries))
            if any_entry:
                stop_touched = price <= stop if buy else price >= stop
                if not sh and stop_touched:
                    events.append((stamp, "STOP", f"🛑 حد ضرر سیگنال طلای ۱۸ عیار فعال شد.\nقیمت فعلی: {format_toman(price)}\nحد ضرر: {format_toman(stop)}"))
                    continue
                for level, hit, key in [(tp1, t1, "TP1"), (tp2, t2, "TP2"), (tp3, t3, "TP3")]:
                    touched = price >= level if buy else price <= level
                    if not hit and touched:
                        events.append((stamp, key, f"🎯 هدف {key[-1]} طلای ۱۸ عیار لمس شد.\nقیمت فعلی: {format_toman(price)}\nهدف: {format_toman(level)}"))
        return events

    def mark_event(self, candle_time: str, event: str) -> None:
        column = {"ENTRY1": "entry1_hit", "ENTRY2": "entry2_hit", "ENTRY3": "entry3_hit",
                  "TP1": "tp1_hit", "TP2": "tp2_hit", "TP3": "tp3_hit", "STOP": "stop_hit"}[event]
        with self._connect() as db:
            db.execute(f"UPDATE gold_signal_progress SET {column}=1 WHERE candle_time=?", (candle_time,))
            if event in ("TP3", "STOP"):
                db.execute("UPDATE gold_signal_progress SET closed=1 WHERE candle_time=?", (candle_time,))


def _ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    result = [sum(values[:period]) / period]
    for value in values[period:]:
        result.append(value * alpha + result[-1] * (1.0 - alpha))
    return result


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def _candles(samples: list[tuple[datetime, float]], hours: int) -> list[dict]:
    buckets: dict[str, list[tuple[datetime, float]]] = {}
    seconds = hours * 3600
    for stamp, price in samples:
        epoch = int(stamp.timestamp())
        start = epoch - epoch % seconds
        key = datetime.fromtimestamp(start, timezone.utc).isoformat()
        buckets.setdefault(key, []).append((stamp, price))
    candles = []
    for key in sorted(buckets):
        points = sorted(buckets[key], key=lambda item: item[0])
        candles.append({
            "time": key,
            "open": points[0][1],
            "high": max(p for _, p in points),
            "low": min(p for _, p in points),
            "close": points[-1][1],
            "samples": len(points),
        })
    return candles


def analyze_gold(samples: list[tuple[datetime, float]],
                 usd_toman: float | None = None,
                 ounce_usd: float | None = None) -> GoldSignal | None:
    """Create one confirmed 1h signal aligned with the closed 4h trend."""
    one_hour = _candles(samples, 1)
    four_hour = _candles(samples, 4)
    if len(one_hour) < 60 or len(four_hour) < 52:
        return None

    # Ignore the currently forming candle; only closed candles may signal.
    now = datetime.now(timezone.utc)
    one_hour = [c for c in one_hour if c["samples"] >= 3 and
                (datetime.fromisoformat(c["time"]).timestamp() + 3600) <= now.timestamp()]
    four_hour = [c for c in four_hour if c["samples"] >= 8 and
                 (datetime.fromisoformat(c["time"]).timestamp() + 14400) <= now.timestamp()]
    if len(one_hour) < 60 or len(four_hour) < 52:
        return None

    close1 = [c["close"] for c in one_hour]
    close4 = [c["close"] for c in four_hour]
    ema20_4 = _ema(close4, 20)
    ema50_4 = _ema(close4, 50)
    if not ema20_4 or not ema50_4:
        return None
    trend_up = ema20_4[-1] > ema50_4[-1] and close4[-1] > ema20_4[-1]
    trend_down = ema20_4[-1] < ema50_4[-1] and close4[-1] < ema20_4[-1]

    ema9 = _ema(close1, 9)
    ema21 = _ema(close1, 21)
    if len(ema9) < 2 or len(ema21) < 2:
        return None
    # Align EMA arrays to their respective starting indices.
    prev_idx = len(close1) - 2
    curr_idx = len(close1) - 1
    prev9, curr9 = ema9[prev_idx - 8], ema9[curr_idx - 8]
    prev21, curr21 = ema21[prev_idx - 20], ema21[curr_idx - 20]
    rsi = _rsi(close1)
    if rsi is None:
        return None

    side = None
    if trend_up and prev9 <= prev21 and curr9 > curr21 and rsi >= 52:
        side = "BUY"
    elif trend_down and prev9 >= prev21 and curr9 < curr21 and rsi <= 48:
        side = "SELL"
    if side is None:
        return None

    recent = one_hour[-15:]
    true_ranges = []
    for index, candle in enumerate(recent):
        previous_close = recent[index - 1]["close"] if index else candle["close"]
        true_ranges.append(max(
            candle["high"] - candle["low"],
            abs(candle["high"] - previous_close),
            abs(candle["low"] - previous_close),
        ))
    atr = sum(true_ranges[-14:]) / min(14, len(true_ranges))
    if atr <= 0:
        return None
    entry = close1[-1]
    distance = atr * 1.5
    sign = 1 if side == "BUY" else -1
    stop = entry - sign * distance
    entry2 = entry - sign * distance * 0.35
    entry3 = entry - sign * distance * 0.70
    weighted_entry = entry * 0.40 + entry2 * 0.30 + entry3 * 0.30
    risk_from_average = abs(weighted_entry - stop)
    return GoldSignal(
        side=side,
        candle_time=one_hour[-1]["time"],
        entry=entry,
        entry2=entry2,
        entry3=entry3,
        stop=stop,
        tp1=weighted_entry + sign * risk_from_average * 1.5,
        tp2=weighted_entry + sign * risk_from_average * 2.0,
        tp3=weighted_entry + sign * risk_from_average * 3.0,
        rsi=rsi,
        trend_4h="صعودی" if trend_up else "نزولی",
        usd_toman=usd_toman,
        ounce_usd=ounce_usd,
    )


class GoldSignalEngine:
    def __init__(self, database_path: str) -> None:
        self.client = NerkhAraClient()
        self.store = GoldSignalStore(database_path)

    def poll(self) -> tuple[GoldMarket, GoldSignal | None]:
        market = self.client.fetch()
        self.store.add_sample(market)
        signal = analyze_gold(
            self.store.samples(), market.usd_toman, market.ounce_usd
        )
        if signal is not None and self.store.signal_sent(signal.candle_time):
            signal = None
        return market, signal

    def mark_sent(self, signal: GoldSignal) -> None:
        self.store.mark_signal(signal)

    def pending_events(self, market: GoldMarket) -> list[tuple[str, str, str]]:
        return self.store.pending_events(market.price_toman)

    def mark_event(self, candle_time: str, event: str) -> None:
        self.store.mark_event(candle_time, event)


def format_toman(value: float) -> str:
    return f"{value:,.0f} تومان"


def format_gold_signal(signal: GoldSignal, market: GoldMarket) -> str:
    side = "خرید" if signal.side == "BUY" else "فروش"
    lines = [
        f"🟡 سیگنال {side} طلای ۱۸ عیار",
        "استراتژی مستقل طلا | تأیید کندل بسته‌شده",
        "ورود پله‌ای (تقسیم سرمایه: ۴۰٪ / ۳۰٪ / ۳۰٪):",
        f"پله ۱: {format_toman(signal.entry)}",
        f"پله ۲: {format_toman(signal.entry2)}",
        f"پله ۳: {format_toman(signal.entry3)}",
        f"حد ضرر: {format_toman(signal.stop)}",
        f"هدف ۱: {format_toman(signal.tp1)}",
        f"هدف ۲: {format_toman(signal.tp2)}",
        f"هدف ۳: {format_toman(signal.tp3)}",
        f"RSI یک‌ساعته: {signal.rsi:.1f}",
        f"روند چهارساعته: {signal.trend_4h}",
        f"دلار آزاد: {format_toman(market.usd_toman)}" if market.usd_toman else "دلار آزاد: داده در دسترس نیست",
        f"انس جهانی: {market.ounce_usd:,.2f} دلار" if market.ounce_usd else "انس جهانی: داده در دسترس نیست",
        f"زمان نرخ طلا: {market.updated_at.strftime('%Y-%m-%d %H:%M UTC')}",
        "منبع قیمت: NerkhAra https://nerkhara.com/en/tala-18-ayar/",
        "این پیام سیگنال تحلیلی است؛ هیچ سفارش یا معامله خودکاری ثبت نمی‌شود.",
    ]
    return "\n".join(lines)
