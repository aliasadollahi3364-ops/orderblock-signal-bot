from datetime import datetime, timezone

import pytest

from app.fx_rate import NobitexUsdRate, UsdRate, format_signal_messages


def payload(price_riyal=950000, updated_ms=None):
    updated_ms = updated_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    return {"status": "ok", "lastTradePrice": str(price_riyal), "lastUpdate": updated_ms}


def test_parse_converts_nobitex_rial_quote_to_toman():
    assert NobitexUsdRate._parse(payload(950000)).toman == 95000


def test_parse_rejects_stale_orderbook():
    old_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - 10 * 60 * 1000
    with pytest.raises(ValueError, match="freshness"):
        NobitexUsdRate._parse(payload(updated_ms=old_ms))


def test_parse_rejects_failed_or_incomplete_response():
    with pytest.raises(ValueError, match="unsuccessful"):
        NobitexUsdRate._parse({"status": "failed"})
    with pytest.raises(ValueError, match="missing"):
        NobitexUsdRate._parse({"status": "ok"})


def test_signal_messages_are_separate_and_use_one_supplied_rate():
    rate = UsdRate(toman=95000, updated_at=datetime.now(timezone.utc))
    usd, toman = format_signal_messages("BTC/USDT", "BUY", 100000, 98000, 102000, 104000, 106000, rate)
    assert "قیمت ورود: 100000 USDT" in usd
    assert "قیمت استاپ: 98000 USDT" in usd
    assert "تیپی ۳: 106000 USDT" in usd
    assert "قیمت ورود: 9,500,000,000 تومان" in toman
    assert "قیمت استاپ: 9,310,000,000 تومان" in toman
    assert "تیپی ۳: 10,070,000,000 تومان" in toman
    assert " USDT" not in toman\n    assert "برای هر تتر" in toman


def test_signal_messages_omit_toman_when_rate_unavailable():
    usd, toman = format_signal_messages("BTC/USDT", "SELL", 100, 110, 90, 80, 70, None)
    assert "قیمت ورود: 100 USDT" in usd
    assert toman is None


def test_failed_request_is_cached_briefly(monkeypatch):
    import app.fx_rate as fx_rate
    service = NobitexUsdRate()
    calls = []

    def fail_request(*args, **kwargs):
        calls.append(1)
        raise TimeoutError("offline")

    monkeypatch.setattr(fx_rate.requests, "get", fail_request)
    assert service.get_rate() is None
    assert service.get_rate() is None
    assert len(calls) == 1
