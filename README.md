# Order Block Signal Bot

A Telegram-connected, web-managed **demo trading** bot for WEEX market data.

## Safety scope

- Demo trading only; no live orders are sent to WEEX.
- Initial demo balance: **$100**.
- Margin per trade: **$5**.
- Leverage: **5x** (nominal position value: **$25**).

## Strategy source of truth

The crypto scanner ports `WEEX_OrderBlock_Trendline_Improved_v6.pine` and processes confirmed 4H and 15m candles only. It scans only symbols manually added by the user in Telegram.

- **4H OB quality:** BOS 25 points, displacement 20, volume 0–15, freshness 15, FVG 10 and 4H SMA200 alignment 15; the default minimum accepted score is 70/100.
- **Independent OB entry:** optional initial-touch/freshness checks, mandatory 15m CHoCH/BOS, a later retest of the OB zone, then a confirming candle.
- **Liquidity sweep:** a wick crosses the OB edge and the candle closes back inside the zone; entry waits for a later confirmation candle. The stop is placed beyond the sweep extreme.
- **Independent trendline entry:** three confirmed pivots validate the line; a candle must close beyond it, then price must pull back to the line and a confirming candle must close in the breakout direction. No OB or CHoCH is required for this route.
- The OB and trendline routes use their respective 4H SMA200 settings. RSI divergence remains informational and does not block entries.
- **Independent RSI + Bollinger entry:** on a confirmed 15m candle, RSI must first reach an extreme (default oversold 23 / overbought 69), then the smoothed RSI must cross the SMA middle line of the RSI Bollinger calculation. Defaults: RSI 14, EMA smoothing 5, signal EMA 9, Bollinger middle 20.
- **RSI OB gate:** enabled by default; only active, unused, direction-matched 4H OBs with score >= 70 and within 0.50 × the 15m ATR qualify. 4H trend alignment is also required by default. This filter can be switched off in `/strategy`.
- **RSI risk:** shared 1% account-risk sizing; default stop is 14-period ATR × 1.5 (also supports signal-candle or fixed-percent stops); RSI final target is 5R. The demo ledger manages the same staged 1R / 2R / final-R targets as other strategy entries.
- One open position per symbol. If RSI and OB/trendline signal together in the same direction, only one entry is recorded; opposing signals on the same candle are ignored.
- No limit-entry orders are created. Entries are recorded directly in the internal demo account. Do not merge older bot strategies or add filters absent from the supplied Pine source.

## Demo trade management

- TP1 at 1R: close 33% of the position.
- TP2 at 2R: close 33% of the position.
- TP3 at 3R: close the remainder.
- After TP1, move stop loss to entry.
- After TP2, move stop loss to TP1.
- Record realized P&L and publish trade events to Telegram and the read-only API.

## Persistence

The internal demo ledger is stored in SQLite at `DATABASE_PATH` (default `./data/demo.sqlite3`). The account balance, every position (including partial-target flags, remaining quantity, moved stop and realized P&L), and the event history are committed in a single SQLite transaction. State is restored before the scanner starts.

On a hosting provider, the database file must live on a persistent disk/volume. A normal ephemeral filesystem can still lose the database when the service is replaced or redeployed. Back up the database file periodically.

## Scanner and market data

- Public-only CCXT market data for active linear USDT perpetual markets.
- Two-stage scanner: rank up to 500 markets, then evaluate up to 60 markets with active 4H OBs using both 15m entry methods.
- Liquidity ranking currently uses 24h quote volume and bid/ask spread; exchange-wide order-book depth ranking is not implemented.
- Live WEEX responses and candle-by-candle TradingView parity still require verification.

## Run locally

Install dependencies with `pip install -r requirements.txt`, copy `.env.example` to `.env`, and start with `python main.py`. Set Telegram credentials to enable Telegram polling. Never commit secrets.

## Status

The project includes the strategy engine, demo ledger, two-stage scanner, read-only API, basic Telegram commands, and SQLite persistence. Automated tests and live WEEX verification must be run before relying on it. No live trading functionality is implemented.

## Independent liquidity-sweep strategy

The supplied `مناطق ورود نقدینگی` Pine v6 indicator is implemented as a separate scanner in `app/liquidity.py`. It reads only the user's manually selected WEEX symbols. Entry logic runs on **15-minute candles**; the enabled-by-default EMA 50 direction filter is calculated from the latest fully closed **1-hour candle** (above EMA: buys only; below EMA: sells only; missing hourly EMA: no entry). Defaults also include a disabled session filter, 5-bar pivots, 20 stored liquidity levels, a mandatory pullback candle followed by a separate confirmation candle within an 8-bar window, 0.15 ATR pullback tolerance, 10-bar signal cooldown, ATR 14, stop at 1.5 ATR and one take-profit at 3R. The optional session filter uses Tokyo, London and New York local time zones with daylight-saving changes.

This scanner has its own SQLite namespace and demo ledger; it does not write to the original OB/trendline account tables. Its demo starts at 100 USDT and reserves 5 USDT margin per position at 5x leverage (25 USDT notional). Each position has one stop and one take-profit, with stop priority if both levels are touched in the same candle. No exchange order endpoint is used.

Telegram controls: `/liquidity`, `/liquidity on|off`, `/liquidity ema on|off`, and `/liquidity session on|off`.


### گزارش عملکرد حساب‌های دمو

دستورهای `/panel` و `/stats` عملکرد حساب استراتژی اصلی (اردربلاک/خط روند) و حساب مستقل جمع‌آوری نقدینگی را جداگانه نمایش می‌دهند: تعداد معاملات بسته‌شده، سودده، ضررده و سربه‌سر، درصد برد، مجموع سود، مجموع ضرر و سود/زیان خالص. پس از بسته‌شدن کامل هر پوزیشن نیز گزارش نهایی همان معامله و آمار به‌روزشده در تلگرام ارسال می‌شود؛ رسیدن به TP1 یا TP2 به‌تنهایی به‌عنوان بسته‌شدن کامل گزارش نمی‌شود. معاملات واقعی همچنان غیرفعال‌اند.
