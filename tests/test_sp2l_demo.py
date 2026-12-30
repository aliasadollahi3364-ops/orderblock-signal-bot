from app.demo import DemoAccount, Side


def _sp2l_position():
    account = DemoAccount(initial_balance=100.0, margin_per_trade=5.0, leverage=5.0)
    position = account.open_position(
        "BTC/USDT", Side.LONG, 100.0, 90.0,
        risk_percent=1.0, risk_reward=1.0, method="SP2L",
        signal_sources=("SP2L",),
    )
    position.single_target = True
    position.tp1 = position.tp2 = position.tp3 = 110.0
    return account, position


def test_sp2l_single_target_closes_full_demo_position_at_one_r():
    account, position = _sp2l_position()
    events = account.process_candle(111.0, 99.0, symbol="BTC/USDT", trade_id=position.trade_id)
    assert position.closed is True
    assert position.tp3_done is True
    assert [event["type"] for event in events] == ["TP"]
    assert position.quantity_remaining == 0.0


def test_sp2l_stop_closes_full_demo_position_without_partial_targets():
    account, position = _sp2l_position()
    events = account.process_candle(101.0, 89.0, symbol="BTC/USDT", trade_id=position.trade_id)
    assert position.closed is True
    assert position.tp1_done is False
    assert [event["type"] for event in events] == ["STOP"]
    assert position.quantity_remaining == 0.0
