"""Nobitex USDT/IRT display conversion for signal notifications.
Nobitex reports USDT/IRT prices in rial (RLS); convert to toman for display only.
"""
from __future__ import annotations
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
import requests

logger = logging.getLogger(__name__)
RATE_URL = "https://apiv2.nobitex.ir/v3/orderbook/USDTIRT"
CACHE_SECONDS = 10
MAX_RATE_AGE_SECONDS = 5 * 60
REQUEST_TIMEOUT_SECONDS = 8

@dataclass(frozen=True)
class UsdRate:
    toman: float
    updated_at: datetime

class NobitexUsdRate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: UsdRate | None = None
        self._checked_at: float | None = None

    @staticmethod
    def _parse(payload: dict) -> UsdRate:
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            raise ValueError("Nobitex returned an unsuccessful orderbook response.")
        raw_price, raw_updated = payload.get("lastTradePrice"), payload.get("lastUpdate")
        if raw_price is None or raw_updated is None:
            raise ValueError("Nobitex response is missing lastTradePrice or lastUpdate.")
        price_riyal, updated_ms = float(raw_price), int(raw_updated)
        if price_riyal <= 0 or updated_ms <= 0:
            raise ValueError("Nobitex returned a non-positive price or timestamp.")
        updated_at = datetime.fromtimestamp(updated_ms / 1000, timezone.utc)
        age = (datetime.now(timezone.utc) - updated_at).total_seconds()
        if age < -60 or age > MAX_RATE_AGE_SECONDS:
            raise ValueError(f"Nobitex USDT/IRT orderbook is outside freshness window ({age:.0f}s).")
        return UsdRate(toman=price_riyal / 10.0, updated_at=updated_at)

    def get_rate(self) -> UsdRate | None:
        now = time.monotonic()
        with self._lock:
            if self._checked_at is not None and now - self._checked_at < CACHE_SECONDS:
                return self._cached
            try:
                response = requests.get(RATE_URL, timeout=REQUEST_TIMEOUT_SECONDS)
                response.raise_for_status()
                self._cached = self._parse(response.json())
                self._checked_at = now
                return self._cached
            except Exception:
                logger.warning("Nobitex USDT/toman rate unavailable; toman signal will be omitted.", exc_info=True)
                self._cached = None
                self._checked_at = now
                return None

    def source_line(self, rate: UsdRate | None = None) -> str:
        current = rate if rate is not None else self.get_rate()
        if current is None:
            return ""
        updated = current.updated_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        return f"منبع نرخ: نوبیتکس | هر تتر: {current.toman:,.0f} تومان | به‌روزرسانی: {updated}"

def format_usdt_price(price_usdt: float) -> str:
    return f"{float(price_usdt):.8g} USDT"

def format_toman_value(price_usdt: float, rate: UsdRate) -> str:
    return f"{float(price_usdt) * rate.toman:,.0f} تومان"

def format_signal_messages(symbol: str, side: str, entry: float, stop: float,
                           tp1: float, tp2: float, tp3: float,
                           rate: UsdRate | None, extra: str = "") -> tuple[str, str | None]:
    direction_fa = "خرید" if side.upper() in {"BUY", "LONG"} else "فروش"
    header = f"{symbol}\nجهت: {direction_fa} ({side.upper()})"
    values = (("قیمت ورود", entry), ("قیمت استاپ", stop),
              ("تیپی ۱", tp1), ("تیپی ۲", tp2), ("تیپی ۳", tp3))
    usd_lines = [header] + [f"{label}: {format_usdt_price(value)}" for label, value in values]
    toman_lines = ([header] + [f"{label}: {format_toman_value(value, rate)}" for label, value in values]) if rate else None
    if extra:
        usd_lines.append(extra)
        if toman_lines is not None:
            toman_lines.append(extra)
    if rate and toman_lines is not None:
        toman_lines.append(f"نرخ تبدیل: {rate.toman:,.0f} تومان برای هر USDT")
    return "\n".join(usd_lines), "\n".join(toman_lines) if toman_lines is not None else None

usd_rate = NobitexUsdRate()

def format_price(price_usdt: float) -> str:
    rate = usd_rate.get_rate()
    return format_usdt_price(price_usdt) if rate is None else (
        f"{format_usdt_price(price_usdt)} | {format_toman_value(price_usdt, rate)}"
    )

def format_toman_price(price_usdt: float) -> str:
    rate = usd_rate.get_rate()
    return format_toman_value(price_usdt, rate) if rate else "نرخ تومان در دسترس نیست"

def rate_source_line() -> str:
    return usd_rate.source_line()
