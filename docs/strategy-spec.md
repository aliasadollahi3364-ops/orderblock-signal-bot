# Strategy implementation specification

Source of truth: user-supplied Pine Script v6, titled WEEX 4H OB + Trendline + SMA200 (5m/15m).

- Only confirmed 4H candles create/invalidate OBs and update the 4H SMA.
- 4H BOS quality: ATR(14), body >= prior 10-bar average body * 1.20 and >= ATR * 0.65; BOS close displacement >= ATR * 0.10; source opposite candle range <= its ATR * 2.50.
- 4H pivots 3/3; opposite candle search 12; max stored OB 200.
- Entries are evaluated only on confirmed candles of the configured entry timeframe (5m or 15m). Entry pivots remain 3/3 and ATR remains 7, matching the Pine inputs.
- ORDER_BLOCK path uses OB touch/freshness, CHoCH and retest/confirmation filters.
- TRENDLINE path requires three confirmed 15m pivots, a close breakout, and a post-break pullback/confirmation candle. The broken trendline must be within 1.0 ATR of an active, unused, same-direction 4H OB scoring at least 70/100. The pullback/confirmation candle must retest both the broken line and that same OB (within 0.35 ATR). The selected OB is attached to and consumed by the resulting signal. No OB or no retest means no trendline entry.
- Both methods use the 4H SMA200 gates enabled in the source. Trendline OB proximity defaults to 1.0 ATR and OB retest tolerance to 0.35 ATR. ORDER_BLOCK uses useSMA200Filter; TRENDLINE uses useSMA200TrendlineFilter.
- Defaults retained: trend filter ON, SL buffer 2.0 ATR, riskReward 2.5, riskPercent 1.0, OB-boundary stop ON, trailing OFF, trailing ATR multiplier 1.5.
- Trendline stop is the latest opposite 15m pivot +/- ATR * 2.0. OB stop uses the OB boundary and opposite pivot with the same buffer.
- Pine has one 2.5R target. The separate demo ledger remains unchanged by prior agreement: fixed $100 starting balance, $5 margin, 5x leverage, partial demo targets 1R/2R/3R and BE/trailing ledger behavior. These are demo-account bookkeeping rules, not Pine signal parameters.
- The small 10-symbol Pine table is not the bot universe. The bot keeps its WEEX two-stage market scanner.
- Demo only: public market data; no private account endpoints and no real orders.


## Adaptive entry-timeframe scan scheduling

- The main scanner uses the nearest active, unused 4H order block with score >= the configured minimum and measures distance in 4H ATR units.
- At <= 0.75 ATR, strategy evaluation runs on every newly closed entry-timeframe candle.
- Above 0.75 and <= 1.5 ATR, it runs every 2 entry candles.
- Above 1.5 ATR, or when no qualifying active OB exists, it runs every 4 entry candles.
- Therefore the intervals are 5/10/20 minutes on the 5m launcher and 15/30/60 minutes on the 15m launcher.
- The supplied Pine script scales the reversal-confirmation and trendline-pullback maximum wait counts by 3 on 5m, preserving the corresponding elapsed wait duration. Other Pine inputs, including pivot and ATR lengths, remain unchanged.
- When a symbol moves into a higher-priority distance tier, its next strategy scan is accelerated according to the new interval.
- All manually selected symbols remain in the universe. Pending setup and open demo-position management continue independently on every scanner cycle.
- The standalone radar polling task is removed; the same main-scanner 4H screening refreshes the informational /radar watchlist. This changes scan scheduling only, not entry/exit rules. Live trading remains disabled.
