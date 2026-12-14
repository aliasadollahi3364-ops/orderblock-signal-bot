# Botkeep — 15-minute RSI Entry Engine

This deployment uses the RSI Entry Engine ported from the user's `RSI Segnal.txt` Pine Script v6 source.

- Startup command: `python deploy/botkeep/main.py`
- Entry timeframe: **15m**, confirmed candles only
- RSI source: close; RSI length: 14; smoothing: None
- Long: RSI crosses back above 23
- Short: RSI crosses back below 80
- RSI EMA 9 signal line is informational only; it is not an entry filter
- Entry: confirmed candle close
- Stop loss: ATR(14) × 1.0
- TP1: 1R, closes 40% of the initial position
- TP2: 2R, closes 30% of the initial position
- TP3: 5R, closes the remaining 30%
- Same-candle stop/target ambiguity: stop-loss takes priority
- Manual symbols only; demo-only; live trading disabled
- 18K gold price/bubble report disabled

This is Botkeep-specific. The HOKAS launcher and strategy are not changed.
The existing Botkeep SQLite database, manual symbol list, demo balance, open
positions, pending setup records, and Telegram environment credentials are retained.
Do not delete or replace the persistent data directory.
