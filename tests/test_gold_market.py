from datetime import datetime, timezone

from app.gold_market import GoldMarket, estimate_bubble_toman


def test_18k_bubble_is_subtracted_from_market_price_without_changing_market_price():
    market_price = 28_000_000.0
    usd_toman = 1_000_000.0
    intrinsic_price = 27_200_000.0
    ounce_usd = intrinsic_price * 31.1034768 / (usd_toman * 0.75)
    market = GoldMarket(
        price_toman=market_price,
        updated_at=datetime.now(timezone.utc),
        usd_toman=usd_toman,
        ounce_usd=ounce_usd,
    )

    bubble = estimate_bubble_toman(market)

    assert round(bubble) == 800_000
    assert round(market.price_toman - bubble) == 27_200_000
    assert market.price_toman == market_price


def test_bubble_is_unavailable_without_fx_or_ounce_data():
    market = GoldMarket(
        price_toman=28_000_000,
        updated_at=datetime.now(timezone.utc),
        usd_toman=None,
        ounce_usd=2_000,
    )
    assert estimate_bubble_toman(market) is None
