"""Fresh Tehran free-market USD/USDT to toman display conversion.

This module is display-only. It must never be used by strategy, sizing, PnL,
or order-execution calculations.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import requests

logger = logging.getLogger(__name__)
RATE_URL = "https://nerkhara.com/api/v1/latest/usd.json"
CACHE_SECONDS = 300
MAX_RATE_AGE_SECONDS = 20 * 60
REQUEST_TIMEOUT_SECONDS = 8


@dataclass(frozen=True)
class UsdRate:
    toman: float
    updated_at: datetime


class FreeMarketUsdRate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: UsdRate | None = None
        self._checked_at: float | None = None

    @staticmethod
    def _parse(payload: dict) -> UsdRate:
        item = payload.get("item")
        if not isinstance(item, dict):
            raise ValueError("NerkhAra response has no item object.")
        if item.get("id") != "usd" or item.get("unit") != "IRT":
            raise ValueError("NerkhAra response is not a USD rate in toman.")
        if item.get("stale") is True:
            raise ValueError("NerkhAra marked the USD rate as stale.")
        price = float(item["price"])
        if price <= 0:
            raise ValueError("NerkhAra returned a non-positive USD rate.")
        raw_updated = item.get("updated_utc")
        if not raw_updated:
            raise ValueError("NerkhAra response has no update timestamp.")
        updated_at = datetime.fromisoformat(str(raw_updated).replace("Z", "+00:00"))
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        updated_at = updated_at.astimezone(timezone.utc)
        age = (datetime.now(timezone.utc) - updated_at).total_seconds()
        if age < -60 or age > MAX_RATE_AGE_SECONDS:
            raise ValueError(f"NerkhAra USD rate timestamp is outside freshness window ({age:.0f}s).")
        return UsdRate(toman=price, updated_at=updated_at)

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
                logger.warning("Free-market USD/toman API unavailable; conversion will be omitted.", exc_info=True)
                self._checked_at = now
                if self._cached is not None:
                    age = (datetime.now(timezone.utc) - self._cached.updated_at).total_seconds()
                    if 0 <= age <= MAX_RATE_AGE_SECONDS:
                        return self._cached
                self._cached = None
                return None

    def format_price(self, price_usdt: float) -> str:
        value = float(price_usdt)
        rate = self.get_rate()
        if rate is None:
            return f"{value:.8g} USDT"
        toman = value * rate.toman
        toman_text = f"{toman:,.2f}".rstrip("0").rstrip(".")
        return f"{value:.8g} USDT | {toman_text} تومان"

    def source_line(self) -> str:
        rate = self.get_rate()
        if rate is None:
            return ""
        updated = rate.updated_at.strftime("%Y-%m-%d %H:%M UTC")
        return f"منبع نرخ دلار آزاد: نرخ‌آرا https://nerkhara.com/en/dollar/ | آخرین به‌روزرسانی: {updated}"


usd_rate = FreeMarketUsdRate()


def format_price(price_usdt: float) -> str:
    """Legacy dual-unit formatter for non-signal status notifications."""
    return usd_rate.format_price(price_usdt)


def format_usdt_price(price_usdt: float) -> str:
    """Format a price strictly in the exchange quote currency."""
    return f"{float(price_usdt):.8g} USDT"


def format_toman_price(price_usdt: float) -> str:
    """Convert a USDT price to toman for display only; never fall back to USDT."""
    rate = usd_rate.get_rate()
    if rate is None:
        return "نرخ تومان در دسترس نیست"
    toman = float(price_usdt) * rate.toman
    toman_text = f"{toman:,.2f}".rstrip("0").rstrip(".")
    return f"{toman_text} تومان"


def rate_source_line() -> str:
    return usd_rate.source_line()
