"""Lightweight crypto news and DXY context feeds; informational only."""
from __future__ import annotations

import email.utils
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

DXY_URLS = (
    "https://query1.finance.yahoo.com/v8/finance/chart/%5EDXY?range=5d&interval=15m",
)
NEWS_FEEDS = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
)
CRYPTO_TERMS = (
    "bitcoin", "btc", "ethereum", "ether", "eth", "crypto", "cryptocurrency",
    "altcoin", "solana", "sol", "xrp", "ripple", "binance", "coinbase",
    "stablecoin", "defi", "etf", "sec", "fed", "federal reserve",
    "interest rate", "inflation", "consumer price index", "cpi", "pce",
)
POSITIVE_TERMS = ("approval", "approved", "inflow", "adoption", "bullish", "record high", "launch")
NEGATIVE_TERMS = ("hack", "exploit", "lawsuit", "ban", "outflow", "liquidation", "bankruptcy", "bearish", "breach")


def _pct_change(new: float, old: float) -> float | None:
    return ((new / old) - 1.0) * 100.0 if old else None


def _trend(values: list[float], lookback: int) -> str:
    if len(values) < lookback + 1:
        return "نامشخص"
    change = _pct_change(values[-1], values[-lookback - 1])
    if change is None:
        return "نامشخص"
    if change >= 0.03:
        return "صعودی"
    if change <= -0.03:
        return "نزولی"
    return "خنثی"


def fetch_dxy_snapshot(timeout: int = 7) -> dict[str, Any]:
    """Fetch the DXY index itself from Yahoo chart API; never substitute a futures proxy."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MarketContextBot/1.0)"}
    url = DXY_URLS[0]
    try:
        response = requests.get(url, headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        result = payload["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        closes = [float(value) for value in quote.get("close", []) if value is not None][-400:]
        if len(closes) < 2:
            raise ValueError("DXY feed returned too few candles")
        meta = result.get("meta", {})
        price = float(meta.get("regularMarketPrice") or closes[-1])
        previous = meta.get("chartPreviousClose") or meta.get("previousClose")
        if not previous and len(closes) >= 97:
            previous = closes[-97]
        daily_change = _pct_change(price, float(previous)) if previous else None
        return {
            "symbol": "DXY", "price": price, "daily_change_pct": daily_change,
            "trend_15m": _trend(closes, 1), "trend_1h": _trend(closes, 4),
            "trend_4h": _trend(closes, 16),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "source": "Yahoo Finance chart (^DXY)", "status": "ok",
        }
    except Exception as exc:
        logger.warning("DXY source failed: %s", exc)
        return {
            "symbol": "DXY", "status": "unavailable", "error": str(exc)[:500],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }


def _contains_term(text: str, term: str) -> bool:
    text = text.lower()
    term = term.lower()
    if len(term) <= 4 and " " not in term:
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return term in text


def _classify_news(title: str, description: str) -> tuple[str, str]:
    text = f"{title} {description}".lower()
    positive = sum(_contains_term(text, term) for term in POSITIVE_TERMS)
    negative = sum(_contains_term(text, term) for term in NEGATIVE_TERMS)
    if positive > negative:
        sentiment = "مثبت"
    elif negative > positive:
        sentiment = "منفی"
    else:
        sentiment = "خنثی"
    high_impact = any(_contains_term(text, term) for term in (
        "federal reserve", "sec", "etf", "hack", "exploit", "lawsuit",
        "bankruptcy", "binance", "coinbase", "interest rate",
    ))
    return sentiment, "زیاد" if high_impact else "معمولی"


def fetch_crypto_news(per_feed: int = 12, timeout: int = 6) -> list[dict[str, Any]]:
    """Read a small number of public RSS headlines; no AI claims or trade signals."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MarketContextBot/1.0)"}
    found: dict[str, dict[str, Any]] = {}
    for source, url in NEWS_FEEDS:
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = root.findall(".//item")[:per_feed]
            for item in items:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                description = (item.findtext("description") or "").strip()
                if not title or not link:
                    continue
                combined = f"{title} {description}".lower()
                if not any(_contains_term(combined, term) for term in CRYPTO_TERMS):
                    continue
                guid = (item.findtext("guid") or link).strip()
                published = item.findtext("pubDate") or ""
                try:
                    published_at = email.utils.parsedate_to_datetime(published).astimezone(timezone.utc)
                    published_iso = published_at.isoformat()
                except Exception:
                    published_iso = None
                sentiment, impact = _classify_news(title, description)
                found[guid] = {
                    "id": guid, "title": title[:300], "url": link,
                    "source": source, "published_at": published_iso,
                    "sentiment": sentiment, "impact": impact,
                }
        except Exception:
            logger.exception("Crypto RSS feed failed: %s", source)
    return sorted(
        found.values(),
        key=lambda item: item.get("published_at") or "",
        reverse=True,
    )[:30]


class MarketContextState:
    """In-memory de-duplication and latest snapshots; intentionally no heavy DB writes."""

    def __init__(self) -> None:
        self.dxy: dict[str, Any] = {"symbol": "DXY", "status": "pending"}
        self.news: list[dict[str, Any]] = []
        self._seen_news: set[str] = set()
        self._initialized_news = False
        self.last_news_check: float | None = None
        self.last_dxy_check: float | None = None

    def update_news(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self.news = items[:30]
        if not self._initialized_news:
            self._seen_news.update(item["id"] for item in items)
            self._initialized_news = True
            return []
        fresh = [item for item in items if item["id"] not in self._seen_news]
        self._seen_news.update(item["id"] for item in items)
        if len(self._seen_news) > 1000:
            self._seen_news = set(item["id"] for item in items)
        return fresh

    def update_dxy(self, snapshot: dict[str, Any]) -> None:
        self.dxy = snapshot
        self.last_dxy_check = time.time()
