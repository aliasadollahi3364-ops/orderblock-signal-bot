from app.market_context import MarketContextState, _classify_news, _contains_term, _pct_change, _trend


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
