"""Botkeep launcher: isolated SP2L HTF Spike -> confirmed 15m entry strategy."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# This launcher is Botkeep-only. HOKAS uses its own launcher and is not modified.
os.environ["TIMEFRAME_ENTRY"] = "15m"
os.environ["BOTKEEP_SP2L_ENGINE"] = "true"
os.environ["BOTKEEP_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_TT_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_SMART_MANY_IFVG_ENGINE"] = "false"
os.environ["BOTKEEP_TREND_TARGETS_ENGINE"] = "false"
os.environ["BOTKEEP_IFVG_H1_OB_ENGINE"] = "false"
os.environ["BOTKEEP_YEK_KIMCHI_ENGINE"] = "false"
os.environ["BOTKEEP_RSI_ENGINE"] = "false"

# HOKAS-only informational services remain disabled on Botkeep.
os.environ["ENABLE_GOLD_PRICE_REPORT"] = "false"
os.environ["ENABLE_CRYPTO_NEWS"] = "false"
os.environ["ENABLE_DXY"] = "false"

from main import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
