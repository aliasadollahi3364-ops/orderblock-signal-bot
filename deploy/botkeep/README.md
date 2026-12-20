# Botkeep — 15-minute IFVG Sniper Engine

This deployment runs the supplied **IFVG Sniper Entry Engine [trade_w_samet]** Pine Script v6 logic, translated to Python for confirmed 15-minute WEEX candles.

- Startup command: `python deploy/botkeep/main.py`
- Entry timeframe: **15m**, confirmed candles only
- FVG: three-candle bullish/bearish fair value gaps are stored in hidden memory
- IFVG: a stored FVG is inverted after a confirmed close breaks its far boundary
- Hidden FVG memory: 120 structures maximum; structures expire after 60 bars
- Quality filter: **Balanced**
  - Minimum gap size: 0.25 × ATR
  - Minimum formation-candle body/range: 0.50
  - Minimum formation-candle range: 0.60 × ATR
  - Clean-break buffer: 0.05 × ATR
- Entry: broken IFVG boundary (the Pine source's default "IFVG Line" / "Broken Boundary" settings)
- Stop loss: ATR(14) × 1.5
- TP1: 1R, closes 40% of initial position
- TP2: 2R, closes 30% of initial position
- TP3: 5R, closes the remaining 30%
- Only one open position per symbol; buy and sell IFVG inversions are supported
- Manual symbols only; demo-only; live trading disabled
- 18K gold report, crypto news and DXY monitoring disabled

The source Pine script's selectable single RR target is not used as a single exit.
The existing Botkeep demo ledger's staged 1R / 2R / 5R targets and 40% / 30% / 30%
position management are intentionally retained.

This is Botkeep-specific. The HOKAS launcher and its 15m OB/trendline engine are not changed.
The existing Botkeep SQLite database, manual symbol list, demo balance, open
positions, and Telegram environment credentials are retained. The old RSI/Bollinger
entry scanner is no longer selected or shipped as a Botkeep strategy. Do not delete
or replace the persistent data directory.
