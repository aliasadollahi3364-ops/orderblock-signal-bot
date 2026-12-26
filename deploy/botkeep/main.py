"""Botkeep launcher: IFVG Sniper + Valid H1 Order Block on confirmed 15m candles."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# This deployment is intentionally isolated from HOKAS.
# Force Botkeep to use only the supplied IFVG Sniper + Valid H1 Order Block strategy.
os.environ["TIMEFRAME_ENTRY"] = "15m"
os.environ["BOTKEEP_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_TT_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_SMART_MANY_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_TREND_TARGETS_ENGINE"] = "false"
os.environ["BOTKEEP_IFVG_H1_OB_ENGINE"] = "true"
os.environ["BOTKEEP_YEK_KIMCHI_ENGINE"] = "true"
os.environ["BOTKEEP_YEK_KIMCHI_INTERVAL_SECONDS"] = "30"
os.environ["BOTKEEP_IFVG_USE_IFVG"] = "true"
os.environ["BOTKEEP_IFVG_USE_OB_RETEST"] = "true"
os.environ["BOTKEEP_IFVG_USE_EMA"] = "false"
os.environ["BOTKEEP_IFVG_EMA_LENGTH"] = "200"
os.environ["BOTKEEP_IFVG_EMA_TIMEFRAME"] = "60"
os.environ["BOTKEEP_IFVG_TP1_PERCENT"] = "33"
os.environ["BOTKEEP_IFVG_TP2_PERCENT"] = "33"
os.environ["BOTKEEP_IFVG_OB_NEED_FVG"] = "true"
os.environ["BOTKEEP_IFVG_OB_NEED_SWEEP"] = "false"
os.environ["BOTKEEP_IFVG_SWEEP_LOOKBACK"] = "10"
os.environ["BOTKEEP_IFVG_OB_FIRST_ONLY"] = "true"
os.environ["BOTKEEP_RSI_ENGINE"] = "false"
os.environ["ENABLE_GOLD_PRICE_REPORT"] = "false"
# Keep HOKAS-only crypto news and DXY monitoring disabled here.
os.environ["ENABLE_CRYPTO_NEWS"] = "false"
os.environ["ENABLE_DXY"] = "false"

from main import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
