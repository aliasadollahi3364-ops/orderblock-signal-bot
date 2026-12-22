# WEEX Order Block Signal Bot

A Telegram-connected, web-managed **demo-only** trading bot for WEEX market data.

## Kept features

The bot is intentionally limited to these strategy and market features:

1. **4H Order Block (OB) entries** (HOKAS strategy only)
   - Only active, unused OB zones that meet the configured minimum score are eligible.
   - The 4H trend direction and SMA200 filter must agree with the trade direction.
   - A 15m candle must touch the OB and close with a valid bullish/bearish reversal pattern (engulfing or pin bar).
   - Entry is confirmed only when a later 15m candle closes through the reversal candle's high/low.
2. **Trendline entries** (HOKAS strategy only)
   - Two confirmed 15m pivots define the valid trendline.
   - A confirmed candle close beyond the line arms a setup; it does not enter immediately.
   - A later candle must retest the broken line and close in the breakout direction.
   - A direction-aligned 4H OB must be nearby and the configured SMA200 filter must agree.
3. **RSI divergence** (HOKAS strategy only)
   - Bullish and bearish divergence are calculated and displayed on signal charts/notifications.
   - Divergence is informational only; it does not create an independent trade or block an OB/trendline entry.
4. **18K gold price and bubble report (HOKAS only)**
   - HOKAS fetches the current 18K gram price from NerkhAra. Botkeep disables this report at its dedicated launcher.
   - Reports the estimated bubble and the price after subtracting the bubble from the market price.
   - This is display-only: there is no independent gold entry, stop, target, or trade engine.
   - HOKAS sends the periodic Telegram report every two hours; `/goldprice` fetches the latest price on demand. Botkeep does not start the gold reporter.
5. **Trade targets**
   - Crypto demo positions use TP1, TP2 and TP3.
   - TP1 is 1R, TP2 is 2R, and TP3 follows the configured final risk/reward target.
   - Partial closes and stop movement are tracked in the demo ledger.

## Scanner and runtime support

- The crypto entry timeframe is configurable as `5m` or `15m` through `TIMEFRAME_ENTRY`; unsupported values are rejected.
- Dedicated launchers keep deployments separate: HOKAS uses `python deploy/hokas/main.py` (15m OB/trendline engine), while Botkeep uses `python deploy/botkeep/main.py` (15m unified Trend Targets + IFVG engine).
- HOKAS and Botkeep share application support code but select different strategy engines. Each hosting service retains its own SQLite database, manual symbols, demo account and history. Never copy one host's database into the other.

- Only manually selected WEEX symbols are scanned; the manual symbol list is persisted.
- The integrated 4H OB radar changes scan priority by distance to an eligible OB; it does not change entry rules.
- Market data is read from WEEX public endpoints. No live order is submitted.
- Telegram commands, the read-only FastAPI dashboard, SQLite persistence, charts, demo accounting, and trade notifications are operational support for the kept features.
- Existing demo positions and their history are preserved across restarts.

## Crypto news and DXY context (HOKAS)

- Public CoinDesk and Cointelegraph RSS headlines are polled every 5 minutes by default, filtered for crypto relevance, deduplicated during the process lifetime, and labeled with a simple keyword-based sentiment/impact hint.
- DXY is polled every 15 minutes by default from the Yahoo Finance `^DXY` index feed; if that exact index feed is unavailable, the bot reports unavailable rather than substituting a futures proxy. The snapshot includes daily change and 15m/1h/4h directional context.
- Telegram commands: `/news` shows recent crypto headlines; `/market` shows DXY context. New headlines and 4H DXY trend changes can generate Telegram notifications.
- Read-only API: `/api/news` and `/api/market-context`.
- News sentiment labels are heuristic headline hints, not verified market-impact analysis. News and DXY are informational only: they do not alter entry rules, block signals, or change TP/SL logic.
- Enabled by the HOKAS launcher only. Botkeep explicitly keeps both additions disabled. Settings: `ENABLE_CRYPTO_NEWS`, `ENABLE_DXY`, `NEWS_POLL_SECONDS`, `DXY_POLL_SECONDS`.

## Botkeep strategy: uploaded Trend Targets PRO Smart Range

Botkeep runs only the uploaded **Trend Targets PRO - Smart Range** Pine v6 strategy, ported to Python:
- Three-colour baseline: Supertrend bands (factor 12, ATR 90), WMA 40, EMA 14.
- Trend direction from baseline slope crossovers.
- Strict confirmation: DMI/ADX(14), ADX above 23, EMA50, volume above SMA20 × 1.2, and 5-candle breakout.
- Smart Range: current-timeframe 8-candle range, ATR14 width cap of 3.0 ATR, breakout followed by next-candle confirmation.
- Entry at confirmed candle close. Stop: candle low/high ± ATR14 × 5.
- Targets: TP1 = 0.5R, TP2 = 1R, TP3 = 1.5R. TP1/TP2 are milestone notifications; stop remains fixed; TP3 closes the demo position. SL wins same-candle conflicts.
- Botkeep does not use the previous IFVG/FVG, Order Block, trendline, RSI or Bollinger entry engines.

## Safety and defaults

- Demo trading only. `LIVE_TRADING_ENABLED=true` is rejected at startup.
- Default demo balance: **100 USDT**.
- Default margin per trade: **5 USDT**.
- Default leverage: **5x**.
- HOKAS retains its independent configured strategy. Botkeep runs only the supplied IFVG Sniper + Valid H1 Order Block strategy.
- Botkeep does not run the previous RSI/Bollinger entry engine or the separate legacy OB/trendline scanner.

## Persistence

The internal demo ledger and scanner settings are stored in SQLite at `DATABASE_PATH` (default `./data/demo.sqlite3`). On a hosting provider, the database must live on persistent storage. Back up the database file periodically.

## Run locally

Install dependencies with `pip install -r requirements.txt`, copy `.env.example` to `.env`, and start with `python main.py`. Set Telegram credentials to enable Telegram polling. Never commit secrets.

Automated tests and live WEEX candle-by-candle parity must be checked before relying on the bot.
