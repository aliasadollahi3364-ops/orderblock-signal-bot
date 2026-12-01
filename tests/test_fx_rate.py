from datetime import datetime, timezone

import pytest

from app.fx_rate import FreeMarketUsdRate


def test_parse_accepts_fresh_free_market_usd_rate_in_toman():
    service = FreeMarketUsdRate()
    payload = {"item": {
        "id": "usd", "unit": "IRT", "price": 300000, "stale": False,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
    }}
    assert service._parse(payload).toman == 300000


def test_parse_rejects_stale_rate():
    service = FreeMarketUsdRate()
    payload = {"item": {
        "id": "usd", "unit": "IRT", "price": 300000, "stale": True,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
    }}
    with pytest.raises(ValueError, match="stale"):
        service._parse(payload)


def test_parse_rejects_wrong_unit():
    service = FreeMarketUsdRate()
    payload = {"item": {
        "id": "usd", "unit": "IRR", "price": 3000000, "stale": False,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
    }}
    with pytest.raises(ValueError, match="toman"):
        service._parse(payload)


def test_format_price_shows_usdt_and_toman_when_rate_is_available(monkeypatch):
    service = FreeMarketUsdRate()
    rate = type("Rate", (), {
        "toman": 300000, "updated_at": datetime.now(timezone.utc),
    })()
    monkeypatch.setattr(service, "get_rate", lambda: rate)
    assert service.format_price(2) == "2 USDT | 600,000 تومان"


def test_format_price_falls_back_to_usdt_only_when_rate_unavailable(monkeypatch):
    service = FreeMarketUsdRate()
    monkeypatch.setattr(service, "get_rate", lambda: None)
    assert service.format_price(2) == "2 USDT"


def test_api_failure_is_backed_off_for_five_minutes(monkeypatch):
    import app.fx_rate as fx_rate

    service = FreeMarketUsdRate()
    calls = []

    def fail_request(*args, **kwargs):
        calls.append(1)
        raise TimeoutError("offline")

    monkeypatch.setattr(fx_rate.requests, "get", fail_request)
    assert service.get_rate() is None
    assert service.get_rate() is None
    assert len(calls) == 1
