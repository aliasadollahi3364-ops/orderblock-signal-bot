# Botkeep — Unified Trend Targets + IFVG (15m)

Botkeep runs the uploaded **TT PRO + IFVG Sniper | Unified 3TP Engine** Pine Script v6 logic, ported to Python for confirmed 15-minute WEEX candles.

- Startup command: `python deploy/botkeep/main.py`
- Entry timeframe: **15m only**, confirmed candles only
- Engines: Trend Targets and IFVG, evaluated on the same candle stream
- Signal priority: Trend Targets takes priority over IFVG when both produce a trade signal on the same candle
- Shared state: one active demo trade per symbol across both engines; a signal from the other engine is blocked while that trade is open

## Trend Targets

- Custom three-colour baseline: Supertrend factor 4, ATR 7, WMA 25, EMA 18
- ADX/DMI filter: length 14, minimum ADX 27
- EMA confirmation: 50
- Volume: SMA 20 × 1.4
- Breakout lookback: 8
- Candle body ratio: minimum 0.55; close-position strength: 0.70
- Signal cooldown: 10 bars
- Pullback entry enabled: touch distance 0.25 ATR, maximum entry distance 0.50 ATR, maximum wait 12 bars
- Smart Range: 8-bar range, ATR 14, maximum width 3 ATR; a breakout requires confirmation by the following candle
- Trend stop: signal candle low/high offset by ATR(14) × 3.5

## IFVG

- Hidden FVG memory: 120 structures; maximum age: 60 bars
- Balanced filter: minimum gap 0.25 ATR, formation body/range 0.50, formation range 0.60 ATR, clean-break buffer 0.05 ATR
- Entry: broken IFVG boundary (Pine default)
- Trade direction: IFVG line at/above the three-colour baseline = BUY; below it = SELL
- IFVG stop: ATR(14) × 2.0

## Shared trade management

- TP1 = 1R; TP2 = 2R; TP3 = 3R
- TP1 and TP2 only mark milestones and send notifications; they do not reduce position size or move the stop
- Stop loss remains fixed throughout the trade
- SL closes the entire demo position; if SL and a target are touched in the same candle, SL takes priority
- If SL is not hit, TP3 closes the position
- Telegram notifications are sent for entry, TP1, TP2, SL and TP3

## Isolation and safety

- Manual WEEX symbols only; demo-only; no live order endpoint is called
- `LIVE_TRADING_ENABLED=true` is prohibited by startup validation
- Botkeep's 18K gold report, crypto news and DXY monitoring remain disabled
- Existing Botkeep SQLite data, selected symbols, demo balance and trade history are preserved
- Existing open positions from the previous Botkeep engine are managed with their existing ledger rules until they close; new entries wait until that symbol is free
- HOKAS has its own launcher and strategy selection. This Botkeep change does not alter HOKAS configuration or deployment.
