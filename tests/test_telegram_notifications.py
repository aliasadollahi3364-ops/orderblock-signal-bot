from app.telegram_notifications import format_notification


def test_limit_filled_message_shows_leg_fill_average_margin_targets_and_demo_mode():
    message = format_notification({
        "kind": "trade",
        "event": {
            "type": "LIMIT_FILLED", "symbol": "BTC/USDT", "side": "LONG",
            "leg": 2, "price": 101, "average_entry": 102.4,
            "margin_allocated": 10, "tp1": 105, "tp2": 108, "tp3": 111,
            "time": "2026-11-21T19:00:00+00:00",
        },
    })
    for expected in (
        "لیمیت شماره 2 پر شد", "BTC/USDT", "LONG",
        "قیمت پرشدن این لیمیت: 101", "میانگین ورود پوزیشن واحد: 102.4",
        "مارجین استفاده‌شده: 10 دلار", "TP1 105", "TP2 108", "TP3 111",
        "2026-11-21T19:00:00+00:00", "معاملات واقعی خاموش",
    ):
        assert expected in message


def test_limit_cancelled_message_includes_reason_and_order_price():
    message = format_notification({
        "kind": "pending",
        "event": {
            "type": "LIMIT_CANCELLED", "symbol": "ETH/USDT", "side": "SHORT",
            "leg": 1, "price": 2500, "time": 1_800_000,
            "reason": "ساختار روند نامعتبر شد",
        },
    })
    assert "لیمیت شماره 1 لغو شد" in message
    assert "ETH/USDT" in message
    assert "SHORT" in message
    assert "قیمت سفارش: 2500" in message
    assert "علت لغو: ساختار روند نامعتبر شد" in message
    assert "معاملات واقعی خاموش" in message


def test_stop_and_profit_target_messages_identify_exit_and_realized_pnl():
    stop = format_notification({
        "kind": "trade",
        "event": {
            "type": "STOP", "symbol": "BTC/USDT", "side": "LONG",
            "price": 98, "time": "2026-11-21T19:15:00+00:00",
            "realized_pnl": -1.25,
        },
    })
    assert "حد ضرر (SL) فعال شد" in stop
    assert "98" in stop
    assert "-1.2500 USDT" in stop

    tp3 = format_notification({
        "kind": "trade",
        "event": {
            "type": "TP3", "symbol": "BTC/USDT", "side": "LONG",
            "price": 111, "time": "2026-11-21T20:00:00+00:00",
            "realized_pnl": 4.75,
        },
    })
    assert "هدف سوم (TP3) زده شد" in tp3
    assert "معامله کامل بسته شد" in tp3
    assert "+4.7500 USDT" in tp3


def test_closed_position_notification_includes_entry_exit_outcome_and_net_pnl():
    message = format_notification({
        "kind": "trade",
        "event": {
            "type": "POSITION_CLOSED", "symbol": "BTC/USDT", "side": "LONG",
            "entry": 100, "price": 105, "exit_type": "TP3",
            "outcome": "WIN", "realized_pnl": 1.2345,
            "time": "2026-11-28T12:00:00+00:00",
        },
    })
    for expected in (
        "پوزیشن بسته شد", "BTC/USDT", "LONG", "سودده",
        "ورود: 100 | خروج: 105", "TP3", "+1.2345 USDT",
        "2026-11-28T12:00:00+00:00", "معاملات واقعی خاموش",
    ):
        assert expected in message



def test_botkeep_telegram_menu_and_commands_hide_gold_when_disabled():
    from app.telegram_bot import _main_menu, build_telegram_application

    application = build_telegram_application("123456:TEST_TOKEN", "123456", enable_gold_price_report=False)
    registered_handlers = [handler for group in application.handlers.values() for handler in group]
    assert not any("goldprice" in getattr(handler, "commands", set()) for handler in registered_handlers)
    assert application.bot_data["enable_gold_price_report"] is False
    assert all(
        "طلا" not in button.text
        for row in _main_menu(False).keyboard
        for button in row
    )



def test_ifvg_filter_panel_exposes_all_switches_and_callback_handler():
    from app.telegram_bot import (
        IFVG_FILTER_LABELS, _ifvg_filter_keyboard, build_telegram_application,
    )
    from telegram.ext import CallbackQueryHandler

    keyboard = _ifvg_filter_keyboard()
    button_data = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    }
    expected = {f"ifvg_filter:{key}" for key in IFVG_FILTER_LABELS}
    assert {"use_engulf", "use_pin"}.issubset(IFVG_FILTER_LABELS)
    assert expected.issubset(button_data)

    application = build_telegram_application("123456:TEST_TOKEN", "123456", enable_gold_price_report=False)
    handlers = [handler for group in application.handlers.values() for handler in group]
    assert any(isinstance(handler, CallbackQueryHandler) for handler in handlers)
