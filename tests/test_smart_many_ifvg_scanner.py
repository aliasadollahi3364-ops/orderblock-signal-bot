import math

import pytest

from app.demo import DemoAccount, Side
from app.runtime import runtime
from app.strategy_pine_v6 import Candle
from app.storage import SQLiteStore
from app.smart_many_ifvg_scanner import (
    FILTER_MODE, METHOD, TIMEFRAME, TP_RR, TP1_FRACTION, TP2_FRACTION, SL_MODE, SL_PIVOT_LENGTH, SL_LOOKBACK, SL_BUFFER_TICKS,
    FVG, OBState, SymbolState, IFVGH1OBScanner, _atr, _confirmed_h1,
    _dmi, _quality, _rsi, _update_ob, _ema_filter_value, _ccxt_timeframe,
)


def candles(count=180, start=0, step=900_000):
    out=[]
    price=100.0
    for i in range(count):
        delta=0.12 if i%3 else -0.04
        op=price
        cl=price+delta
        out.append(Candle(start+i*step,op,max(op,cl)+0.25,min(op,cl)-0.2,cl,1000+i))
        price=cl
    return out


def test_scanner_is_fixed_to_confirmed_15m():
    scanner=IFVGH1OBScanner(object(),timeframe="15m")
    assert scanner.timeframe==TIMEFRAME=="15m"
    with pytest.raises(ValueError):
        IFVGH1OBScanner(object(),timeframe="5m")


def test_botkeep_risk_defaults_are_preserved():
    assert FILTER_MODE=="متعادل"
    assert METHOD=="IFVG_H1_OB"
    assert SL_MODE == "خودکار"
    assert (SL_PIVOT_LENGTH, SL_LOOKBACK, SL_BUFFER_TICKS) == (5, 20, 5)
    assert TP_RR==(1.0,2.0,5.0)
    assert TP1_FRACTION == pytest.approx(0.40)
    assert TP2_FRACTION == pytest.approx(0.30)
    assert _quality("متعادل")== (0.25,0.50,0.60,0.05)
    assert _quality("سخت‌گیرانه")== (0.40,0.60,0.85,0.10)


def test_atr_rsi_and_dmi_produce_values():
    history=candles()
    assert math.isfinite(_atr(history,14)[-1])
    assert math.isfinite(_rsi([x.close for x in history],14)[-1])
    plus,minus,adx=_dmi(history,14)
    assert math.isfinite(plus[-1]) and math.isfinite(minus[-1]) and math.isfinite(adx[-1])


def test_only_complete_hourly_bars_are_aggregated():
    history=candles(10)
    hourly=_confirmed_h1(history)
    assert len(hourly)==2
    assert hourly[0].timestamp==0
    assert hourly[0].volume==sum(x.volume for x in history[:4])


def test_h1_order_block_invalidates_on_close_through_zone():
    state=OBState(bull_top=105.0,bull_bot=100.0,bull_start=0,bull_age=2)
    h1=candles(3,start=0,step=3_600_000)
    h1[2]=Candle(7_200_000,99,101,98,99,100)
    atr=[1.0,1.0,1.0]
    _update_ob(state,h1,atr,2)
    assert state.bull_top is None and state.bull_bot is None


def test_fvg_inversion_requires_h1_order_block_and_filters():
    scanner=IFVGH1OBScanner(object())
    state=SymbolState()
    # A bearish FVG is inverted upward only when close exceeds its top.
    state.fvgs=[FVG(top=101,bottom=100,direction=-1,age=0,
                    gap_atr=0.5,body_ratio=0.7,range_atr=0.8)]
    history=candles(30)
    history[-1]=Candle(history[-1].timestamp,100,103,99,102,1000)
    state.bars=history
    no_ob=OBState()
    atrs=_atr(history,14)
    rsi_values=_rsi([x.close for x in history],14)
    _,_,adx_values=_dmi(history,14)
    signal=scanner._signal_on_bar(state,len(history)-1,no_ob,True,atrs,rsi_values,adx_values)
    assert signal is None


def test_open_demo_uses_three_pine_targets_and_staged_stop(monkeypatch):
    account=DemoAccount(initial_balance=1000,margin_per_trade=10,leverage=5,fee_rate=0)
    monkeypatch.setattr(runtime,"account",account)
    monkeypatch.setattr(runtime,"closed_trade_events",[])
    monkeypatch.setattr(runtime,"persist_demo_state",lambda:None)
    notices=[]
    scanner=IFVGH1OBScanner(object(),notify=notices.append)
    signal={"direction":1,"entry":100.0,"stop":98.5,"tp1":101.5,
            "tp2":103.0,"tp3":104.5,"source":"IFVG + VALID H1 ORDER BLOCK"}
    assert scanner._open("BTC/USDT",signal,"2026-12-22T00:00:00+00:00")
    pos=account.get_open_position("BTC/USDT",METHOD)
    assert (pos.tp1,pos.tp2,pos.tp3)==(101.5,103.0,104.5)

    scanner._manage("BTC/USDT",Candle(1,101.6,102,101.5,101.8,100),"2026-12-22T00:15:00+00:00")
    assert pos.tp1_done and pos.stop==pos.entry
    scanner._manage("BTC/USDT",Candle(2,102,103.5,101.7,103.2,100),"2026-12-22T00:30:00+00:00")
    assert pos.tp2_done and pos.stop==pos.tp1
    scanner._manage("BTC/USDT",Candle(3,103.5,105,103.2,104.8,100),"2026-12-22T00:45:00+00:00")
    assert pos.closed and pos.tp3_done
    final_messages = [message for message in notices if "📊 نتیجه نهایی معامله" in message]
    assert len(final_messages) == 1
    assert "برآیند خالص" in final_messages[0]
    # 10% equity notional gives qty=1 here; weighted 1R/2R/3R exits at 40%/30%/30% realize 2.85 USDT.\n    assert pos.quantity_initial == pytest.approx(1.0)\n    assert pos.realized_pnl == pytest.approx(2.85)\n    assert "+2.8500 USDT" in final_messages[0]\n    assert account.balance == pytest.approx(1002.85)



def test_ema_uses_previous_completed_candle_and_pine_timeframes():
    rows = [
        [0, 10, 11, 9, 10, 100],
        [900_000, 20, 21, 19, 20, 100],
        [1_800_000, 30, 31, 29, 30, 100],
    ]
    assert _ema_filter_value(rows, 900_000, "15", 1) == 10
    assert _ema_filter_value(rows, 1_800_000, "15", 1) == 20
    assert _ccxt_timeframe("15") == "15m"
    assert _ccxt_timeframe("60") == "1h"
    assert _ccxt_timeframe("D") == "1d"


def test_h1_order_block_retest_generates_buy_after_touch_and_rejection():
    scanner = IFVGH1OBScanner(object())
    history = [
        Candle(i * 900_000, 100.0, 103.0, 97.0, 100.5, 1000)
        for i in range(30)
    ]
    history[-2] = Candle(history[-2].timestamp, 102.0, 103.0, 100.5, 101.0, 1000)
    history[-1] = Candle(history[-1].timestamp, 100.5, 104.0, 100.2, 103.0, 1000)
    state = SymbolState(bars=history)
    ob = OBState(bull_top=102.0, bull_bot=100.0, bull_start=12345, bull_age=2, bull_score=87.0)
    atrs = [1.0] * len(history)
    rsi_values = [50.0] * len(history)
    adx_values = [30.0] * len(history)

    first = scanner._signal_on_bar(
        state, len(history)-2, ob, False, atrs, rsi_values, adx_values
    )
    assert first is None
    assert state.bull_touched

    second = scanner._signal_on_bar(
        state, len(history)-1, ob, True, atrs, rsi_values, adx_values
    )
    assert second is not None
    assert second["direction"] == 1
    assert second["source"] == "H1 ORDER BLOCK RETEST"
    assert second["ob_score"] == pytest.approx(87.0)
    assert not state.bull_touched


def test_ob_candle_confirmation_switches_can_be_disabled_independently(monkeypatch):
    scanner = IFVGH1OBScanner(object())
    history = [
        Candle(i * 900_000, 100.0, 103.0, 97.0, 100.5, 1000)
        for i in range(30)
    ]
    # A bullish OB rejection that is not an engulfing candle or pin bar.
    history[-2] = Candle(history[-2].timestamp, 101.0, 103.0, 100.5, 101.5, 1000)
    history[-1] = Candle(history[-1].timestamp, 102.0, 104.0, 101.0, 103.0, 1000)
    state = SymbolState(bars=history)
    ob = OBState(bull_top=102.0, bull_bot=100.0, bull_start=12345, bull_age=2)
    atrs = [1.0] * len(history)
    rsi_values = [50.0] * len(history)
    adx_values = [30.0] * len(history)

    monkeypatch.setattr("app.smart_many_ifvg_scanner.runtime.ifvg_settings", {
        **runtime.ifvg_settings, "use_engulf": False, "use_pin": False,
    })
    first = scanner._signal_on_bar(
        state, len(history)-2, ob, False, atrs, rsi_values, adx_values
    )
    assert first is None
    second = scanner._signal_on_bar(
        state, len(history)-1, ob, True, atrs, rsi_values, adx_values
    )
    assert second is not None and second["direction"] == 1



def test_same_signal_on_same_candle_is_not_opened_or_notified_twice(tmp_path, monkeypatch):
    account = DemoAccount(initial_balance=1000, margin_per_trade=10, leverage=5, fee_rate=0)
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "storage", SQLiteStore(str(tmp_path / "signals.db")))
    monkeypatch.setattr(runtime, "seen_signal_ids", set())
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    notices = []
    scanner = IFVGH1OBScanner(object(), notify=notices.append)
    signal = {
        "direction": 1, "entry": 100.0, "stop": 98.5,
        "tp1": 101.5, "tp2": 103.0, "tp3": 104.5,
        "source": "IFVG + VALID H1 ORDER BLOCK",
    }
    when = "2026-12-22T12:15:00+00:00"

    assert scanner._open("BTC/USDT", signal, when) is True
    assert scanner._open("BTC/USDT", signal, when) is False
    assert len(notices) == 1
    assert len(account.open_positions) == 1


def test_signal_claim_survives_storage_recreation(tmp_path):
    database = str(tmp_path / "signals.db")
    first = SQLiteStore(database)
    signal_id = "stable-signal-id"
    assert first.claim_signal_notification(signal_id, "2026-12-22T12:15:00+00:00") is True
    assert first.claim_signal_notification(signal_id, "2026-12-22T12:15:00+00:00") is False

    restarted = SQLiteStore(database)
    assert restarted.claim_signal_notification(signal_id, "2026-12-22T12:15:00+00:00") is False



def test_failed_demo_open_retries_without_repeating_signal_notification(tmp_path, monkeypatch):
    account = DemoAccount(initial_balance=1000, margin_per_trade=10, leverage=5, fee_rate=0)
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "storage", SQLiteStore(str(tmp_path / "retry.db")))
    monkeypatch.setattr(runtime, "seen_signal_ids", set())
    monkeypatch.setattr(runtime, "opened_signal_ids", set())
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    notices = []
    scanner = IFVGH1OBScanner(object(), notify=notices.append)
    signal = {
        "direction": 1, "entry": 100.0, "stop": 98.5,
        "tp1": 101.5, "tp2": 103.0, "tp3": 104.5,
        "source": "IFVG + VALID H1 ORDER BLOCK",
    }
    when = "2026-12-22T13:15:00+00:00"
    original_open = account.open_position
    attempts = {"count": 0}

    def fail_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ValueError("Insufficient free demo margin.")
        return original_open(*args, **kwargs)

    monkeypatch.setattr(account, "open_position", fail_once)
    assert scanner._open("BTC/USDT", signal, when) is False
    assert len(notices) == 1
    assert not account.open_positions

    assert scanner._open("BTC/USDT", signal, when) is True
    assert len(notices) == 1  # retry must not duplicate the original signal alert
    assert len(account.open_positions) == 1

    assert scanner._open("BTC/USDT", signal, when) is False
    assert attempts["count"] == 2

def test_ifvg_diagnostics_count_inversion_and_missing_near_ob(monkeypatch):
    scanner = IFVGH1OBScanner(object())
    history = candles(30)
    history[-1] = Candle(history[-1].timestamp, 100, 103, 99, 102, 1000)
    state = SymbolState(
        bars=history,
        fvgs=[FVG(top=101, bottom=100, direction=-1, age=0,
                  gap_atr=0.5, body_ratio=0.7, range_atr=0.8)],
    )
    atrs = _atr(history, 14)
    rsi_values = [50.0] * len(history)
    adx_values = [30.0] * len(history)
    diagnostics = {}
    monkeypatch.setattr("app.smart_many_ifvg_scanner.runtime.ifvg_settings", {
        **runtime.ifvg_settings, "use_near_ob": True, "near_ob": True,
        "use_rsi": False, "use_adx": False, "use_quality_filter": True,
        "use_ifvg": True, "use_ob_retest": False,
    })
    signal = scanner._signal_on_bar(
        state, len(history) - 1, OBState(), True,
        atrs, rsi_values, adx_values, diagnostics=diagnostics,
    )
    assert signal is None
    assert diagnostics["atr_ready"] == 1
    assert diagnostics["ifvg_inversions"] == 1
    assert diagnostics["ifvg_distance_rejected"] == 1


def test_bos_selects_highest_scored_opposing_candle_not_nearest(monkeypatch):
    history = [
        Candle(i*3_600_000, 100.0, 101.0, 99.0, 100.0, 100.0)
        for i in range(40)
    ]
    # Recent candidate: weak body and oversized zone.
    history[38] = Candle(38*3_600_000, 101.0, 101.1, 99.1, 100.9, 100.0)
    # Older candidate: strong body, compact zone and high relative volume.
    history[35] = Candle(35*3_600_000, 100.20, 100.22, 100.02, 100.02, 2000.0)
    # Confirmed close through the previously identified swing high.
    history[39] = Candle(39*3_600_000, 110.5, 112.5, 110.2, 112.0, 1000.0)
    monkeypatch.setattr("app.smart_many_ifvg_scanner.runtime.ifvg_settings", {
        **runtime.ifvg_settings, "ob_score_volume": True, "ob_score_sweep": False,
        "ob_need_sweep": False, "ob_need_fvg": True, "ob_min_score": 60,
    })
    state = OBState(swing_high=110.0)
    _update_ob(state, history, [1.0]*len(history), 39)
    assert state.bull_start == history[35].timestamp
    assert state.bull_score is not None and state.bull_score >= 60



def test_kimchi_signal_opens_one_sided_demo_position_with_ifvg_targets(tmp_path, monkeypatch):
    from types import SimpleNamespace

    history = candles(240)
    class FakeMarketData:
        def resolve_manual_symbol(self, requested):
            return SimpleNamespace(symbol="BTC/USDT:USDT", last_price=history[-1].close)
        def fetch_ohlcv(self, symbol, timeframe, limit):
            return [[x.timestamp, x.open, x.high, x.low, x.close, x.volume] for x in history]

    account = DemoAccount(initial_balance=100, margin_per_trade=5, leverage=5, fee_rate=0)
    store = SQLiteStore(str(tmp_path / "kimchi-demo.sqlite3"))
    monkeypatch.setattr(runtime, "account", account)
    monkeypatch.setattr(runtime, "storage", store)
    monkeypatch.setattr(runtime, "manual_symbols", ["BTC/USDT:USDT"])
    monkeypatch.setattr(runtime, "closed_trade_events", [])
    monkeypatch.setattr(runtime, "persist_demo_state", lambda: None)
    notices = []
    scanner = IFVGH1OBScanner(FakeMarketData(), notify=notices.append)

    assert scanner.open_kimchi_position({"symbol": "BTC/USDT", "gap_pct": 35.0}) is True
    position = account.get_open_position("BTC/USDT:USDT", "KIMCHI")
    assert position is not None
    assert position.side is Side.SHORT
    assert position.method == "KIMCHI"
    assert position.stop > position.entry
    assert position.tp1 < position.entry
    assert position.tp2 < position.tp1
    assert position.tp3 < position.tp2
    assert len(notices) == 1
    assert scanner.open_kimchi_position({"symbol": "BTC/USDT", "gap_pct": 35.0}) is False

    from datetime import datetime, timedelta, timezone
    next_bar = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    midpoint = (position.entry + position.tp1) / 2
    scanner._manage(
        position.symbol,
        Candle(0, midpoint, midpoint, position.tp1, midpoint, 100),
        next_bar,
        "KIMCHI",
    )
    assert position.tp1_done is True
    assert position.stop == position.entry
    assert position.closed is False
