"""Independent Upbit/Binance Kimchi-premium monitor with demo-entry callback.

This is an approximate public-data implementation, not a port of Yek Trader's
private server-side calculation. It can notify a demo-only entry handler; it
never submits exchange orders.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

import requests

log = logging.getLogger(__name__)

UPBIT_BASE = "https://api.upbit.com/v1"
BINANCE_BASE = "https://api.binance.com/api/v3"


def _base_asset(symbol: str) -> str:
    raw = str(symbol).upper().strip()
    if "/" in raw:
        raw = raw.split("/", 1)[0]
    else:
        raw = re.sub(r"[-_:]?USDT$", "", raw)
    raw = re.sub(r"[^A-Z0-9]", "", raw)
    if not raw or len(raw) > 20:
        raise ValueError(f"Unsupported symbol: {symbol}")
    return raw


def calculate_kimchi_premium(upbit_coin_krw: float, upbit_usdt_krw: float,
                             binance_coin_usdt: float) -> float:
    """Compare the coin's Upbit price to Binance after KRW/USDT normalization."""
    values = (upbit_coin_krw, upbit_usdt_krw, binance_coin_usdt)
    if any(not isinstance(x, (int, float)) or not math.isfinite(float(x)) or x <= 0 for x in values):
        raise ValueError("Prices must be positive numbers.")
    normalized_upbit_usdt = upbit_coin_krw / upbit_usdt_krw
    return (normalized_upbit_usdt / binance_coin_usdt - 1.0) * 100.0


class YekKimchiScanner:
    """Poll public Upbit/Binance prices for the Botkeep manual symbol list."""

    def __init__(self, notify: Callable[[str], None],
                 get_symbols: Callable[[], list[str]],
                 interval_seconds: int = 30,
                 session: Any = None,
                 on_signal: Callable[[dict[str, Any]], Any] | None = None):
        self.notify = notify
        self.get_symbols = get_symbols
        self.on_signal = on_signal
        self.interval_seconds = max(15, int(interval_seconds))
        self.session = session or requests.Session()
        self._upbit_markets: set[str] = set()
        self._markets_loaded_at = 0.0
        self._last_alert_state: dict[str, str] = {}
        self.latest: dict[str, dict[str, Any]] = {}
        self.last_scan_at: str | None = None

    def _get_json(self, url: str, **kwargs):
        response = self.session.get(url, timeout=8, **kwargs)
        response.raise_for_status()
        return response.json()

    def _load_upbit_markets(self) -> set[str]:
        now = time.monotonic()
        if self._upbit_markets and now - self._markets_loaded_at < 21600:
            return self._upbit_markets
        rows = self._get_json(f"{UPBIT_BASE}/market/all", params={"isDetails": "false"})
        self._upbit_markets = {
            str(row.get("market")) for row in rows
            if str(row.get("market", "")).startswith("KRW-")
        }
        self._markets_loaded_at = now
        return self._upbit_markets

    def scan_once(self) -> list[dict[str, Any]]:
        requested = list(dict.fromkeys(self.get_symbols() or []))
        if not requested:
            self.latest = {}
            self.last_scan_at = datetime.now(timezone.utc).isoformat()
            return []

        bases = []
        for symbol in requested:
            try:
                base = _base_asset(symbol)
            except ValueError:
                continue
            if base not in bases and base != "USDT":
                bases.append(base)
        markets = self._load_upbit_markets()
        valid = [base for base in bases if f"KRW-{base}" in markets]
        if not valid:
            raise RuntimeError("None of the selected symbols has a KRW market on Upbit.")

        # Prefer a direct KRW-USDT quote. If unavailable, derive KRW per USDT
        # from Upbit's BTC cross markets: (KRW per BTC) / (USDT per BTC).
        if "KRW-USDT" in markets:
            conversion_markets = ["KRW-USDT"]
            conversion_mode = "direct"
        elif {"KRW-BTC", "USDT-BTC"}.issubset(markets):
            conversion_markets = ["KRW-BTC", "USDT-BTC"]
            conversion_mode = "btc_cross"
        else:
            raise RuntimeError("Upbit has no supported USDT/KRW conversion route.")

        # Both endpoints accept batches; avoid one request per coin.
        upbit_markets = conversion_markets + [f"KRW-{base}" for base in valid]
        upbit_rows = self._get_json(
            f"{UPBIT_BASE}/ticker", params={"markets": ",".join(upbit_markets)}
        )
        upbit = {row["market"]: float(row["trade_price"]) for row in upbit_rows
                 if row.get("market") and row.get("trade_price")}
        if conversion_mode == "direct":
            fx = upbit.get("KRW-USDT")
        else:
            krw_per_btc = upbit.get("KRW-BTC")
            usdt_per_btc = upbit.get("USDT-BTC")
            fx = krw_per_btc / usdt_per_btc if krw_per_btc and usdt_per_btc else None
        if not fx or not math.isfinite(float(fx)) or fx <= 0:
            raise RuntimeError("Upbit USDT/KRW conversion quote is missing.")

        binance_symbols = [f"{base}USDT" for base in valid]
        binance_rows = self._get_json(
            f"{BINANCE_BASE}/ticker/price",
            params={"symbols": json.dumps(binance_symbols, separators=(",", ":"))},
        )
        binance = {row["symbol"]: float(row["price"]) for row in binance_rows
                   if row.get("symbol") and row.get("price")}

        observations = []
        for base in valid:
            upbit_price = upbit.get(f"KRW-{base}")
            binance_price = binance.get(f"{base}USDT")
            if (not upbit_price or not binance_price
                    or not math.isfinite(float(upbit_price))
                    or not math.isfinite(float(binance_price))):
                continue
            gap = calculate_kimchi_premium(upbit_price, fx, binance_price)
            # No upper cap: every absolute premium >= 3% remains eligible.
            state = ("UPBIT_PREMIUM" if gap >= 3.0 else
                     "BINANCE_PREMIUM" if gap <= -3.0 else "NORMAL")
            item = {
                "symbol": f"{base}/USDT",
                "gap_pct": gap,
                "upbit_krw": upbit_price,
                "binance_usdt": binance_price,
                "usdt_krw": fx,
                "state": state,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            observations.append(item)
            self.latest[base] = item

            previous = self._last_alert_state.get(base)
            if state in {"UPBIT_PREMIUM", "BINANCE_PREMIUM"}:
                if state != previous:
                    self.notify(self._format_alert(item))
                # Retry a rejected demo entry on the next poll; the position
                # handler persists a daily idempotency key and prevents duplicates.
                if self.on_signal is not None:
                    try:
                        self.on_signal(item)
                    except Exception:
                        log.exception("Kimchi demo-entry callback failed for %s.", item["symbol"])
            if state == "NORMAL":
                self._last_alert_state.pop(base, None)
            else:
                self._last_alert_state[base] = state

        self.last_scan_at = datetime.now(timezone.utc).isoformat()
        return observations

    @staticmethod
    def _format_alert(item: dict[str, Any]) -> str:
        gap = float(item["gap_pct"])
        if item["state"] == "UPBIT_PREMIUM":
            meaning = "آپ‌بیت گران‌تر است؛ خرید ارزان‌تر در بایننس و فروش گران‌تر در آپ‌بیت از نظر اختلاف قیمت مطرح می‌شود."
        elif item["state"] == "BINANCE_PREMIUM":
            meaning = "بایننس گران‌تر است؛ خرید ارزان‌تر در آپ‌بیت و فروش گران‌تر در بایننس از نظر اختلاف قیمت مطرح می‌شود."
        else:
            meaning = "اختلاف کمتر از آستانه ۳٪ است؛ فعلاً ورود دمو نداریم."
        direction = "SHORT دمو" if gap >= 3.0 else "LONG دمو" if gap <= -3.0 else "بدون ورود"
        return (
            f"🌏 هشدار شکاف قیمت | موتور Yek Trader (نسخه تقریبی)\n"
            f"نماد: {item['symbol']}\n"
            f"اختلاف نرمال‌شده: {gap:+.2f}%\n"
            f"آپ‌بیت: {item['upbit_krw']:,.0f} KRW\n"
            f"بایننس: {item['binance_usdt']:g} USDT\n"
            f"نرخ تبدیل آپ‌بیت: {item['usdt_krw']:,.0f} KRW/USDT\n"
            f"جهت پیشنهادی موتور یک‌طرفه: {direction}\n"
            f"{meaning}\n"
            "معامله احتمالی فقط در دفتر دمو WEEX و پس از اعتبارسنجی قیمت و محاسبه استاپ ساختاری انجام می‌شود؛ "
            "هیچ سفارش واقعی به صرافی ارسال نمی‌شود. کارمزد و لغزش می‌توانند نتیجه را تغییر دهند."
        )

    def run_forever(self) -> None:
        log.info("Yek Kimchi approximate alert engine started; public data only.")
        while True:
            try:
                self.scan_once()
            except Exception:
                log.exception("Yek Kimchi scan failed; will retry next cycle.")
            time.sleep(self.interval_seconds)
