"""NerkhAra client and display-only 18K gold price/bubble data."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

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


class NerkhAraClient:
    """Fetch current 18K gold price plus optional FX and ounce context."""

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


def format_toman(value: float) -> str:
    return f"{value:,.0f} تومان"


def estimate_bubble_toman(market: GoldMarket) -> float | None:
    """Estimate 18K premium over the ounce/FX-implied intrinsic value."""
    if market.usd_toman is None or market.ounce_usd is None:
        return None
    intrinsic_18k = market.ounce_usd * market.usd_toman * 0.75 / 31.1034768
    return market.price_toman - intrinsic_18k
