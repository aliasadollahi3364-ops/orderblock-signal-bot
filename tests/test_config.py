import pytest

from app.config import Settings


def test_demo_only_is_the_default_and_weex_public_market_data_is_allowed():
    settings = Settings(_env_file=None)

    assert settings.exchange_id == "weex"
    assert settings.live_trading_enabled is False
    assert settings.enable_gold_price_report is True
    settings.assert_demo_only()


def test_demo_only_guard_rejects_live_trading_even_when_explicitly_enabled():
    settings = Settings(_env_file=None, live_trading_enabled=True)

    with pytest.raises(RuntimeError, match="demo-only"):
        settings.assert_demo_only()


def test_demo_only_guard_rejects_non_weex_exchange_adapter():
    settings = Settings(_env_file=None, exchange_id="binance")

    with pytest.raises(RuntimeError, match="Only the WEEX public market-data adapter"):
        settings.assert_demo_only()


def test_entry_timeframe_supports_only_five_and_fifteen_minutes():
    assert Settings(_env_file=None, timeframe_entry="5m").timeframe_entry_ms == 5 * 60 * 1000
    assert Settings(_env_file=None, timeframe_entry="15m").timeframe_entry_ms == 15 * 60 * 1000
