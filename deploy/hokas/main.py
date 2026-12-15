"""HOKAS launcher: the crypto strategy evaluates confirmed 15-minute candles."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

configured = os.environ.get("TIMEFRAME_ENTRY")
if configured not in (None, "15m"):
    raise RuntimeError("HOKAS launcher is fixed to TIMEFRAME_ENTRY=15m.")
os.environ["TIMEFRAME_ENTRY"] = "15m"
# Enable the optional crypto news and DXY context module on HOKAS only.
os.environ.setdefault("ENABLE_CRYPTO_NEWS", "true")
os.environ.setdefault("ENABLE_DXY", "true")

from main import main  # noqa: E402

if __name__ == "__main__":
    asyncio.run(main())
