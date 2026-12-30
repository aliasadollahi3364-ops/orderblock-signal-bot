"""WEEX demo trading bot application entrypoint."""
from __future__ import annotations

import asyncio
import os
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import uvicorn
from telegram import Bot

from app.api import app
from app.charting import make_signal_chart
from app.config import Settings
from app.demo import DemoAccount
from app.fx_rate import (
    format_price, format_toman_price, format_usdt_price, rate_source_line,
    format_signal_messages, usd_rate,
)
from app.gold_market import NerkhAraClient, POLL_SECONDS, estimate_bubble_toman, format_toman
from app.market_data import WeexMarketData
from app.market_context import MarketContextState, fetch_crypto_news, fetch_dxy_snapshot
from app.scanner import AutomaticScanner, open_demo_from_signal
from app.runtime import runtime
from app.storage import SQLiteStore
from app.strategy_pine_v6 import EarlyWarning, StrategyConfig
from app.telegram_bot import build_telegram_application

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("orderblock-signal-bot")


async def run_telegram(token: str, chat_id: str, enable_gold_price_report: bool = True) -> None:
    if not token or not chat_id:
        logger.warning("Telegram disabled: configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")
        await asyncio.Event().wait()
        return
    delay = 2
    while True:
        application = build_telegram_application(token, chat_id, enable_gold_price_report)
        try:
            await application.initialize()
            await application.start()
            if application.updater is None:
                raise RuntimeError("Telegram updater unavailable.")
            await application.updater.start_polling()
            logger.info("Telegram polling started successfully.")
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram startup/polling failed; retrying in %s seconds.", delay)
        finally:
            try:
                if application.updater is not None and application.updater.running:
                    await application.updater.stop()
            except Exception:
                logger.exception("Telegram updater cleanup failed.")
            try:
                if application.running:
                    await application.stop()
            except Exception:
                logger.exception("Telegram application cleanup failed.")
            try:
                await application.shutdown()
            except Exception:
                logger.exception("Telegram shutdown cleanup failed.")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


async def _send_crypto_telegram_with_retry(token: str, chat_id: str, method: str, **kwargs) -> None:
    """Send one crypto notification, reconnecting after Telegram/network failures."""
    delay = 5
    while True:
        bot = Bot(token=token)
        try:
            await bot.initialize()
            sender = getattr(bot, method)
            await sender(chat_id=chat_id, **kwargs)
            await bot.shutdown()
            return
        except asyncio.CancelledError:
            try:
                await bot.shutdown()
            except Exception:
                pass
            raise
        except Exception:
            logger.exception(
                "Crypto Telegram %s failed; reconnecting and retrying in %s seconds.",
                method, delay,
            )
            try:
                await bot.shutdown()
            except Exception:
                pass
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def run_crypto_scanner(settings: Settings) -> None:
    """Run the supplied Pine strategy on manually selected WEEX symbols, demo-only."""
    market_data = WeexMarketData(settings.exchange_id, settings.quote_currency)
    runtime.market_symbol_resolver = market_data
    loop = asyncio.get_running_loop()
    telegram_enabled = bool(settings.telegram_bot_token and settings.telegram_chat_id)

    def notify(message: str) -> None:
        if not telegram_enabled:
            return
        future = asyncio.run_coroutine_threadsafe(
            _send_crypto_telegram_with_retry(
                settings.telegram_bot_token, settings.telegram_chat_id,
                "send_message", text=message,
            ), loop
        )
        def report_error(done):
            try:
                done.result()
            except Exception:
                logger.exception("Crypto Telegram notification failed.")
        future.add_done_callback(report_error)

    def notify_unified_signal(signal: dict) -> None:
        if not telegram_enabled:
            return
        rate = usd_rate.get_rate()  # One fresh Nobitex quote for every price in this signal.
        status = ("ثبت در حساب دمو انجام شد؛ معاملات واقعی خاموش"
                  if signal.get("demo_registered") else
                  "معامله دمو ثبت نشد؛ معاملات واقعی خاموش")
        ob_score = signal.get("ob_score")
        ob_score_line = (f"امتیاز کیفیت اردربلاک H1: {float(ob_score):.0f}/100\n"
                         if isinstance(ob_score, (int, float)) else "")
        stop_basis = "لبه اردربلاک H1" if signal.get("stop_basis") == "H1_OB" else "سقف/کف تأییدشده"
        stop_line = f"مبنای استاپ: {stop_basis}\n"
        extra = (f"روش: {signal.get('source', 'TT_IFVG')} | تایم‌فریم: {signal.get('timeframe', '15m')}\n"
                 + stop_line
                 + ob_score_line
                 + f"زمان: {signal.get('time', 'نامشخص')}\n{status}")
        usd_message, toman_message = format_signal_messages(
            signal["symbol"], signal["side"], signal["entry"], signal["stop"],
            signal["tp1"], signal["tp2"], signal["tp3"], rate, extra,
        )
        notify(usd_message)
        if toman_message is not None:
            notify(toman_message)
        else:
            notify("⚠️ نرخ معتبر USDT/IRT از نوبیتکس دریافت نشد؛ پیام تومانی این سیگنال ارسال نشد.")

    def market_context_summary() -> str:
        """A single Persian informational line, included only in signal notifications."""
        parts = []
        if runtime.crypto_news:
            item = runtime.crypto_news[0]
            sentiment = item.get("sentiment", "خنثی")
            impact = item.get("impact", "معمولی")
            parts.append(f"خبرهای اخیر: جهت {sentiment} | اهمیت {impact}")
        dxy = (runtime.market_context or {}).get("dxy", {})
        if dxy.get("status") == "ok":
            trend = dxy.get("trend_4h", "نامشخص")
            daily = dxy.get("daily_change_pct")
            daily_text = f" | تغییر روزانه {daily:+.2f}٪" if isinstance(daily, (int, float)) else ""
            source_note = " | منبع جایگزین شخص ثالث" if "third-party" in str(dxy.get("source", "")) else ""
            parts.append(f"شاخص دلار: روند ۴ساعته {trend}{daily_text}{source_note}")
        elif dxy.get("status") == "stale":
            age = dxy.get("stale_age_minutes")
            age_text = f"؛ حدود {age} دقیقه از آخرین دریافت گذشته" if isinstance(age, (int, float)) else ""
            parts.append(f"شاخص دلار: آخرین داده موجود قدیمی است{age_text}؛ جهت فعلی تأیید نشده")
        else:
            parts.append("شاخص دلار: داده در دسترس نیست")
        return "🗞 وضعیت خبر و بازار: " + " | ".join(parts or ["هنوز داده خبری دریافت نشده"]) + "؛ صرفاً اطلاع‌رسانی و بدون اثر بر سیگنال یا حد سود و ضرر."

    if os.getenv("BOTKEEP_SP2L_ENGINE", "false").lower() == "true":
        from app.sp2l_scanner import SP2LScanner

        # Retire unfilled legacy Botkeep limits without changing the demo ledger
        # or any saved manual symbols. HOKAS has a separate launcher/database.
        migration_time = int(datetime.now(timezone.utc).timestamp() * 1000)
        cancelled = []
        for symbol in list(runtime.pending_limits.setups):
            cancelled.extend(runtime.pending_limits.cancel(
                symbol, migration_time,
                "موتور قبلی Botkeep با SP2L جایگزین شد؛ سفارش لیمیت قدیمی لغو شد",
            ))
        if cancelled:
            runtime.persist_pending_limits()
            for item in cancelled:
                notify(
                    f"⚪ سفارش لیمیت قدیمی لغو شد | {item.symbol}\\n"
                    f"شماره: {item.leg_number} | قیمت: {item.price:g}\\n"
                    "حساب دمو و تاریخچه حفظ شدند؛ معاملات واقعی خاموش."
                )

        def notify_sp2l_signal(signal: dict) -> None:
            direction = "خرید" if signal["side"] == "BUY" else "فروش"
            demo_status = ("معامله در حساب دمو باز شد" if signal.get("demo_registered")
                           else "معامله دمو باز نشد: " + str(signal.get("reason", "محدودیت حساب")))
            common = (
                f"📣 سیگنال SP2L | {signal['symbol']}\n"
                f"جهت: {direction} ({signal['side']})\n"
                f"تایم‌فریم تأیید: 15m | اسپایک مبنا: {signal['timeframe']}\n"
                f"ورود: {format_usdt_price(signal['entry'])}\n"
                f"حد ضرر: {format_usdt_price(signal['stop'])}\n"
                f"هدف واحد (1R): {format_usdt_price(signal['target'])}\n"
                f"ریسک برنامه‌ریزی‌شده: 1٪ از موجودی حساب\n"
                f"زمان: {signal.get('time', 'نامشخص')}\n"
                f"{demo_status}\nحساب دمو؛ معاملات واقعی خاموش."
            )
            notify(common)
            rate = usd_rate.get_rate()
            if rate is not None:
                notify(
                    f"📣 سیگنال SP2L | {signal['symbol']}\n"
                    f"جهت: {direction} ({signal['side']})\n"
                    f"ورود: {format_toman_price(signal['entry'])}\n"
                    f"حد ضرر: {format_toman_price(signal['stop'])}\n"
                    f"هدف واحد (1R): {format_toman_price(signal['target'])}\n"
                    f"تایم‌فریم: 15m | اسپایک: {signal['timeframe']}\n"
                    f"{demo_status}\n{rate_source_line()}\nحساب دمو؛ معاملات واقعی خاموش."
                )
            else:
                notify("⚠️ نرخ معتبر نوبیتکس دریافت نشد؛ پیام تومانی SP2L ارسال نشد.")

        def notify_sp2l_event(event: dict) -> None:
            if event.get("type") != "POSITION_CLOSED":
                return
            exit_type = str(event.get("exit_type", ""))
            tp_total = sum(
                1 for item in runtime.closed_trade_events
                if item.get("method") == "SP2L" and item.get("type") == "POSITION_CLOSED"
                and item.get("exit_type") == "TP"
            )
            sl_total = sum(
                1 for item in runtime.closed_trade_events
                if item.get("method") == "SP2L" and item.get("type") == "POSITION_CLOSED"
                and item.get("exit_type") == "STOP"
            )
            result = "🎯 تیپی فعال شد" if exit_type == "TP" else "🛑 استاپ فعال شد"
            notify(
                f"📊 معامله SP2L بسته شد | {event.get('symbol', '')}\n"
                f"نتیجه: {result}\n"
                f"ورود: {format_price(float(event.get('entry', 0)))}\n"
                f"خروج: {format_price(float(event.get('price', 0)))}\n"
                f"سود/زیان: {float(event.get('realized_pnl', 0)):+.4f} USDT\n"
                f"گزارش کل SP2L: {tp_total} تیپی | {sl_total} استاپ\n"
                "حساب دمو؛ معاملات واقعی خاموش."
            )

        scanner = SP2LScanner(
            market_data=market_data,
            notify_signal=notify_sp2l_signal,
            notify_event=notify_sp2l_event,
        )
        logger.info("SP2L HTF Spike (1H-4H) -> 15m Entry scanner started; manual symbols only; demo-only.")
        try:
            await asyncio.to_thread(scanner.run_forever, settings.scan_interval_seconds)
        finally:
            market_data.close()
        return

    if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true":
        from app.smart_many_ifvg_scanner import IFVGH1OBScanner

        # Cancel obsolete unfilled OB/limit setups; preserve the demo balance,
        # open positions, trade history, selected symbols and Telegram settings.
        migration_time = int(datetime.now(timezone.utc).timestamp() * 1000)
        cancelled = []
        for symbol in list(runtime.pending_limits.setups):
            cancelled.extend(runtime.pending_limits.cancel(
                symbol, migration_time,
                "موتور قبلی Botkeep غیرفعال شد؛ سفارش لیمیت قدیمی لغو شد",
            ))
        if cancelled:
            runtime.persist_pending_limits()
            for item in cancelled:
                notify(
                    f"⚪ سفارش لیمیت قدیمی لغو شد | {item.symbol}\n"
                    f"شماره: {item.leg_number} | قیمت: {item.price:g}\n"
                    "معامله‌های باز و حساب دمو حفظ شدند؛ معاملات واقعی خاموش."
                )

        scanner = IFVGH1OBScanner(
            market_data=market_data,
            timeframe=settings.timeframe_entry,
            notify=notify,
            notify_signal=notify_unified_signal,
        )
        logger.info(
            "IFVG Sniper + Valid H1 Order Block scanner started on %s; manual symbols only; demo-only.",
            settings.timeframe_entry,
        )
        async def run_yek_kimchi_engine() -> None:
            from app.yek_kimchi_scanner import YekKimchiScanner

            yek_scanner = YekKimchiScanner(
                notify=notify,
                get_symbols=lambda: list(runtime.manual_symbols),
                interval_seconds=int(os.getenv("BOTKEEP_YEK_KIMCHI_INTERVAL_SECONDS", "30")),
            )
            logger.info("Yek Kimchi approximate alert engine configured; enabled=%s.", runtime.yek_kimchi_enabled)
            while True:
                if runtime.yek_kimchi_enabled:
                    try:
                        observations = await asyncio.to_thread(yek_scanner.scan_once)
                        runtime.yek_kimchi_latest = {
                            str(item["symbol"]).split("/", 1)[0]: item for item in observations
                        }
                        runtime.yek_kimchi_last_scan_at = yek_scanner.last_scan_at
                    except Exception:
                        logger.exception("Yek Kimchi scan failed; will retry next cycle.")
                await asyncio.sleep(yek_scanner.interval_seconds)

        tasks = [asyncio.to_thread(scanner.run_forever, settings.scan_interval_seconds)]
        if os.getenv("BOTKEEP_YEK_KIMCHI_ENGINE", "false").lower() == "true":
            tasks.append(run_yek_kimchi_engine())
        try:
            await asyncio.gather(*tasks)
        finally:
            market_data.close()
        return


    async def send_signal_photo(signal, position=None) -> None:
        if not telegram_enabled:
            return
        try:
            rows = await asyncio.to_thread(market_data.fetch_ohlcv, signal.symbol, settings.timeframe_entry, 80)
            entry = position.entry if position is not None else signal.entry
            stop = position.stop if position is not None else signal.stop
            direction = 1 if signal.side == "BUY" else -1
            risk_distance = abs(entry - stop)
            first_r = 1.0 if signal.risk_reward >= 2.0 else signal.risk_reward / 3.0
            second_r = 2.0 if signal.risk_reward >= 2.0 else signal.risk_reward * 2.0 / 3.0
            tp1 = position.tp1 if position is not None else entry + direction * risk_distance * first_r
            tp2 = position.tp2 if position is not None else entry + direction * risk_distance * second_r
            tp3 = position.tp3 if position is not None else entry + direction * risk_distance * signal.risk_reward
            chart = make_signal_chart(
                rows, signal.symbol, signal.side, entry, stop, tp1, tp2, tp3,
                divergence_lines=signal.divergence_lines,
            )
            entry_time = datetime.fromtimestamp(
                (signal.timestamp + settings.timeframe_entry_ms) / 1000, timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S UTC")
            rsi_label = {
                "BULLISH": "واگرایی صعودی؛ نمایش کمکی",
                "BEARISH": "واگرایی نزولی؛ نمایش کمکی",
                "OPPOSING_BEARISH": "واگرایی نزولی خلاف جهت؛ نمایش کمکی",
                "OPPOSING_BULLISH": "واگرایی صعودی خلاف جهت؛ نمایش کمکی",
                "NONE": "واگرایی RSI مشاهده نشد",
                "DISABLED": "نمایش واگرایی خاموش",
            }.get(signal.rsi_divergence, "نامشخص")
            method_caption = {
                "ORDER_BLOCK": "OB", "TRENDLINE": "خط روند",
            }.get(signal.method, signal.method)
            caption = (
                f"📣 سیگنال استراتژی | {signal.symbol}\n"
                f"جهت: {signal.side} | روش: {method_caption}\n"
                f"تأیید کمکی RSI: {rsi_label}"
                + (f" | RSI: {signal.rsi_value:.1f}" if signal.rsi_value is not None else "")
                + "\n"
                f"ورود: {format_usdt_price(entry)}\nحد ضرر: {format_usdt_price(stop)}\n"
                f"TP1: {format_usdt_price(tp1)}\nTP2: {format_usdt_price(tp2)}\nTP3: {format_usdt_price(tp3)}\n"
                + market_context_summary() + "\n"
                + (f"امتیاز اعتبار OB: {signal.ob_score:g}/100\n" if signal.ob_score is not None else "")
                + f"زمان سیگنال: {entry_time}\n"
                + ("ثبت در حساب دمو انجام شد." if position is not None else
                   "سیگنال ارسال شد؛ ثبت معامله دمو به دلیل محدودیت حساب انجام نشد.")
                + "\nفقط حساب دمو؛ معاملات واقعی خاموش."
            )
            await _send_crypto_telegram_with_retry(
                settings.telegram_bot_token, settings.telegram_chat_id,
                "send_photo", photo=chart, caption=caption,
            )
        except Exception:
            logger.exception("Could not create/send signal chart for %s", signal.symbol)

    def on_early_warning(warning: EarlyWarning) -> None:
        # Only notify after a confirmed entry-timeframe trendline retest has actually touched
        # an active, direction-aligned order block and confirmed the direction.
        if warning.kind != "TRENDLINE_BREAK_OB_TOUCH":
            return
        entry = warning.break_price
        stop = warning.stop
        risk = abs(entry - stop)
        direction = 1.0 if warning.side == "BUY" else -1.0
        rr = warning.risk_reward
        first_r = 1.0 if rr >= 2.0 else rr / 3.0
        second_r = 2.0 if rr >= 2.0 else rr * 2.0 / 3.0
        tp1 = entry + direction * risk * first_r
        tp2 = entry + direction * risk * second_r
        tp3 = entry + direction * risk * rr
        confirmed_at = datetime.fromtimestamp(
            (warning.timestamp + settings.timeframe_entry_ms) / 1000, timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S UTC")
        rsi_label = {
            "BULLISH": "واگرایی صعودی",
            "BEARISH": "واگرایی نزولی",
            "OPPOSING_BEARISH": "واگرایی نزولی خلاف جهت",
            "OPPOSING_BULLISH": "واگرایی صعودی خلاف جهت",
            "NONE": "واگرایی معتبر مشاهده نشد",
            "DISABLED": "نمایش واگرایی خاموش",
        }.get(warning.rsi_divergence, "نامشخص")
        notify(
            f"🚨 هشدار شکست خط روند + برخورد به اردربلاک | {warning.symbol}\n"
            f"جهت: {warning.side} | تایم‌فریم: {settings.timeframe_entry}\n"
            f"وضعیت اردربلاک: برخورد واقعی کندل تأییدشده به محدوده اردربلاک هم‌جهت\n"
            f"تأیید کمکی RSI: {rsi_label}"
            + (f" | RSI: {warning.rsi_value:.1f}" if warning.rsi_value is not None else "")
            + "\n"
            f"ورود پیشنهادی: {format_price(entry)}\n"
            f"حد ضرر ساختاری: {format_price(stop)}\n"
            f"TP1: {format_price(tp1)}\nTP2: {format_price(tp2)}\nTP3: {format_price(tp3)}\n"
            + (rate_source_line() + "\n" if rate_source_line() else "")
            + f"زمان تأیید: {confirmed_at}\n"
            "وضعیت: هشدار تأیید شد؛ هیچ سفارش لیمیت یا سفارش دیگری از این هشدار ثبت نمی‌شود.\n"
            "این هشدار به‌تنهایی معامله دمو باز نمی‌کند. حساب دمو | معاملات واقعی: خاموش"
        )

    def on_signal(signal) -> None:
        # Each source may own one independent same-direction demo trade per symbol.
        position = open_demo_from_signal(signal, settings.timeframe_entry_ms)
        entry = position.entry if position is not None else signal.entry
        stop = position.stop if position is not None else signal.stop
        direction = 1 if signal.side == "BUY" else -1
        risk_distance = abs(entry - stop)
        first_r = 1.0 if signal.risk_reward >= 2.0 else signal.risk_reward / 3.0
        second_r = 2.0 if signal.risk_reward >= 2.0 else signal.risk_reward * 2.0 / 3.0
        tp1 = position.tp1 if position is not None else entry + direction * risk_distance * first_r
        tp2 = position.tp2 if position is not None else entry + direction * risk_distance * second_r
        tp3 = position.tp3 if position is not None else entry + direction * risk_distance * signal.risk_reward
        method_label = {"ORDER_BLOCK": "OB", "TRENDLINE": "خط روند مستقل"}.get(signal.method, signal.method)
        notify(
            f"📣 سیگنال استراتژی {signal.side} | {signal.symbol}\n"
            f"روش: {method_label}\n"
            f"ورود: {format_toman_price(entry)}\n"
            f"حد ضرر: {format_toman_price(stop)}\n"
            f"TP1: {format_toman_price(tp1)}\nTP2: {format_toman_price(tp2)}\nTP3: {format_toman_price(tp3)}\n"
            + market_context_summary() + "\n"
            + (rate_source_line() + "\n" if rate_source_line() else "")
            + (f"امتیاز اعتبار OB: {signal.ob_score:g}/100\n" if signal.ob_score is not None else "")
            + f"زمان: {datetime.fromtimestamp((signal.timestamp + settings.timeframe_entry_ms) / 1000, timezone.utc).isoformat()}\n"
            + f"واگرایی RSI: {signal.rsi_divergence} | RSI: {signal.rsi_value}\n"
            + ("معامله مستقل در حساب دمو ثبت شد." if position is not None else
               "سیگنال صادر شد؛ معامله دمو به دلیل اشغال همان منبع سیگنال، معامله مخالف یا محدودیت موجودی/مارجین ثبت نشد.")
            + "\nفقط حساب دمو؛ بدون سفارش واقعی."
        )
        if telegram_enabled:
            asyncio.run_coroutine_threadsafe(send_signal_photo(signal, position), loop)

    def on_pending_event(event: dict) -> None:
        event_type = event.get("type", "LIMIT_UPDATE")
        leg = event.get("leg", "?")
        price = event.get("price", "")
        if event_type == "LIMIT_FILLED":
            message = (
                f"✅ سفارش لیمیت {leg} پر شد | {event.get('symbol', '')}\n"
                f"قیمت اجرا: {price}\n"
                "ورود در حساب دمو ثبت شد؛ سفارش دوم مستقل باقی می‌ماند."
            )
        else:
            message = (
                f"⚪ سفارش لیمیت {leg} لغو شد | {event.get('symbol', '')}\n"
                f"قیمت سفارش: {price}\n"
                f"علت: {event.get('reason', 'لغو/انقضا')}"
            )
        notify(message)

    # Disable any still-unfilled legacy demo limit legs from the previous version.
    # Filled/open demo positions and the trade ledger are deliberately preserved.
    migration_time = int(datetime.now(timezone.utc).timestamp() * 1000)
    cancelled_legacy_legs = []
    for symbol in list(runtime.pending_limits.setups):
        cancelled_legacy_legs.extend(runtime.pending_limits.cancel(
            symbol, migration_time,
            "قابلیت سفارش لیمیت غیرفعال شد؛ سیگنال‌های جدید ورود مستقیم دارند",
        ))
    if cancelled_legacy_legs:
        runtime.persist_pending_limits()
        for item in cancelled_legacy_legs:
            on_pending_event({
                "symbol": item.symbol, "side": item.side,
                "type": "LIMIT_CANCELLED", "leg": item.leg_number,
                "price": item.price,
                "reason": item.reason,
            })

    def on_trade_event(event: dict) -> None:
        event_type = event.get("type", "")
        if event_type in {"TP1", "TP2", "TP3"}:
            target_label = {
                "TP1": "حد سود اول (TP1)",
                "TP2": "حد سود دوم (TP2)",
                "TP3": "حد سود سوم (TP3)",
            }[event_type]
            pnl = float(event.get("realized_pnl", 0.0))
            notify(
                f"🎯 {target_label} فعال شد | {event.get('symbol', '')}\n"
                f"جهت: {event.get('side', '')}\n"
                f"قیمت برخورد: {format_price(float(event.get('price', 0)))}\n"
                f"ورود: {format_price(float(event.get('entry', 0)))}\n"
                + (rate_source_line() + "\\n" if rate_source_line() else "")
                + f"سود/زیان تحقق‌یافته تا این مرحله: {pnl:+.4f} USDT\n"
                + (
                    "۳۳٪ حجم بسته شد؛ حد ضرر به نقطه ورود منتقل شد."
                    if event_type == "TP1" else
                    "۳۳٪ دیگر حجم بسته شد؛ حد ضرر به TP1 منتقل شد."
                    if event_type == "TP2" else
                    "باقی‌مانده پوزیشن بسته شد."
                )
                + "\nمعاملات واقعی: خاموش"
            )
            return
        pnl = float(event.get("realized_pnl", 0.0))
        outcome = "سودده 🟢" if pnl > 1e-9 else "ضررده 🔴" if pnl < -1e-9 else "سربه‌سر ⚪"
        closed = [e for e in runtime.closed_trade_events if e.get("type") == "POSITION_CLOSED"]
        pnls = [float(e.get("realized_pnl", 0)) for e in closed]
        wins = sum(1 for value in pnls if value > 1e-9)
        losses = sum(1 for value in pnls if value < -1e-9)
        breakeven = len(pnls) - wins - losses
        gross_profit = sum(value for value in pnls if value > 0)
        gross_loss = sum(value for value in pnls if value < 0)
        win_rate = wins / len(pnls) * 100 if pnls else 0.0
        notify(
            f"📊 پوزیشن بسته شد | استراتژی اصلی\n"
            f"نماد: {event.get('symbol', '')} | جهت: {event.get('side', '')}\n"
            f"نتیجه: {outcome}\nورود: {format_price(float(event.get('entry', 0)))}\nخروج: {format_price(float(event.get('price', 0)))}\n"
            + (rate_source_line() + "\n" if rate_source_line() else "")
            + f"نوع خروج: {event.get('exit_type', 'CLOSED')}\n"
            f"سود/زیان این معامله: {pnl:+.4f} USDT\n"
            f"موجودی فعلی: {float(runtime.account.balance or 0):.2f} USDT\n"
            f"آمار کل: {len(pnls)} بسته | {wins} سود | {losses} ضرر | {breakeven} سربه‌سر\n"
            f"درصد برد: {win_rate:.1f}% | مجموع سود: {gross_profit:+.4f} | مجموع ضرر: {gross_loss:+.4f} USDT\n"
            f"سود/زیان خالص کل: {sum(pnls):+.4f} USDT\n"
            "معاملات واقعی: خاموش"
        )

    scanner = AutomaticScanner(
        market_data=market_data,
        strategy_config=runtime.strategy_config,
        universe_limit=settings.scanner_universe_limit,
        candidate_limit=settings.scanner_candidate_limit,
        on_signal=on_signal,
        on_early_warning=on_early_warning,
        on_trade_event=on_trade_event,
        on_pending_event=on_pending_event,
        entry_timeframe=settings.timeframe_entry,
    )
    logger.info("Pine strategy scanner started on %s; manual symbols only; demo-only.", settings.timeframe_entry)
    try:
        await asyncio.to_thread(scanner.run_forever, settings.scan_interval_seconds)
    finally:
        market_data.close()


async def run_market_context(settings: Settings) -> None:
    """Poll public crypto RSS headlines and DXY independently of the strategy scanner."""
    state = MarketContextState()
    runtime.market_context = {"dxy": state.dxy, "last_news_check": None}
    telegram_enabled = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    next_news = 0.0
    next_dxy = 0.0
    logger.info(
        "Crypto market context started; news=%s (%ss), DXY=%s (%ss); informational only.",
        settings.enable_crypto_news, settings.news_poll_seconds,
        settings.enable_dxy, settings.dxy_poll_seconds,
    )
    while True:
        now = asyncio.get_running_loop().time()
        if settings.enable_dxy and now >= next_dxy:
            try:
                snapshot = await asyncio.to_thread(fetch_dxy_snapshot)
                state.update_dxy(snapshot)
                runtime.market_context = {
                    "dxy": state.dxy,
                    "last_news_check": state.last_news_check,
                }
                current_trend = snapshot.get("trend_4h") if snapshot.get("status") == "ok" else None
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("DXY update cycle failed.")
            next_dxy = now + settings.dxy_poll_seconds
        if settings.enable_crypto_news and now >= next_news:
            try:
                items = await asyncio.to_thread(fetch_crypto_news)
                fresh = state.update_news(items)
                state.last_news_check = now
                runtime.crypto_news = state.news
                runtime.market_context = {
                    "dxy": state.dxy,
                    "last_news_check": datetime.now(timezone.utc).isoformat(),
                }
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Crypto news update cycle failed.")
            next_news = now + settings.news_poll_seconds
        await asyncio.sleep(20)


async def run_gold_price_report(settings: Settings) -> None:
    """Send display-only 18K gold price and ex-bubble estimate; never generate trades."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        logger.warning("18K gold price report disabled: Telegram credentials are not configured.")
        await asyncio.Event().wait()
        return

    client = NerkhAraClient()
    bot = Bot(token=settings.telegram_bot_token)
    delay = 5
    while True:
        try:
            await bot.initialize()
            break
        except Exception:
            logger.exception("Gold price Telegram client initialization failed; retrying in %s seconds.", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    next_report_at = None
    logger.info("18K gold price/bubble report started; polling every %s seconds.", POLL_SECONDS)
    try:
        while True:
            try:
                market = await asyncio.to_thread(client.fetch)
                now = datetime.now(timezone.utc)
                if next_report_at is None or now >= next_report_at:
                    bubble_toman = estimate_bubble_toman(market)

                    lines = [
                        "🥇 گزارش قیمت طلای ۱۸ عیار",
                        f"قیمت هر گرم: {format_toman(market.price_toman)}",
                        f"مبلغ حباب: {format_toman(bubble_toman) if bubble_toman is not None else 'داده در دسترس نیست'}",
                        f"قیمت بدون حباب: {format_toman(market.price_toman - bubble_toman) if bubble_toman is not None else 'داده در دسترس نیست'}",
                        f"دلار آزاد: {format_toman(market.usd_toman) if market.usd_toman else 'در دسترس نیست'}",
                        f"انس جهانی: {market.ounce_usd:,.2f} دلار" if market.ounce_usd else "انس جهانی: در دسترس نیست",
                        f"زمان آخرین به‌روزرسانی: {market.updated_at.strftime('%Y-%m-%d %H:%M UTC')}",
                        "منبع: NerkhAra",
                        "این بخش فقط قیمت و حباب را گزارش می‌کند؛ سیگنال یا معامله طلا ندارد.",
                    ]
                    await bot.send_message(
                        chat_id=settings.telegram_chat_id,
                        text="\n".join(lines),
                        disable_web_page_preview=True,
                    )
                    next_report_at = now + timedelta(hours=2)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("18K gold price report failed; will retry next cycle.")
            await asyncio.sleep(POLL_SECONDS)
    finally:
        await bot.shutdown()


async def main() -> None:
    settings = Settings()
    settings.assert_demo_only()
    store = SQLiteStore(settings.database_path)
    runtime.account, runtime.closed_trade_events = store.load_state(DemoAccount(
        initial_balance=settings.demo_initial_balance,
        margin_per_trade=settings.demo_margin_per_trade,
        leverage=settings.demo_leverage,
    ))
    runtime.storage = store
    runtime.ifvg_settings = store.load_ifvg_settings(runtime.ifvg_settings)
    store.save_ifvg_settings(runtime.ifvg_settings)
    runtime.yek_kimchi_enabled = store.load_yek_kimchi_enabled(
        os.getenv("BOTKEEP_YEK_KIMCHI_ENGINE", "false").lower() == "true"
    )
    runtime.pending_limits = store.load_pending_setups()
    # Keep the user's manually selected symbols and the existing demo ledger.
    runtime.manual_symbols = store.load_manual_symbols()
    runtime.selected_symbols = []
    runtime.signal_count = 0
    runtime.scanner_state = "WAITING_FOR_MANUAL_SYMBOLS"
    # Restore the user's saved Telegram strategy settings; fall back to Pine defaults only on first setup.
    runtime.strategy_config = replace(store.load_strategy_config(), enable_rsi_divergence=True)
    store.save_strategy_config(runtime.strategy_config)
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, log_level="info"))
    background_tasks = [
        server.serve(),
        run_telegram(settings.telegram_bot_token, settings.telegram_chat_id, settings.enable_gold_price_report),
        run_crypto_scanner(settings),
        run_market_context(settings),
    ]
    if settings.enable_gold_price_report:
        background_tasks.append(run_gold_price_report(settings))
    else:
        logger.info("18K gold price/bubble report disabled by configuration.")
    await asyncio.gather(*background_tasks)


if __name__ == "__main__":
    asyncio.run(main())
