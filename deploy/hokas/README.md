# HOKAS — 15-minute bot

This folder is the dedicated HOKAS entrypoint. It starts the shared bot application with `TIMEFRAME_ENTRY=15m`.

- Startup command: `python deploy/hokas/main.py`
- Crypto strategy timeframe: **15m**
- Order Block context: **4h** (unchanged)
- Keep HOKAS existing `DATABASE_PATH` and persistent data as-is; do not copy the database from Botkeep.
- Keep Telegram credentials in HOKAS environment settings, never in Git.
- Live trading remains disabled.

The 15m strategy uses the original configured candle-count wait windows. The gold price/bubble report and TP management are unchanged.
