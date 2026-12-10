# Botkeep — 5-minute bot

This folder is the dedicated Botkeep entrypoint. It starts the shared bot application with `TIMEFRAME_ENTRY=5m`.

- Startup command: `python deploy/botkeep/main.py`
- Crypto strategy timeframe: **5m**
- Order Block context: **4h** (unchanged)
- Pine 15m-equivalent wait windows are scaled by 3 on 5m candles, preserving their intended elapsed duration.
- Keep Botkeep existing `DATABASE_PATH` and persistent data as-is; do not copy the database from HOKAS.
- Keep Telegram credentials in Botkeep environment settings, never in Git.
- Live trading remains disabled.

The 18K gold price/bubble report is disabled for Botkeep. Crypto TP1/TP2/TP3 management is unchanged.
