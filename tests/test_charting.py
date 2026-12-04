from app.charting import make_signal_chart


def test_signal_chart_accepts_line_only_rsi_divergence_overlay():
    rows = [
        [0, 100, 102, 99, 101, 10],
        [900000, 101, 103, 100, 102, 12],
        [1800000, 102, 104, 101, 103, 13],
    ]
    chart = make_signal_chart(
        rows, "BTC/USDT", "BUY", 103, 99, 104, 105, 106,
        divergence_lines=((0, 100.5, 1800000, 99.5, "BULLISH"),),
    )
    assert chart.read(8) == b"\\x89PNG\\r\\n\\x1a\\n"
