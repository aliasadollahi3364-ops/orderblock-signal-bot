from app.sp2l_strategy import SP2LSetup, aggregate_hourly, evaluate_setup
from app.strategy_pine_v6 import Candle


def bar(ts, o, h, l, c, v=10.0):
    return Candle(ts, o, h, l, c, v)


def test_sp2l_bullish_zone_touch_then_engulfing_confirms_one_r_target():
    setup = SP2LSetup(
        timeframe="1h", priority=1, direction=1,
        zone_top=105.0, zone_bottom=100.0,
        stop_anchor=95.0, origin_timestamp=0, origin_index=20,
    )
    bars = [
        bar(3_600_000, 103.0, 104.0, 102.0, 103.5),  # zone touch
        bar(4_500_000, 103.0, 103.2, 101.5, 102.0),  # bearish
        bar(5_400_000, 101.0, 106.0, 100.5, 105.0),  # bullish engulf
    ]
    signal = evaluate_setup("BTC/USDT", bars, setup, tick_size=0.1)
    assert signal is not None
    assert signal.side == "BUY"
    assert signal.stop == 94.5
    assert signal.target == 115.5
    assert signal.risk_reward == 1.0


def test_sp2l_bearish_zone_touch_then_engulfing_confirms():
    setup = SP2LSetup(
        timeframe="4h", priority=4, direction=-1,
        zone_top=110.0, zone_bottom=105.0,
        stop_anchor=115.0, origin_timestamp=0, origin_index=20,
    )
    bars = [
        bar(14_400_000, 107.0, 108.0, 106.0, 107.5),
        bar(15_300_000, 107.0, 108.5, 106.8, 108.0),
        bar(16_200_000, 109.0, 115.5, 104.0, 105.0),
    ]
    signal = evaluate_setup("ETH/USDT", bars, setup, tick_size=0.1)
    assert signal is not None
    assert signal.side == "SELL"
    assert signal.stop == 115.5
    assert signal.target == 94.5


def test_sp2l_hourly_aggregation_requires_complete_aligned_buckets():
    rows = [
        [0, 10, 12, 9, 11, 1],
        [3_600_000, 11, 13, 10, 12, 2],
        [7_200_000, 12, 14, 11, 13, 3],
        [10_800_000, 13, 15, 12, 14, 4],
    ]
    bars = aggregate_hourly(rows, 4)
    assert len(bars) == 1
    assert (bars[0].open, bars[0].high, bars[0].low, bars[0].close, bars[0].volume) == (
        10, 15, 9, 14, 10
    )
