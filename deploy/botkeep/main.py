"""Botkeep launcher: the crypto strategy evaluates confirmed 5-minute candles."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

configured = os.environ.get("TIMEFRAME_ENTRY")
if configured not in (None, "5m"):
    raise RuntimeError("Botkeep launcher is fixed to TIMEFRAME_ENTRY=5m.")
os.environ["TIMEFRAME_ENTRY"] = "5m"
# Botkeep is crypto-only: do not start the 18K gold price/bubble reporter.
os.environ["ENABLE_GOLD_PRICE_REPORT"] = "false"

from main import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
