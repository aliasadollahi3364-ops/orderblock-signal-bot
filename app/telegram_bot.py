"""Telegram interface for the WEEX demo trading bot."""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import replace

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.ext import Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.runtime import runtime
from app.demo import DemoAccount
from app.fx_rate import format_price, rate_source_line
from app.gold_market import NerkhAraClient, format_toman
from app.strategy_pine_v6 import StrategyConfig

logger = logging.getLogger(__name__)
TEMP_MESSAGE_TTL_SECONDS = 120

def _main_menu(enable_gold_price_report: bool = True) -> ReplyKeyboardMarkup:
    ifvg_mode = os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true"
    rows = [
        ["/status", "/demo"],
        ["/open", "/stats"],
        ["/history", "/panel"],
        ["/symbols", "/add", "/remove"],
    ]
    if not ifvg_mode:
        rows.extend([["/radar"], ["/market", "/news"]])
    if enable_gold_price_report:
        rows.append(["🥇 نرخ لحظه‌ای طلا"])
    if ifvg_mode:
        rows.extend([["🧠 موتور SP2L"], ["/sp2l", "/sp2lopen"], ["/sp2lstats", "/sp2lhistory"]])
        rows.append(["⚙️ فیلترهای سیگنال"])
        rows.append(["🌏 موتور Yek Trader"])
    else:
        rows.append(["⚙️ تنظیمات کلی استراتژی"])
    rows.append(["/help", "/menu"])
    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="یک بخش را انتخاب کن...",
    )


async def _delete_later(bot, chat_id: int, message_id: int) -> None:
    await asyncio.sleep(TEMP_MESSAGE_TTL_SECONDS)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


async def _reply_temporary(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    if not update.effective_message:
        return
    message = await update.effective_message.reply_text(text, **kwargs)
    asyncio.create_task(_delete_later(context.bot, message.chat_id, message.message_id))


async def _authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    allowed_chat_id = context.application.bot_data.get("allowed_chat_id")
    actual_chat_id = update.effective_chat.id if update.effective_chat else None
    if not allowed_chat_id or str(actual_chat_id) != str(allowed_chat_id):
        if update.effective_message:
            await _reply_temporary(update, context, "دسترسی مجاز نیست.")
        return False
    return True


def _account_text() -> str:
    acct = runtime.account
    return (
        "💰 حساب دمو\n"
        f"موجودی اولیه: {acct.initial_balance:.2f} USDT\n"
        f"موجودی فعلی: {float(acct.balance or 0):.2f} USDT\n"
        "ریسک هر معامله: ۱٪ سرمایه بر اساس فاصله حدضرر\n"
        f"اهرم محاسباتی: {acct.leverage:g}x\n"
        f"مارجین مصرف‌شده: {acct.margin_used:.2f} USDT\n"
        f"مارجین آزاد: {acct.free_margin:.2f} USDT\n"
        f"معاملات باز: {len(acct.open_positions)}\n"
        "معاملات واقعی: خاموش"
    )


async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(update, context, "🏠 منوی اصلی\nبخش موردنظر را انتخاب کن.", reply_markup=_main_menu(context.application.bot_data.get("enable_gold_price_report", True)))


async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    text = (update.effective_message.text or "").strip()
    if text == "⚙️ فیلترهای سیگنال":
        await filters_panel(update, context)
    elif text == "🌏 موتور Yek Trader":
        await yek_kimchi_panel(update, context)
    elif text == "🧠 موتور SP2L":
        await sp2l_account(update, context)
    elif text == "⚙️ تنظیمات کلی استراتژی":
        if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true":
            await _reply_temporary(
                update, context,
                "موتور IFVG Sniper فعال است؛ فیلتر Balanced و حد ضرر ATR × 1.5 ثابت هستند.",
            )
        else:
            await strategy_settings(update, context)
    elif text == "🥇 نرخ لحظه‌ای طلا":
        if context.application.bot_data.get("enable_gold_price_report", True):
            await gold_price(update, context)
        else:
            await _reply_temporary(update, context, "گزارش طلا در این ربات غیرفعال است.")
    elif text:
        # Legacy-friendly flow: sending a coin name as plain text adds it.
        await _add_symbol_requested(update, context, text)


async def gold_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fetch and send the latest 18K gold price on demand."""
    if not await _authorized(update, context):
        return
    try:
        market = await asyncio.to_thread(NerkhAraClient().fetch)
        lines = [
            "🥇 نرخ لحظه‌ای طلای ۱۸ عیار",
            f"قیمت هر گرم: {format_toman(market.price_toman)}",
            f"زمان آخرین به‌روزرسانی: {market.updated_at.strftime('%Y-%m-%d %H:%M UTC')}",
            f"دلار آزاد: {format_toman(market.usd_toman)}" if market.usd_toman else "دلار آزاد: در دسترس نیست",
            f"انس جهانی: {market.ounce_usd:,.2f} دلار" if market.ounce_usd else "انس جهانی: در دسترس نیست",
            "منبع: NerkhAra",
        ]
        await _reply_temporary(update, context, "\n".join(lines))
    except Exception:
        logger.exception("Could not fetch on-demand 18K gold price.")
        await _reply_temporary(
            update, context,
            "⚠️ دریافت نرخ طلا از NerkhAra فعلاً ممکن نشد. کمی بعد دوباره تلاش کن.",
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(
            update, context,
            "ربات آماده است. استراتژی اصلی اردربلاک و خط روند فعال است.\n"
            "برای افزودن ارز فقط نام آن را بفرست، مثلاً BTC یا RENDER؛ فهرست: /symbols | حذف: /remove BTCUSDT\n"
            "ورودها مستقیم و فقط در حساب دمو هستند؛ معامله واقعی خاموش است.",
            reply_markup=_main_menu(context.application.bot_data.get("enable_gold_price_report", True)),
        )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(
            update, context,
            "وضعیت ربات: فعال\n"
            "حساب دمو: فعال\n"
            f"اسکن WEEX: {runtime.scanner_state} | نمادهای دستی: {len(runtime.manual_symbols)}\n"
            "معاملات واقعی: خاموش",
        )


async def demo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(update, context, _account_text())


async def reset_demo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    if [str(arg).upper() for arg in context.args] != ["CONFIRM"]:
        await _reply_temporary(
            update, context,
            "برای بازنشانی حساب دمو به ۱۰۰ دلار و پاک‌کردن معاملات و تاریخچه دمو، دستور زیر را دقیقاً ارسال کن:\n"
            "/resetdemo CONFIRM\n"
            "فهرست نمادها و تنظیمات اسکن حفظ می‌شوند؛ این کار به معاملات واقعی یا ربات Orderblock 4H دست نمی‌زند."
        )
        return
    current_fee = float(runtime.account.fee_rate)
    fresh_account = DemoAccount(
        initial_balance=100.0, margin_per_trade=5.0, leverage=5.0,
        fee_rate=current_fee,
    )
    runtime.account = fresh_account
    runtime.closed_trade_events = []
    runtime.signal_count = 0
    if runtime.storage is not None:
        reset_storage = getattr(runtime.storage, "reset_demo_state", None)
        if callable(reset_storage):
            reset_storage(runtime.account)
        else:
            runtime.storage.save_state(runtime.account, [])
    await _reply_temporary(
        update, context,
        "✅ حساب دمو IFVG از نو تنظیم شد. موجودی: 100.00 USDT | مارجین هر معامله: 5 USDT | اهرم محاسباتی: 5x. "
        f"فهرست نمادها حفظ شد ({len(runtime.manual_symbols)} نماد). معاملات واقعی خاموش است."
    )


async def open_positions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    positions = runtime.account.open_positions
    if not positions:
        await _reply_temporary(update, context, "در حال حاضر معامله دمو بازی وجود ندارد.")
        return
    lines = ["📂 معاملات باز دمو:"]
    for p in positions:
        lines.append(
            f"{p.symbol} | {p.side.value} | {p.method}\n"
            f"ورود: {format_price(p.entry)}\nحد ضرر: {format_price(p.stop)}\n"
            f"TP1: {format_price(p.tp1)}\nTP2: {format_price(p.tp2)}\nTP3: {format_price(p.tp3)}"
            + (("\n" + rate_source_line()) if rate_source_line() else "")
        )
    await _reply_temporary(update, context, "\n\n".join(lines))


def _performance_lines(label: str, pnls: list[float]) -> list[str]:
    closed = len(pnls)
    wins = sum(1 for value in pnls if value > 1e-9)
    losses = sum(1 for value in pnls if value < -1e-9)
    breakeven = closed - wins - losses
    gross_profit = sum(value for value in pnls if value > 0)
    gross_loss = sum(value for value in pnls if value < 0)
    net = sum(pnls)
    win_rate = wins / closed * 100.0 if closed else 0.0
    return [
        f"📌 {label}",
        f"بسته‌شده: {closed} | سودده: {wins} | ضررده: {losses} | سربه‌سر: {breakeven}",
        f"درصد برد: {win_rate:.1f}%",
        f"مجموع سود: {gross_profit:+.4f} USDT",
        f"مجموع ضرر: {gross_loss:+.4f} USDT",
        f"سود/زیان خالص: {net:+.4f} USDT",
    ]


def _main_closed_pnls() -> list[float]:
    events = runtime.closed_trade_events
    summaries = [e for e in events if e.get("type") == "POSITION_CLOSED"]
    known_trade_ids = {e.get("trade_id") for e in summaries if e.get("trade_id")}
    known_legacy = {(e.get("symbol"), e.get("time")) for e in summaries if not e.get("trade_id")}
    terminal = {"TP", "TP3", "STOP", "BREAK_EVEN_STOP", "TP1_TRAILING_STOP"}
    legacy = [
        e for e in events if e.get("type") in terminal
        and (e.get("trade_id") not in known_trade_ids if e.get("trade_id")
             else (e.get("symbol"), e.get("time")) not in known_legacy)
    ]
    pnls = [float(e.get("realized_pnl", 0.0)) for e in summaries + legacy]
    recorded_trade_ids = known_trade_ids | {e.get("trade_id") for e in legacy if e.get("trade_id")}
    for position in runtime.account.positions.values():
        if position.closed and position.trade_id not in recorded_trade_ids:
            pnls.append(float(position.realized_pnl))
    return pnls


def _performance_panel_text() -> str:
    acct = runtime.account
    lines = [
        "📊 پنل عملکرد حساب دمو",
        "",
        ("💰 حساب استراتژی IFVG Sniper" if os.getenv("BOTKEEP_IFVG_ENGINE", "false").lower() == "true"
         else "💰 حساب استراتژی اصلی (OB و خط روند)"),
        f"موجودی اولیه: {acct.initial_balance:.2f} USDT",
        f"موجودی فعلی: {float(acct.balance or 0):.2f} USDT",
        f"معاملات باز: {len(acct.open_positions)}",
        *_performance_lines(
            "آمار استراتژی IFVG Sniper" if os.getenv("BOTKEEP_IFVG_ENGINE", "false").lower() == "true"
            else "آمار استراتژی اصلی",
            _main_closed_pnls(),
        ),
        "",
        "معاملات واقعی: خاموش",
    ]
    return "\n".join(lines)


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _reply_temporary(update, context, _performance_panel_text())


async def demo_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(update, context, _performance_panel_text())


async def trade_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    positions = sorted(runtime.account.positions.values(), key=lambda p: p.opened_at or "", reverse=True)
    if not positions:
        await _reply_temporary(update, context, "📜 هنوز معامله‌ای در حساب دمو ثبت نشده است.")
        return
    lines = ["📜 تاریخچه معاملات دمو"]
    for p in positions[:20]:
        state = "باز" if not p.closed else ("سود" if p.realized_pnl > 0 else "زیان" if p.realized_pnl < 0 else "سربه‌سر")
        lines.append(
            f"\n{p.symbol} | {p.side.value} | {p.method} | {state}\n"
            f"ورود: {format_price(p.entry)}\nحدضرر اولیه: {format_price(p.initial_stop)}\n"
            f"TP1: {format_price(p.tp1)}\nTP2: {format_price(p.tp2)}\nTP3: {format_price(p.tp3)}\n"
            + ((rate_source_line() + "\n") if rate_source_line() else "")
            + f"سود/زیان تحقق‌یافته: {p.realized_pnl:+.4f} USDT\n"
            f"زمان ورود: {p.opened_at or 'نامشخص'}"
        )
    await _reply_temporary(update, context, "\n".join(lines))
\n

def _sp2l_account_text() -> str:
    acct = runtime.sp2l_account
    return (
        "🧠 حساب دمو مستقل SP2L\n"
        f"موجودی اولیه: {acct.initial_balance:.2f} USDT\n"
        f"موجودی فعلی: {float(acct.balance or 0):.2f} USDT\n"
        f"مارجین مصرف‌شده: {acct.margin_used:.2f} USDT\n"
        f"مارجین آزاد: {acct.free_margin:.2f} USDT\n"
        f"معاملات باز: {len(acct.open_positions)}\n"
        "حساب، موجودی و تاریخچه کاملاً جدا از IFVG هستند.\n"
        "معاملات واقعی: خاموش"
    )


async def sp2l_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(update, context, _sp2l_account_text())


async def sp2l_open_positions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    positions = runtime.sp2l_account.open_positions
    if not positions:
        await _reply_temporary(update, context, "🧠 در حساب مستقل SP2L معامله بازی وجود ندارد.")
        return
    lines = ["📂 معاملات باز SP2L"]
    for p in positions:
        lines.append(
            f"{p.symbol} | {p.side.value} | {p.method}\n"
            f"ورود: {format_price(p.entry)}\nحد ضرر: {format_price(p.stop)}\n"
            f"TP1: {format_price(p.tp1)}\nTP2: {format_price(p.tp2)}\nTP3: {format_price(p.tp3)}"
        )
    await _reply_temporary(update, context, "\n\n".join(lines))


async def sp2l_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    acct = runtime.sp2l_account
    pnls = [float(e.get("realized_pnl", 0.0)) for e in runtime.sp2l_closed_trade_events
            if e.get("type") == "POSITION_CLOSED"]
    await _reply_temporary(
        update, context,
        "\n".join([
            "📊 عملکرد حساب مستقل SP2L",
            f"موجودی اولیه: {acct.initial_balance:.2f} USDT",
            f"موجودی فعلی: {float(acct.balance or 0):.2f} USDT",
            f"معاملات باز: {len(acct.open_positions)}",
            *_performance_lines("آمار معاملات بسته SP2L", pnls),
            "معاملات واقعی: خاموش",
        ])
    )


async def sp2l_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    positions = sorted(runtime.sp2l_account.positions.values(),
                       key=lambda p: p.opened_at or "", reverse=True)
    if not positions:
        await _reply_temporary(update, context, "📜 هنوز معامله‌ای در تاریخچه SP2L ثبت نشده است.")
        return
    lines = ["📜 تاریخچه مستقل SP2L"]
    for p in positions[:20]:
        state = "باز" if not p.closed else ("سود" if p.realized_pnl > 0 else "زیان" if p.realized_pnl < 0 else "سربه‌سر")
        lines.append(
            f"\n{p.symbol} | {p.side.value} | {state}\n"
            f"ورود: {format_price(p.entry)} | استاپ اولیه: {format_price(p.initial_stop)}\n"
            f"TP1: {format_price(p.tp1)} | TP2: {format_price(p.tp2)} | TP3: {format_price(p.tp3)}\n"
            f"سود/زیان تحقق‌یافته: {p.realized_pnl:+.4f} USDT\n"
            f"زمان ورود: {p.opened_at or 'نامشخص'}"
        )
    await _reply_temporary(update, context, "\n".join(lines))


async def reset_sp2l_demo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    if [str(arg).upper() for arg in context.args] != ["CONFIRM"]:
        await _reply_temporary(
            update, context,
            "برای بازنشانی فقط حساب SP2L و پاک‌کردن معاملات/تاریخچه آن، دستور زیر را بفرست:\n"
            "/sp2lreset CONFIRM\n"
            "حساب IFVG، نمادها و تنظیمات آن تغییر نمی‌کنند."
        )
        return
    current = runtime.sp2l_account
    fresh = DemoAccount(
        initial_balance=current.initial_balance,
        margin_per_trade=current.margin_per_trade,
        leverage=current.leverage,
        fee_rate=current.fee_rate,
    )
    runtime.sp2l_account = fresh
    runtime.sp2l_closed_trade_events = []
    if runtime.sp2l_storage is not None:
        runtime.sp2l_storage.reset_demo_state(fresh)
    await _reply_temporary(update, context, "✅ فقط حساب دمو SP2L بازنشانی شد؛ حساب IFVG دست‌نخورده ماند.")




async def list_symbols(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    symbols = runtime.manual_symbols
    text = "📋 نمادهای دستی برای اسکن:\n" + ("\n".join(symbols) if symbols else "هنوز نمادی اضافه نشده است.")
    await _reply_temporary(update, context, text)


async def radar_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the independent informational 4H Order Block proximity watchlist."""
    if not await _authorized(update, context):
        return
    items = sorted(
        runtime.radar_watchlist.values(),
        key=lambda item: (float(item.get("distance_atr", 99)), item.get("symbol", "")),
    )
    if not items:
        await _reply_temporary(
            update, context,
            "🔎 رادار اردربلاک خالی است.\n"
            "رادار هر ۱۵ دقیقه نمادهای دستی WEEX را بررسی می‌کند.\n"
            "شرایط: OB فعال با امتیاز حداقل ۷۰ و فاصله حداکثر ۰٫۷۵ ATR.\n"
            "این فهرست هشدار نزدیکی است، نه سیگنال ورود.",
        )
        return
    lines = [
        "🔎 ارزهای نزدیک به اردربلاک (رادار مستقل)",
        "اسکن: هر ۱۵ دقیقه | فاصله: حداکثر ۰٫۷۵ ATR | حداقل امتیاز: ۷۰",
        "",
    ]
    for item in items[:30]:
        direction = "🟢 صعودی" if item.get("side") == "BUY" else "🔴 نزولی"
        lines.append(
            f"{item['symbol']} | {direction}\n"
            f"فاصله: {float(item['distance_atr']):.2f} ATR | امتیاز: {float(item['score']):.0f}/100\n"
            f"قیمت: {format_price(float(item['price']))} | OB: {format_price(float(item['bottom']))} تا {format_price(float(item['top']))}"
        )
    lines += ["", "⚠️ این موارد سیگنال معاملاتی نیستند؛ منطق استراتژی و حساب دمو مستقل باقی می‌مانند."]
    await _reply_temporary(update, context, "\n".join(lines))


async def _add_symbol_requested(update: Update, context: ContextTypes.DEFAULT_TYPE, requested: str) -> None:
    resolver = runtime.market_symbol_resolver
    if resolver is None:
        await _reply_temporary(update, context, "اتصال داده بازار هنوز آماده نیست؛ کمی بعد دوباره تلاش کن.")
        return
    try:
        market = await asyncio.to_thread(resolver.resolve_manual_symbol, requested)
    except Exception as exc:
        await _reply_temporary(update, context, f"نماد معتبر یا فعال در WEEX پیدا نشد: {exc}")
        return
    canonical = market.symbol
    if canonical in runtime.manual_symbols:
        await _reply_temporary(update, context, f"ℹ️ {canonical} از قبل در فهرست نمادهای دستی وجود دارد.")
        return
    runtime.manual_symbols.append(canonical)
    runtime.manual_symbols.sort()
    if runtime.storage is not None:
        runtime.storage.save_manual_symbols(runtime.manual_symbols)
    await _reply_temporary(update, context, f"✅ {canonical} به فهرست دستی اضافه شد. اسکن از این پس روی آن انجام می‌شود.")


async def add_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    if not context.args:
        await _reply_temporary(update, context, "فقط نام ارز را بفرست؛ مثلاً BTC یا RENDER. دستور /add هم همچنان فعال است.")
        return
    await _add_symbol_requested(update, context, context.args[0])


async def remove_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    if not context.args:
        await _reply_temporary(update, context, "نمونه: /remove BTCUSDT")
        return
    requested = context.args[0].strip().upper().replace("-", "/").replace(" ", "")
    resolver = runtime.market_symbol_resolver
    canonical = None
    if resolver is not None:
        try:
            market = await asyncio.to_thread(resolver.resolve_manual_symbol, requested)
            canonical = market.symbol
        except Exception:
            pass
    before = len(runtime.manual_symbols)
    runtime.manual_symbols = [symbol for symbol in runtime.manual_symbols if symbol.upper() != requested and (canonical is None or symbol != canonical)]
    if runtime.storage is not None:
        runtime.storage.save_manual_symbols(runtime.manual_symbols)
    if len(runtime.manual_symbols) == before:
        await _reply_temporary(update, context, "این نماد در فهرست دستی نبود.")
    else:
        await _reply_temporary(update, context, "نماد از فهرست اسکن حذف شد. سابقه و معاملات دمو پاک نشدند.")


STRATEGY_BOOL_SETTINGS = {
    "use_trend_filter": "هم‌جهتی روند ۴ ساعته برای OB",
    "enable_trendline_signals": "فعال‌بودن مسیر خط روند",
    "use_sma200_trendline_filter": "فیلتر SMA200 خط روند",
    "use_sma200_filter": "فیلتر SMA200 برای OB",
    "enable_rsi_divergence": "نمایش واگرایی RSI",
    "use_ob_boundary_sl": "استفاده از مرز OB در حد ضرر",
}
STRATEGY_NUMBER_SETTINGS = {
    "min_ob_score": ("حداقل امتیاز OB", 0, 100),
    "risk_reward": ("ضریب هدف نهایی R", 0.5, 10.0),
    "sl_buffer_atr": ("ضریب فاصله حد ضرر ATR", 0.0, 5.0),
    "retest_atr": ("تلورانس لمس OB برحسب ATR", 0.0, 2.0),
    "trendline_ob_distance_atr": ("حداکثر فاصله خط روند تا OB برحسب ATR", 0.05, 3.0),
    "trendline_retest_atr": ("تلورانس پولبک خط روند برحسب ATR", 0.01, 2.0),
    "trendline_pullback_max_wait": ("حداکثر انتظار پولبک خط روند (کندل)", 1, 100),
    "atr_len": ("دوره ATR تایم‌فریم ۱۵ دقیقه", 1, 100),
    "max_divergence_lines": ("حداکثر خطوط واگرایی روی نمودار", 1, 100),
    "pin_wick_body_ratio": ("نسبت سایه به بدنه پین‌بار", 1.0, 10.0),
}
def _strategy_settings_text() -> str:
    cfg = runtime.strategy_config
    lines = ["⚙️ تنظیمات بخش‌های فعال", "وضعیت فعلی:"]
    for key, label in STRATEGY_BOOL_SETTINGS.items():
        lines.append(f"{label}: {'روشن' if getattr(cfg, key) else 'خاموش'}")
    lines += [
        f"حداقل امتیاز OB: {cfg.min_ob_score}/100",
        f"هدف نهایی: {cfg.risk_reward:g}R",
        f"فاصله حد ضرر: {cfg.sl_buffer_atr:g} ATR",
        f"تلورانس لمس OB: {cfg.retest_atr:g} ATR",
        f"حداکثر فاصله خط روند تا OB: {cfg.trendline_ob_distance_atr:g} ATR",
        f"تلورانس پولبک خط روند: {cfg.trendline_retest_atr:g} ATR",
        f"حداکثر انتظار پولبک: {cfg.trendline_pullback_max_wait} کندل",
        f"حداکثر خطوط واگرایی: {cfg.max_divergence_lines}",
        f"نسبت سایه پین‌بار: {cfg.pin_wick_body_ratio:g}",
        "",
        "مسیر OB: لمس محدوده + کندل برگشتی + شکست سقف/کف کندل برگشتی.",
        "مسیر خط روند: شکست خط + پولبک + کندل تأیید + نزدیکی به OB هم‌جهت.",
        "واگرایی RSI فقط نمایش و اطلاعات کمکی است؛ فیلتر ورود نیست.",
        "حد سودها: TP1، TP2 و TP3؛ معاملات فقط در حساب دمو.",
        "",
        "نمونه تغییر:",
        "/strategy enable_rsi_divergence on",
        "/strategy min_ob_score 70",
        "/strategy risk_reward 2.5",
    ]
    return "\n".join(lines)


async def strategy_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    if not context.args:
        await _reply_temporary(update, context, _strategy_settings_text())
        return
    if len(context.args) != 2:
        await _reply_temporary(update, context, "نمونه: /strategy enable_trendline_signals on یا /strategy min_ob_score 70")
        return
    key, raw_value = context.args[0].strip(), context.args[1].strip().lower()
    cfg = runtime.strategy_config or StrategyConfig()
    try:
        if key in STRATEGY_BOOL_SETTINGS:
            if raw_value in {"on", "true", "1", "روشن"}:
                value = True
            elif raw_value in {"off", "false", "0", "خاموش"}:
                value = False
            else:
                raise ValueError("مقدار باید on یا off باشد.")
        elif key in STRATEGY_NUMBER_SETTINGS:
            label, minimum, maximum = STRATEGY_NUMBER_SETTINGS[key]
            value = float(raw_value)
            if not minimum <= value <= maximum:
                raise ValueError(f"مقدار {key} باید بین {minimum} و {maximum} باشد.")
            integer_keys = {
                "trendline_pullback_max_wait", "min_ob_score",
                "atr_len", "max_divergence_lines",
            }
            if key in integer_keys:
                if not value.is_integer():
                    raise ValueError(f"{key} باید عدد صحیح باشد.")
                value = int(value)
        else:
            raise ValueError("این گزینه قابل تغییر نیست یا شناخته نشد.")
        updated = replace(cfg, **{key: value})
        runtime.strategy_config = updated
        if runtime.storage is not None:
            runtime.storage.save_strategy_config(updated)
        await _reply_temporary(
            update, context,
            f"✅ تنظیم شد: {STRATEGY_BOOL_SETTINGS.get(key, STRATEGY_NUMBER_SETTINGS.get(key, (key,))[0])} = "
            f"{('روشن' if value else 'خاموش') if isinstance(value, bool) else value}\n"
            "از چرخه اسکن بعدی اعمال می‌شود.\n\n" + _strategy_settings_text(),
        )
    except (TypeError, ValueError) as exc:
        await _reply_temporary(update, context, f"تنظیم انجام نشد: {exc}")


IFVG_FILTER_LABELS = {
    "use_ifvg": "موتور سیگنال IFVG",
    "use_ob_retest": "سیگنال برگشت از اردربلاک H1",
    "use_ema": "فیلتر EMA",
    "use_rsi": "فیلتر RSI",
    "use_adx": "فیلتر ADX",
    "near_ob": "الزام نزدیکی قیمت به اردربلاک",
    "use_quality_filter": "فیلتر کیفیت IFVG",
    "use_engulf": "تأیید کندل پوشا (Engulfing) برای OB",
    "use_pin": "تأیید پین‌بار برای OB",
    "ob_need_fvg": "الزام تشکیل FVG پس از شکست برای اعتبار OB",
    "ob_need_sweep": "الزام جمع‌آوری نقدینگی پیش از OB",
    "ob_first_only": "فقط اولین واکنش به هر OB",
    "ob_score_volume": "امتیازدهی کیفیت OB بر اساس حجم",
    "ob_score_sweep": "امتیازدهی کیفیت OB بر اساس نقدینگی‌گیری",
}


def _ifvg_filter_keyboard() -> InlineKeyboardMarkup:
    settings = runtime.ifvg_settings
    rows = []
    keys = list(IFVG_FILTER_LABELS)
    for index in range(0, len(keys), 2):
        row = []
        for key in keys[index:index + 2]:
            state = bool(settings.get(key, key in {"ob_score_volume", "ob_score_sweep"}))
            row.append(InlineKeyboardButton(
                f"{'🟢 روشن' if state else '🔴 خاموش'} | {IFVG_FILTER_LABELS[key]}",
                callback_data=f"ifvg_filter:{key}",
            ))
        rows.append(row)
    rows.append([InlineKeyboardButton("🔄 تازه‌سازی وضعیت", callback_data="ifvg_filter:refresh")])
    return InlineKeyboardMarkup(rows)


def _ifvg_filter_text() -> str:
    lines = [
        "⚙️ پنل فیلترهای ربات Botkeep",
        "برای تغییر هر گزینه روی دکمه آن بزن. تغییرات بلافاصله ذخیره می‌شوند و از کندل اسکن بعدی اعمال خواهند شد.",
        "",
    ]
    for key, label in IFVG_FILTER_LABELS.items():
        default_on = key in {"ob_score_volume", "ob_score_sweep"}
        lines.append(f"{'🟢 روشن' if runtime.ifvg_settings.get(key, default_on) else '🔴 خاموش'} — {label}")
    lines += [
        "",
        "EMA فقط وقتی روشن باشد دروازه ورود می‌شود؛ تنظیم دوره و تایم‌فریم EMA فعلاً از پیکربندی سرور خوانده می‌شود.",
        "تأییدهای Engulfing و Pin Bar فقط روی سیگنال برگشت از OB H1 اثر دارند؛ اگر هر دو خاموش باشند، تأیید کندلی حذف می‌شود.",
        "نسبت سایه به بدنه پین‌بار فعلاً از تنظیم سرور (پیش‌فرض ۲.۰) خوانده می‌شود.",
        "انتخاب OB از بین همه کندل‌های مخالفِ بازه جست‌وجو با امتیاز ۰ تا ۱۰۰ انجام می‌شود؛ حداقل امتیاز پذیرش ۶۰ است.",
        "امتیاز از بدنه، فشردگی محدوده، تازگی، حجم، قدرت شکست ساختار و نقدینگی‌گیری ساخته می‌شود.",
        "اعتبار FVG، جمع‌آوری نقدینگی و اولین واکنش برای ساخت اردربلاک H1 اعمال می‌شوند.",
        "خاموش‌کردن IFVG یا برگشت OB فقط همان مسیر سیگنال را متوقف می‌کند.",
    ]
    return "\n".join(lines)


async def filters_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await update.effective_message.reply_text(
        _ifvg_filter_text(), reply_markup=_ifvg_filter_keyboard()
    )


async def ifvg_filter_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    allowed_chat_id = context.application.bot_data.get("allowed_chat_id")
    actual_chat_id = update.effective_chat.id if update.effective_chat else None
    if not allowed_chat_id or str(actual_chat_id) != str(allowed_chat_id):
        await query.answer("دسترسی مجاز نیست.", show_alert=True)
        return
    await query.answer()
    data = (query.data or "").split(":", 1)
    key = data[1] if len(data) > 1 else "refresh"
    if key in IFVG_FILTER_LABELS:
        default_on = key in {"ob_score_volume", "ob_score_sweep"}
        runtime.ifvg_settings[key] = not bool(runtime.ifvg_settings.get(key, default_on))
        if runtime.storage is not None:
            runtime.storage.save_ifvg_settings(runtime.ifvg_settings)
    await query.edit_message_text(
        _ifvg_filter_text(), reply_markup=_ifvg_filter_keyboard()
    )


def _yek_kimchi_text() -> str:
    enabled = bool(runtime.yek_kimchi_enabled)
    lines = [
        "🌏 موتور مستقل Yek Trader — اسکن اختلاف آپ‌بیت/بایننس",
        f"وضعیت: {'🟢 روشن' if enabled else '🔴 خاموش'}",
        "اسکن روی نمادهای دستی مشترک Botkeep انجام می‌شود؛ موتور IFVG مستقل است.",
        "منبع: API عمومی Upbit و Binance | فاصله اسکن: ۳۰ ثانیه",
        "فرمول تقریبی: (قیمت آپ‌بیت ÷ نرخ USDT/KRW آپ‌بیت ÷ قیمت بایننس − ۱) × ۱۰۰",
        "آستانه ورود: اختلاف مثبت ۳٪ یا بیشتر = SHORT دمو؛ اختلاف منفی ۳٪ یا کمتر = LONG دمو؛ سقف اختلاف ندارد.",
        "پس از اعتبارسنجی قیمت WEEX، استاپ ساختاری H1/۱۵دقیقه و TPهای 1R/2R/5R محاسبه می‌شوند.",
        "مدیریت پوزیشن در حساب دمو انجام می‌شود؛ هیچ سفارش واقعی ارسال نمی‌شود.",
        "این نسخه بازسازی تقریبی است؛ محاسبه سمت سرور خصوصی Yek Trader در ZIP موجود نبود.",
        "",
    ]
    if runtime.yek_kimchi_last_scan_at:
        lines.append(f"آخرین اسکن: {runtime.yek_kimchi_last_scan_at}")
    latest = sorted(
        runtime.yek_kimchi_latest.values(),
        key=lambda item: abs(float(item.get("gap_pct", 0))),
        reverse=True,
    )
    if latest:
        lines.append("آخرین اختلاف‌های ثبت‌شده:")
        for item in latest[:15]:
            gap = float(item.get("gap_pct", 0))
            lines.append(f"{item.get('symbol')} | {gap:+.2f}% | {item.get('state')}")
    else:
        lines.append("هنوز داده‌ای از اسکن دریافت نشده است.")
    return "\n".join(lines)


def _yek_kimchi_keyboard() -> InlineKeyboardMarkup:
    label = "🔴 خاموش‌کردن موتور" if runtime.yek_kimchi_enabled else "🟢 روشن‌کردن موتور"
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(label, callback_data="yek_kimchi:toggle"),
        InlineKeyboardButton("🔄 تازه‌سازی", callback_data="yek_kimchi:refresh"),
    ]])


async def yek_kimchi_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await update.effective_message.reply_text(
        _yek_kimchi_text(), reply_markup=_yek_kimchi_keyboard()
    )


async def yek_kimchi_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    allowed_chat_id = context.application.bot_data.get("allowed_chat_id")
    actual_chat_id = update.effective_chat.id if update.effective_chat else None
    if not allowed_chat_id or str(actual_chat_id) != str(allowed_chat_id):
        await query.answer("دسترسی مجاز نیست.", show_alert=True)
        return
    await query.answer()
    action = (query.data or "").split(":", 1)[-1]
    if action == "toggle":
        runtime.yek_kimchi_enabled = not runtime.yek_kimchi_enabled
        if runtime.storage is not None:
            runtime.storage.save_yek_kimchi_enabled(runtime.yek_kimchi_enabled)
    await query.edit_message_text(
        _yek_kimchi_text(), reply_markup=_yek_kimchi_keyboard()
    )


async def market_context_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    data = runtime.market_context or {}
    dxy = data.get("dxy", {})
    if dxy.get("status") != "ok":
        dxy_line = "DXY: داده فعلاً در دسترس نیست."
    else:
        daily = dxy.get("daily_change_pct")
        daily_text = f"{daily:+.2f}%" if isinstance(daily, (int, float)) else "نامشخص"
        dxy_line = (
            f"شاخص DXY: {float(dxy['price']):.3f} | تغییر روزانه: {daily_text}\n"
            f"روند ۱۵ دقیقه: {dxy.get('trend_15m', 'نامشخص')} | "
            f"۱ ساعت: {dxy.get('trend_1h', 'نامشخص')} | "
            f"۴ ساعت: {dxy.get('trend_4h', 'نامشخص')}\n"
            f"منبع: {dxy.get('source', 'نامشخص')} | به‌روزرسانی: {dxy.get('updated_at', 'نامشخص')}"
        )
    await _reply_temporary(
        update, context,
        "🌐 وضعیت بازار کریپتو (اطلاعاتی؛ نه سیگنال ورود)\n" + dxy_line
    )


async def crypto_news_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    items = runtime.crypto_news[:8]
    if not items:
        await _reply_temporary(update, context, "هنوز خبر کریپتویی دریافت نشده است.")
        return
    lines = ["📰 آخرین اخبار کریپتو"]
    for item in items:
        lines.append(
            f"\n• {item.get('title', '')}\n"
            f"منبع: {item.get('source', '')} | جهت: {item.get('sentiment', 'خنثی')} | "
            f"اهمیت: {item.get('impact', 'معمولی')}\n{item.get('url', '')}"
        )
    await _reply_temporary(update, context, "\n".join(lines), disable_web_page_preview=True)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(
            update, context,
            "/start - شروع\n/status - وضعیت ربات\n"
            "/demo - موجودی حساب دمو\n/open - معاملات باز دمو\n/stats - آمار دمو\n"
            "/panel - پنل حساب دمو\n/history - تاریخچه دمو\n"
            "فقط نام ارز را بفرست - افزودن نماد دستی (مثلاً BTC یا RENDER)\n/add نماد - افزودن با دستور\n/remove نماد - حذف نماد\n/symbols - فهرست نمادها\n"
            + (
                "" if os.getenv("BOTKEEP_IFVG_ENGINE", "false").lower() == "true" else
                "/radar - فهرست ارزهای نزدیک به اردربلاک\n"
                "/market - وضعیت DXY و روندهای ۱۵ دقیقه، ۱ ساعت و ۴ ساعت\n"
                "/news - آخرین اخبار کریپتو\n"
                "/strategy - تنظیمات کلی استراتژی\n"
                "/strategy نام_گزینه on|off|عدد - تغییر تنظیم\n"
            )
            + ("/filters - پنل روشن/خاموش فیلترهای IFVG و اردربلاک H1\n" if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true" else "")
            + ("/kimchi - پنل موتور اختلاف قیمت و معاملات دمو\n/resetdemo CONFIRM - بازنشانی حساب دمو به ۱۰۰ دلار؛ نمادها حفظ می‌شوند\n" if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true" else "")
            + ("/sp2l - حساب مستقل SP2L\n/sp2lopen - معاملات باز SP2L\n/sp2lstats - آمار SP2L\n/sp2lhistory - تاریخچه SP2L\n/sp2lreset CONFIRM - بازنشانی فقط SP2L\n" if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true" else "")
            + "/menu - منوی اصلی\n/help - راهنما",
            reply_markup=_main_menu(context.application.bot_data.get("enable_gold_price_report", True)),
        )


def build_telegram_application(
    token: str, allowed_chat_id: str, enable_gold_price_report: bool = True,
) -> Application:
    if not allowed_chat_id:
        raise ValueError("TELEGRAM_CHAT_ID is required to restrict bot access.")
    application = ApplicationBuilder().token(token).build()
    application.bot_data["allowed_chat_id"] = allowed_chat_id
    application.bot_data["enable_gold_price_report"] = enable_gold_price_report
    ifvg_mode = os.getenv("BOTKEEP_IFVG_ENGINE", "false").lower() == "true"
    commands = [
        ("start", start), ("menu", menu), ("status", status),
        ("demo", demo), ("open", open_positions), ("panel", demo_panel),
        ("history", trade_history), ("stats", stats), ("help", help_command),
        ("add", add_symbol), ("remove", remove_symbol), ("symbols", list_symbols),
    ]
    if os.getenv("BOTKEEP_IFVG_H1_OB_ENGINE", "false").lower() == "true":
        commands.append(("filters", filters_panel))
        commands.append(("kimchi", yek_kimchi_panel))
        commands.append(("resetdemo", reset_demo))
        commands.extend([("sp2l", sp2l_account), ("sp2lopen", sp2l_open_positions),
                         ("sp2lstats", sp2l_stats), ("sp2lhistory", sp2l_history),
                         ("sp2lreset", reset_sp2l_demo)])
    if not ifvg_mode:
        commands.extend([
            ("radar", radar_watchlist), ("market", market_context_command),
            ("news", crypto_news_command), ("strategy", strategy_settings),
        ])
    if enable_gold_price_report:
        commands.append(("goldprice", gold_price))
    for command, callback in commands:
        application.add_handler(CommandHandler(command, callback))
    application.add_handler(CallbackQueryHandler(ifvg_filter_callback, pattern=r"^ifvg_filter:"))
    application.add_handler(CallbackQueryHandler(yek_kimchi_callback, pattern=r"^yek_kimchi:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_router))
    return application
