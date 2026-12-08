"""WEEX demo trading bot application entrypoint."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import uvicorn
from telegram import Bot

from app.api import app
from app.charting import make_signal_chart
from app.config import Settings
from app.demo import DemoAccount
from app.fx_rate import format_price, rate_source_line
from app.gold_signals import GoldSignalEngine, POLL_SECONDS, format_gold_signal, format_toman
from app.market_data import WeexMarketData
from app.scanner import AutomaticScanner, open_demo_from_signal
from app.runtime import runtime
from app.storage import SQLiteStore
from app.strategy_pine_v6 import EarlyWarning, StrategyConfig
from app.telegram_bot import build_telegram_application

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("orderblock-signal-bot")


async def run_telegram(token: str, chat_id: str) -> None:
    if not token or not chat_id:
        logger.warning("Telegram disabled: configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")
        await asyncio.Event().wait()
        return
    delay = 2
    while True:
        application = build_telegram_application(token, chat_id)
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

    async def send_signal_photo(signal, position=None) -> None:
        if not telegram_enabled:
            return
        try:
            rows = await asyncio.to_thread(market_data.fetch_ohlcv, signal.symbol, "15m", 80)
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
                (signal.timestamp + 15 * 60 * 1000) / 1000, timezone.utc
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
                "ORDER_BLOCK": "OB", "ORDER_BLOCK_SWEEP": "OB + SWEEP",
                "TRENDLINE": "خط روند", "RSI_BOLLINGER": "RSI + بولینگر",
            }.get(signal.method, signal.method)
            caption = (
                f"📣 سیگنال استراتژی | {signal.symbol}\n"
                f"جهت: {signal.side} | روش: {method_caption}\n"
                f"واگرایی RSI: {rsi_label}"
                + (f" | RSI: {signal.rsi_value:.1f}" if signal.rsi_value is not None else "")
                + "\n"
                f"ورود: {format_price(entry)}\nحد ضرر: {format_price(stop)}\n"
                f"TP1: {format_price(tp1)}\nTP2: {format_price(tp2)}\nTP3: {format_price(tp3)}\n"
                + (rate_source_line() + "\n" if rate_source_line() else "")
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
        # Only notify after a 15m trendline retest candle has actually touched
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
            (warning.timestamp + 15 * 60 * 1000) / 1000, timezone.utc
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
            f"جهت: {warning.side} | تایم‌فریم: ۱۵ دقیقه\n"
            f"وضعیت اردربلاک: برخورد واقعی کندل تأییدشده به محدوده اردربلاک هم‌جهت\n"
            f"واگرایی RSI: {rsi_label}"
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
        position = open_demo_from_signal(signal)
        entry = position.entry if position is not None else signal.entry
        stop = position.stop if position is not None else signal.stop
        direction = 1 if signal.side == "BUY" else -1
        risk_distance = abs(entry - stop)
        first_r = 1.0 if signal.risk_reward >= 2.0 else signal.risk_reward / 3.0
        second_r = 2.0 if signal.risk_reward >= 2.0 else signal.risk_reward * 2.0 / 3.0
        tp1 = position.tp1 if position is not None else entry + direction * risk_distance * first_r
        tp2 = position.tp2 if position is not None else entry + direction * risk_distance * second_r
        tp3 = position.tp3 if position is not None else entry + direction * risk_distance * signal.risk_reward
        method_label = {"ORDER_BLOCK": "OB", "ORDER_BLOCK_SWEEP": "OB + SWEEP", "TRENDLINE": "خط روند مستقل", "RSI_BOLLINGER": "RSI + بولینگر"}.get(signal.method, signal.method)
        notify(
            f"📣 سیگنال استراتژی {signal.side} | {signal.symbol}\n"
            f"روش: {method_label}\n"
            f"ورود: {format_price(entry)}\n"
            f"حد ضرر: {format_price(stop)}\n"
            f"TP1: {format_price(tp1)}\nTP2: {format_price(tp2)}\nTP3: {format_price(tp3)}\n"
            + (rate_source_line() + "\n" if rate_source_line() else "")
            + (f"امتیاز اعتبار OB: {signal.ob_score:g}/100\n" if signal.ob_score is not None else "")
            + f"زمان: {datetime.fromtimestamp((signal.timestamp + 15 * 60 * 1000) / 1000, timezone.utc).isoformat()}\n"
            + f"واگرایی RSI: {signal.rsi_divergence} | RSI: {signal.rsi_value}\n"
            + ("معامله مستقل در حساب دمو ثبت شد." if position is not None else
               "سیگنال صادر شد؛ معامله دمو به دلیل اشغال همان منبع سیگنال، معامله مخالف یا محدودیت موجودی/مارجین ثبت نشد.")
            + "\nفقط حساب دمو؛ بدون سفارش واقعی."
        )
        if bot is not None:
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
                + (rate_source_line() + "\\\n" if rate_source_line() else "")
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
    )
    logger.info("Pine strategy scanner started; manual symbols only; demo-only.")
    try:
        await asyncio.to_thread(scanner.run_forever, settings.scan_interval_seconds)
    finally:
        market_data.close()


async def run_gold_signal_scanner(settings: Settings) -> None:
    """Poll NerkhAra, build local 1h/4h gold candles, and send alerts only."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        logger.warning("Gold signal alerts disabled: Telegram credentials are not configured.")
        await asyncio.Event().wait()
        return
    bot = Bot(token=settings.telegram_bot_token)
    init_delay = 5
    while True:
        try:
            await bot.initialize()
            break
        except Exception:
            logger.exception("Gold signal Telegram client initialization failed; retrying in %s seconds.", init_delay)
            await asyncio.sleep(init_delay)
            init_delay = min(init_delay * 2, 60)
    engine = GoldSignalEngine(settings.database_path)
    logger.info("18K gold signal engine started; NerkhAra polling every %s seconds; price report every 2 hours.", POLL_SECONDS)
    next_price_report_at = None
    try:
        while True:
            try:
                market, signal = await asyncio.to_thread(engine.poll)
                logger.info(
                    "NerkhAra 18K gold: %.0f toman/g; sampled at %s",
                    market.price_toman, market.updated_at.isoformat(),
                )
                # Send one plain price report immediately after startup, then every 2 hours.
                report_now = datetime.now(timezone.utc)
                if next_price_report_at is None or report_now >= next_price_report_at:
                    # Display-only estimate of the 18K gold premium; it never enters trading logic.
                    bubble_price_toman = None
                    if market.usd_toman is not None and market.ounce_usd is not None:
                        intrinsic_18k = market.ounce_usd * market.usd_toman * 0.75 / 31.1034768
                        bubble_price_toman = market.price_toman - intrinsic_18k
                    bubble_line = (
                        f"قیمت طلای ۱۸ عیار بدون حباب: {format_toman(market.price_toman - bubble_price_toman)}"
                        if bubble_price_toman is not None else
                        "قیمت طلای ۱۸ عیار بدون حباب: داده در دسترس نیست"
                    )
                    price_report = (
                        "🥇 گزارش دوره‌ای قیمت طلای ۱۸ عیار\n"
                        f"قیمت هر گرم: {format_toman(market.price_toman)}\n"
                        f"دلار آزاد: {format_toman(market.usd_toman) if market.usd_toman else 'در دسترس نیست'}\n"
                        f"انس جهانی: {market.ounce_usd:,.2f} دلار" if market.ounce_usd else
                        "🥇 گزارش دوره‌ای قیمت طلای ۱۸ عیار\n"
                        f"قیمت هر گرم: {format_toman(market.price_toman)}\n"
                        f"دلار آزاد: {format_toman(market.usd_toman) if market.usd_toman else 'در دسترس نیست'}\n"
                        "انس جهانی: در دسترس نیست"
                    )
                    price_report += (
                        f"\n{bubble_line}"
                        f"\nزمان آخرین به‌روزرسانی: {market.updated_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
                        "منبع: NerkhAra\n"
                        "این پیام فقط گزارش قیمت است و سیگنال یا معامله ایجاد نمی‌کند."
                    )
                    await bot.send_message(
                        chat_id=settings.telegram_chat_id,
                        text=price_report,
                        disable_web_page_preview=True,
                    )
                    next_price_report_at = report_now + timedelta(hours=2)
                    logger.info("Periodic 18K gold price report sent; next report at %s.", next_price_report_at.isoformat())
                # Send each entry/target/stop event once; progress is persisted in SQLite.
                for candle_time, event_key, event_text in engine.pending_events(market):
                    await bot.send_message(
                        chat_id=settings.telegram_chat_id,
                        text=event_text,
                        disable_web_page_preview=True,
                    )
                    engine.mark_event(candle_time, event_key)
                    logger.info("18K gold progress event %s sent for candle %s.", event_key, candle_time)
                if signal is not None:
                    await bot.send_message(
                        chat_id=settings.telegram_chat_id,
                        text=format_gold_signal(signal, market),
                        disable_web_page_preview=True,
                    )
                    engine.mark_sent(signal)
                    logger.info("18K gold %s staged signal sent for candle %s.", signal.side, signal.candle_time)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("18K gold signal scan failed; will retry next cycle.")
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
    runtime.pending_limits = store.load_pending_setups()
    # Keep the user's manually selected symbols and the existing demo ledger.
    runtime.manual_symbols = store.load_manual_symbols()
    runtime.selected_symbols = []
    runtime.signal_count = 0
    runtime.scanner_state = "WAITING_FOR_MANUAL_SYMBOLS"
    # Restore the user's saved Telegram strategy settings; fall back to Pine defaults only on first setup.
    runtime.strategy_config = store.load_strategy_config()
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, log_level="info"))
    await asyncio.gather(
        server.serve(),
        run_telegram(settings.telegram_bot_token, settings.telegram_chat_id),
        run_crypto_scanner(settings),
        run_gold_signal_scanner(settings),
    )


if __name__ == "__main__":
    asyncio.run(main())
