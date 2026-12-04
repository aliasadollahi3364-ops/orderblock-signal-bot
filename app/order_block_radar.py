"""Independent 4H Order Block proximity radar for manually selected WEEX symbols.

This module only maintains a watchlist and sends proximity alerts. It never
creates strategy signals, demo positions, or exchange orders.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.market_data import WeexMarketData
from app.runtime import runtime
from app.scanner import MS_4H, _to_candles
from app.strategy_pine_v6 import OrderBlockStrategy

log = logging.getLogger(__name__)
RADAR_INTERVAL_SECONDS = 15 * 60
RADAR_DISTANCE_ATR = 0.75
RADAR_MIN_OB_SCORE = 70


def build_radar_snapshot(market_data: Any, symbols: list[str], min_ob_score: int = RADAR_MIN_OB_SCORE) -> dict[str, dict]:
    """Build one nearest qualifying active 4H OB record per manually selected symbol."""
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    snapshot: dict[str, dict] = {}
    for requested in list(symbols):
        try:
            market = market_data.resolve_manual_symbol(requested)
            bars = _to_candles(market_data.fetch_ohlcv(market.symbol, "4h", 220))
            engine = OrderBlockStrategy(market.symbol)
            for candle in bars:
                if candle.timestamp + MS_4H <= now_ms:
                    engine.on_4h_close(candle)
            atr = engine._atr4_value
            if atr is None or atr <= 0:
                continue
            price = market.last_price
            if price is None or price <= 0:
                closed = [c for c in bars if c.timestamp + MS_4H <= now_ms]
                if not closed:
                    continue
                price = closed[-1].close
            candidates = []
            for ob in engine.order_blocks:
                if not ob.active or ob.used or ob.score < min_ob_score:
                    continue
                if ob.bottom <= price <= ob.top:
                    distance_atr = 0.0
                else:
                    distance_atr = min(abs(price - ob.top), abs(price - ob.bottom)) / atr
                if distance_atr <= RADAR_DISTANCE_ATR:
                    candidates.append((distance_atr, ob))
            if not candidates:
                continue
            distance_atr, nearest = min(candidates, key=lambda item: item[0])
            snapshot[market.symbol] = {
                "symbol": market.symbol,
                "side": "BUY" if nearest.direction > 0 else "SELL",
                "price": float(price),
                "top": float(nearest.top),
                "bottom": float(nearest.bottom),
                "distance_atr": float(distance_atr),
                "score": float(nearest.score),
                "origin_time": int(nearest.origin_time),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception:
            log.exception("Order Block radar scan failed for %s", requested)
    return snapshot


async def run_order_block_radar(settings, market_data=None) -> None:
    """Refresh the separate watchlist every 15 minutes; never touches strategy execution."""
    owns_market_data = market_data is None
    if market_data is None:
        market_data = WeexMarketData(settings.exchange_id, settings.quote_currency)
    logger = logging.getLogger("order-block-radar")
    try:
        while True:
            try:
                symbols = list(runtime.manual_symbols)
                previous = set(runtime.radar_watchlist)
                current = await asyncio.to_thread(
                    build_radar_snapshot, market_data, symbols,
                    int(getattr(runtime.strategy_config, "min_ob_score", RADAR_MIN_OB_SCORE)),
                )
                runtime.radar_watchlist = current
                added = sorted(set(current) - previous)
                if added and settings.telegram_bot_token and settings.telegram_chat_id:
                    from telegram import Bot
                    bot = Bot(token=settings.telegram_bot_token)
                    try:
                        await bot.initialize()
                        for symbol in added:
                            item = current[symbol]
                            side = "صعودی" if item["side"] == "BUY" else "نزولی"
                            await bot.send_message(
                                chat_id=settings.telegram_chat_id,
                                text=(
                                    f"🔎 ورود به رادار اردربلاک | {symbol}\n"
                                    f"جهت OB: {side} | فاصله: {item['distance_atr']:.2f} ATR\n"
                                    f"امتیاز OB: {item['score']:.0f}/100\n"
                                    f"قیمت: {item['price']:.8g} | محدوده: {item['bottom']:.8g} تا {item['top']:.8g}\n"
                                    "این فقط هشدار نزدیک‌شدن است؛ سیگنال ورود نیست و معامله‌ای ایجاد نمی‌کند."
                                ),
                            )
                    finally:
                        await bot.shutdown()
                logger.info("OB radar refreshed: %s symbols in watchlist from %s manual symbols.",
                            len(current), len(symbols))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Order Block radar cycle failed; retrying next interval.")
            await asyncio.sleep(RADAR_INTERVAL_SECONDS)
    finally:
        if owns_market_data:
            market_data.close()
