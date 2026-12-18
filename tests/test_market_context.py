from types import SimpleNamespace

import requests

import app.market_context as market_context
from app.market_context import (
    MarketContextState, _classify_news, _contains_term, _extract_ohlc_closes,
    _pct_change, _trend, fetch_dxy_snapshot,
)


def test_pct_change():
    assert round(_pct_change(101.0, 100.0), 4) == 1.0


def test_trend_direction():
    assert _trend([100.0, 100.1], 1) == "صعودی"
    assert _trend([100.0, 99.9], 1) == "نزولی"
    assert _trend([100.0, 100.01], 1) == "خنثی"


def test_short_ticker_terms_use_word_boundaries():
    assert _contains_term("ETH rises", "eth")
    assert not _contains_term("method rises", "eth")


def test_news_classification_is_heuristic():
    assert _classify_news("Bitcoin ETF approval", "") == ("مثبت", "زیاد")
    assert _classify_news("Crypto exchange hack", "") == ("منفی", "زیاد")


def test_news_deduplication():
    state = MarketContextState()
    first = [{"id": "a", "title": "old"}]
    assert state.update_news(first) == []
    second = [{"id": "a", "title": "old"}, {"id": "b", "title": "new"}]
    assert [item["id"] for item in state.update_news(second)] == ["b"]



def test_extract_ohlc_closes_accepts_dict_and_array_rows():
    assert _extract_ohlc_closes({"candles": [
        {"close": "100.5"}, {"c": 101}, [1, 2, 3, 4, "102"]
    ]}) == [100.5, 101.0, 102.0]


def test_dxy_uses_labelled_fallback_when_yahoo_fails(monkeypatch):
    def fake_get(url, **kwargs):
        if "query1.finance.yahoo.com" in url:
            response = SimpleNamespace(
                raise_for_status=lambda: (_ for _ in ()).throw(requests.HTTPError("404"))
            )
            return response
        if url == market_context.DXY_FALLBACK_URL:
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"mid": 105.5, "dayDiffPercent": -0.25},
            )
        if url == market_context.DXY_FALLBACK_OHLC_URL:
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"candles": [
                    {"close": 100}, {"close": 101}, {"close": 102},
                    {"close": 103}, {"close": 104},
                ]},
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(market_context.requests, "get", fake_get)
    snapshot = fetch_dxy_snapshot()
    assert snapshot["status"] == "ok"
    assert snapshot["price"] == 105.5
    assert snapshot["daily_change_pct"] == -0.25
    assert snapshot["trend_4h"] == "صعودی"
    assert "third-party" in snapshot["source"]



def test_dxy_last_success_is_returned_only_as_stale_when_refresh_fails(monkeypatch):
    market_context._LAST_DXY_SNAPSHOT = None
    state = {"quote_calls": 0}

    def fake_get(url, **kwargs):
        if "query1.finance.yahoo.com" in url:
            return SimpleNamespace(
                raise_for_status=lambda: (_ for _ in ()).throw(requests.HTTPError("404"))
            )
        if url == market_context.DXY_FALLBACK_URL:
            state["quote_calls"] += 1
            if state["quote_calls"] == 1:
                return SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {"mid": 105.5, "dayDiffPercent": 0.1},
                )
            return SimpleNamespace(
                raise_for_status=lambda: (_ for _ in ()).throw(requests.HTTPError("503"))
            )
        if url == market_context.DXY_FALLBACK_OHLC_URL:
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"candles": [
                    {"close": 100}, {"close": 101}, {"close": 102},
                    {"close": 103}, {"close": 104},
                ]},
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(market_context.requests, "get", fake_get)
    first = fetch_dxy_snapshot()
    second = fetch_dxy_snapshot()
    assert first["status"] == "ok"
    assert second["status"] == "stale"
    assert second["price"] == first["price"]
    assert second["stale_age_minutes"] >= 0
