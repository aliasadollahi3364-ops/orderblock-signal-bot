"""Telegram interface for the WEEX demo trading bot."""
from __future__ import annotations

import asyncio
import logging

from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

from app.runtime import runtime
from app.fx_rate import format_price, rate_source_line
from app.gold_signals import NerkhAraClient, format_toman
from app.strategy_pine_v6 import StrategyConfig

logger = logging.getLogger(__name__)
TEMP_MESSAGE_TTL_SECONDS = 120

MAIN_MENU = ReplyKeyboardMarkup(
    [
        ["/status", "/demo"],
        ["/open", "/stats"],
        ["/history", "/panel"],
        ["/symbols", "/add", "/remove"],
        ["/radar"],
        ["🥇 نرخ لحظه‌ای طلا"],
        ["⚙️ تنظیمات کلی استراتژی"],
        ["/help", "/menu"],
    ],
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
        await _reply_temporary(update, context, "🏠 منوی اصلی\nبخش موردنظر را انتخاب کن.", reply_markup=MAIN_MENU)


async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    text = (update.effective_message.text or "").strip()
    if text == "⚙️ تنظیمات کلی استراتژی":
        await strategy_settings(update, context)
    elif text == "🥇 نرخ لحظه‌ای طلا":
        await gold_price(update, context)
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
            reply_markup=MAIN_MENU,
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
        "💰 حساب استراتژی اصلی (OB و خط روند)",
        f"موجودی اولیه: {acct.initial_balance:.2f} USDT",
        f"موجودی فعلی: {float(acct.balance or 0):.2f} USDT",
        f"معاملات باز: {len(acct.open_positions)}",
        *_performance_lines("آمار استراتژی اصلی", _main_closed_pnls()),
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
    "require_ob_touch": "الزام لمس اولیه OB",
    "use_touch_freshness": "تازگی لمس اولیه OB",
    "use_choch_strength": "قدرت کندل تغییر ساختار",
    "use_confirm_strength": "قدرت کندل تأیید",
    "enable_trendline_signals": "ورود خط روند نزدیک اردربلاک",
    "use_sma200_trendline_filter": "فیلتر SMA200 خط روند",
    "use_sma200_filter": "فیلتر SMA200 برای OB و RSI",
    "enable_rsi_divergence": "نمایش واگرایی RSI (غیرفیلتر ورود)",
    "enable_rsi_engine": "فعال‌سازی موتور مستقل RSI + بولینگر",
    "use_ob_boundary_sl": "حدضرر مرز اردربلاک",
}
STRATEGY_NUMBER_SETTINGS = {
    "min_ob_score": ("حداقل امتیاز OB", 0, 100),
    "risk_percent": ("ریسک هر معامله درصد", 0.1, 5.0),
    "risk_reward": ("ضریب هدف نهایی R", 0.5, 10.0),
    "sl_buffer_atr": ("ضریب فاصله حدضرر ATR", 0.0, 2.0),
    "max_bars_since_touch": ("حداکثر کندل از لمس اولیه OB", 1, 200),
    "min_choch_body_atr": ("حداقل قدرت تغییر ساختار برحسب ATR", 0.0, 2.0),
    "min_confirm_body_atr": ("حداقل قدرت کندل تأیید برحسب ATR", 0.0, 2.0),
    "retest_atr": ("تلورانس پولبک به OB برحسب ATR", 0.0, 2.0),
    "trendline_ob_distance_atr": ("حداکثر فاصله قیمت خط روند از OB برحسب ATR", 0.05, 3.0),
    "atr_len": ("دوره ATR تایم‌فریم ۱۵ دقیقه", 1, 100),
    "max_divergence_lines": ("حداکثر خطوط واگرایی روی نمودار", 1, 100),
    "rsi_engine_length": ("طول RSI موتور مستقل", 1, 100),
    "rsi_smooth_length": ("طول هموارسازی RSI", 1, 100),
    "rsi_bb_length": ("طول خط میانی بولینگر RSI", 1, 100),
    "rsi_extreme_high": ("اشباع خرید شدید RSI", 60, 100),
    "rsi_extreme_low": ("اشباع فروش شدید RSI", 0, 40),
    "rsi_ob_distance_atr": ("فاصله مجاز RSI تا OB برحسب ATR", 0.05, 3.0),
    "rsi_atr_multiplier": ("ضریب ATR حدضرر RSI", 0.1, 10.0),
    "confluence_window": ("پنجره هم‌پوشانی سیگنال‌ها (کندل ۱۵ دقیقه)", 1, 100),
    "full_confluence_risk_mult": ("ضریب ریسک در هم‌گرایی هر سه سیگنال", 0.5, 3.0),
}
STRATEGY_CHOICE_SETTINGS = {
    "rsi_smooth_mode": {
        "none": "NONE", "بدون هموارسازی": "NONE",
        "ema": "EMA", "sma": "SMA", "rma": "RMA",
    },
    "entry_mode": {
        "any": "ANY", "هر یک": "ANY",
        "two": "TWO", "دو سیگنال": "TWO",
        "all": "ALL", "هر سه": "ALL",
    },
}

def _strategy_settings_text() -> str:
    cfg = runtime.strategy_config
    lines = ["⚙️ تنظیمات کلی استراتژی", "وضعیت فعلی:"]
    for key, label in STRATEGY_BOOL_SETTINGS.items():
        lines.append(f"{label}: {'روشن' if getattr(cfg, key) else 'خاموش'}")
    lines += [
        f"ریسک هر معامله: {cfg.risk_percent:g}٪",
        f"حالت هم‌گرایی: {cfg.entry_mode} | پنجره: {cfg.confluence_window} کندل ۱۵ دقیقه",
        f"ضریب ریسک در هم‌گرایی سه‌گانه: {cfg.full_confluence_risk_mult:g}x",
        f"هدف نهایی تمام مسیرها: {cfg.risk_reward:g}R",
        f"فاصله حدضرر ATR: {cfg.sl_buffer_atr:g}",
        f"حداکثر کندل از لمس OB: {cfg.max_bars_since_touch}",
        f"حداقل امتیاز اعتبار OB: {cfg.min_ob_score}/100",
        f"حداکثر خطوط واگرایی روی نمودار: {cfg.max_divergence_lines}",
        f"موتور RSI + بولینگر: {'روشن' if cfg.enable_rsi_engine else 'خاموش'} | RSI {cfg.rsi_engine_length} | هموارسازی {cfg.rsi_smooth_mode}({cfg.rsi_smooth_length})",
        f"خط میانی بولینگر RSI: {cfg.rsi_bb_length}",
        f"اشباع شدید: خرید {cfg.rsi_extreme_high} / فروش {cfg.rsi_extreme_low}",
        f"فیلتر OB هم‌جهت RSI: اجباری | فاصله {cfg.rsi_ob_distance_atr:g} ATR | SMA200: {'روشن' if cfg.use_sma200_filter else 'خاموش'}",
        f"حدضرر RSI: ATR {cfg.atr_len} × {cfg.rsi_atr_multiplier:g}",
        "منطق RSI: ابتدا اشباع شدید؛ سپس کراس RSI هموارشده با خط میانی بولینگر",
        "مسیر OB: تغییر ساختار + پولبک به خود محدوده OB + کندل تأیید (اجباری)",
        "مسیر خط روند: سه پیوت تأییدشده + اعتبار تماس سوم + شکست + پولبک به خط + کندل تأیید",
        f"حداکثر فاصله خط روند تا OB: {cfg.trendline_ob_distance_atr:g} ATR",
        "شکار نقدینگی: عبور سایه از مرز OB و بسته‌شدن دوباره داخل محدوده؛ سپس تأیید کندل",
        f"قدرت CHoCH: {cfg.min_choch_body_atr:g} ATR",
        f"قدرت کندل تأیید: {cfg.min_confirm_body_atr:g} ATR",
        "",
        "تغییر روشن/خاموش:",
        "/strategy enable_trendline_signals on یا off",
        "/strategy enable_rsi_engine on یا off",
        "/strategy rsi_smooth_mode ema|sma|rma|none",
        "/strategy entry_mode any|two|all",
        "تغییر عددی:",
        "/strategy risk_percent 1.0",
        "/strategy risk_reward 2.5",
        "/strategy rsi_atr_multiplier 1.5",
        "/strategy confluence_window 12",
        "/strategy full_confluence_risk_mult 1.0",
        "نام گزینه‌ها را دقیقاً مانند نمونه وارد کن.",
        "تنظیمات در SQLite ذخیره می‌شوند و بعد از راه‌اندازی مجدد باقی می‌مانند.",
        "ورود مستقیم با یک هدف نهایی مطابق Pine؛ حساب دمو و معاملات واقعی خاموش است.",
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
                "max_bars_since_touch", "trendline_pullback_max_wait", "min_ob_score",
                "atr_len", "max_divergence_lines", "rsi_engine_length", "rsi_smooth_length",
                "rsi_bb_length", "rsi_extreme_high", "rsi_extreme_low",
                "confluence_window",
            }
            if key in integer_keys:
                if not value.is_integer():
                    raise ValueError(f"{key} باید عدد صحیح باشد.")
                value = int(value)
        elif key in STRATEGY_CHOICE_SETTINGS:
            choices = STRATEGY_CHOICE_SETTINGS[key]
            if raw_value not in choices:
                raise ValueError(f"مقدار نامعتبر برای {key}. گزینه‌های مجاز: {', '.join(choices)}")
            value = choices[raw_value]
        else:
            raise ValueError("این گزینه قابل تغییر نیست یا شناخته نشد.")
        updated = replace(cfg, **{key: value})
        # These two execution constraints are intentionally immutable.
        updated.require_trendline_pullback = True
        updated.use_trailing_stop = False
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


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _authorized(update, context):
        await _reply_temporary(
            update, context,
            "/start - شروع\n/status - وضعیت ربات\n"
            "/demo - موجودی حساب دمو\n/open - معاملات باز دمو\n/stats - آمار دمو\n"
            "/panel - پنل حساب دمو\n/history - تاریخچه دمو\n"
            "فقط نام ارز را بفرست - افزودن نماد دستی (مثلاً BTC یا RENDER)\n/add نماد - افزودن با دستور\n/remove نماد - حذف نماد\n/symbols - فهرست نمادها\n"
            "/radar - فهرست ارزهای نزدیک به اردربلاک\n"
            "/strategy - تنظیمات کلی استراتژی\n"
            "/strategy نام_گزینه on|off|عدد - تغییر تنظیم\n"
            "/menu - منوی اصلی\n/help - راهنما",
            reply_markup=MAIN_MENU,
        )


def build_telegram_application(token: str, allowed_chat_id: str) -> Application:
    if not allowed_chat_id:
        raise ValueError("TELEGRAM_CHAT_ID is required to restrict bot access.")
    application = ApplicationBuilder().token(token).build()
    application.bot_data["allowed_chat_id"] = allowed_chat_id
    for command, callback in (
        ("start", start), ("menu", menu), ("status", status),
        ("demo", demo), ("open", open_positions), ("panel", demo_panel),
        ("history", trade_history), ("stats", stats), ("help", help_command),
        ("radar", radar_watchlist),
        ("add", add_symbol), ("remove", remove_symbol), ("symbols", list_symbols),
        ("strategy", strategy_settings), ("goldprice", gold_price),
    ):
        application.add_handler(CommandHandler(command, callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_router))
    return application
