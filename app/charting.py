"""Lightweight PNG candlestick chart for Telegram, using Pillow."""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO

from PIL import Image, ImageDraw


def make_signal_chart(rows, symbol: str, side: str, entry: float, stop: float,
                      tp1: float, tp2: float, tp3: float,
                      entry2: float | None = None, tp1_2: float | None = None,
                      tp2_2: float | None = None, tp3_2: float | None = None,
                      divergence_lines: tuple = ()) -> BytesIO:
    bars = [r for r in rows if len(r) >= 5 and float(r[2]) > 0 and float(r[3]) > 0]
    bars = bars[-70:]
    if not bars:
        raise ValueError("No candle data for chart")
    width, height = 1100, 720
    left, right, top, bottom = 90, 1040, 100, 630
    image = Image.new("RGB", (width, height), "#101820")
    draw = ImageDraw.Draw(image)
    prices = [float(r[i]) for r in bars for i in (2, 3)] + [entry, stop, tp1, tp2, tp3]
    prices.extend(value for value in (entry2, tp1_2, tp2_2, tp3_2) if value is not None)
    for line in divergence_lines:
        if len(line) >= 5:
            prices.extend((float(line[1]), float(line[3])))
    lo, hi = min(prices), max(prices)
    pad = max((hi - lo) * 0.08, abs(hi) * 0.0005)
    lo, hi = lo - pad, hi + pad
    def y(price):
        return int(bottom - (price - lo) / (hi - lo) * (bottom - top))
    draw.text((left, 25), f"{symbol}  |  {side}  |  15m Order Block signal", fill="white")
    colors = [("#26c281" if side == "BUY" else "#ef5350")]
    n = len(bars)
    step = (right - left) / n
    for i, row in enumerate(bars):
        x = int(left + (i + 0.5) * step)
        op, high, lowp, close = map(float, row[1:5])
        color = "#26c281" if close >= op else "#ef5350"
        draw.line((x, y(high), x, y(lowp)), fill=color, width=3)
        y1, y2 = sorted((y(op), y(close)))
        draw.rectangle((x - max(2, int(step * .28)), y1, x + max(2, int(step * .28)), max(y1 + 2, y2)), fill=color)
    levels = [("ENTRY", entry, "#ffffff"), ("STOP", stop, "#ff5252")]
    if tp1 == tp2 == tp3:
        levels.append(("TP", tp1, "#00c853"))
    else:
        levels.extend([
            ("L1 TP1", tp1, "#00c853"), ("L1 TP2", tp2, "#00c853"),
            ("L1 TP3", tp3, "#00c853"),
        ])
    if entry2 is not None:
        levels.append(("L2 ENTRY", entry2, "#ffd54f"))
        second_targets = (
            tp1_2 if tp1_2 is not None else tp1,
            tp2_2 if tp2_2 is not None else tp2,
            tp3_2 if tp3_2 is not None else tp3,
        )
        if second_targets[0] == second_targets[1] == second_targets[2]:
            levels.append(("L2 TP", second_targets[0], "#80cbc4"))
        else:
            levels.extend([
                ("L2 TP1", second_targets[0], "#80cbc4"),
                ("L2 TP2", second_targets[1], "#80cbc4"),
                ("L2 TP3", second_targets[2], "#80cbc4"),
            ])
    timestamp_x = {int(row[0]): int(left + (i + 0.5) * step) for i, row in enumerate(bars)}
    for line in divergence_lines:
        if len(line) < 5:
            continue
        start_time, start_price, end_time, end_price, direction = line[:5]
        if int(start_time) not in timestamp_x or int(end_time) not in timestamp_x:
            continue
        line_color = "#26c281" if direction == "BULLISH" else "#e040fb"
        draw.line((timestamp_x[int(start_time)], y(float(start_price)),
                   timestamp_x[int(end_time)], y(float(end_price))),
                  fill=line_color, width=3)
    for label, price, color in levels:
        yy = y(price)
        draw.line((left, yy, right, yy), fill=color, width=2)
        draw.text((right - 80, max(top, yy - 18)), f"{label} {price:g}", fill=color)
    out = BytesIO()
    image.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out
