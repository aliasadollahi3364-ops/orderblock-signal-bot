from app.yek_kimchi_scanner import (
    YekKimchiScanner,
    _base_asset,
    calculate_kimchi_premium,
)


def test_base_asset_accepts_weex_swap_symbol():
    assert _base_asset("BTC/USDT:USDT") == "BTC"
    assert _base_asset("ETHUSDT") == "ETH"


def test_kimchi_premium_normalizes_krw_to_usdt():
    # Upbit BTC = 100,000,000 KRW; USDT = 1,000 KRW; Binance BTC = 100,000 USDT.
    assert calculate_kimchi_premium(100_000_000, 1_000, 100_000) == 0


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class FakeSession:
    def get(self, url, timeout=8, params=None):
        if url.endswith("/market/all"):
            return FakeResponse([
                {"market": "KRW-USDT"},
                {"market": "KRW-BTC"},
            ])
        if url.endswith("/ticker") and "api.upbit.com" in url:
            return FakeResponse([
                {"market": "KRW-USDT", "trade_price": 1000},
                {"market": "KRW-BTC", "trade_price": 103000000},
            ])
        if url.endswith("/ticker/price"):
            return FakeResponse([{"symbol": "BTCUSDT", "price": "100000"}])
        raise AssertionError(url)


def test_scanner_alerts_only_when_state_changes():
    alerts = []
    scanner = YekKimchiScanner(
        notify=alerts.append,
        get_symbols=lambda: ["BTC/USDT:USDT"],
        session=FakeSession(),
    )
    first = scanner.scan_once()
    second = scanner.scan_once()

    assert first[0]["state"] == "UPBIT_PREMIUM"
    assert round(first[0]["gap_pct"], 2) == 3.0
    assert len(alerts) == 1
    assert second[0]["state"] == "UPBIT_PREMIUM"



def test_kimchi_has_no_upper_gap_cap_and_calls_demo_callback():
    alerts = []
    entries = []
    class WideGapSession(FakeSession):
        def get(self, url, timeout=8, params=None):
            if url.endswith("/market/all"):
                return FakeResponse([{"market": "KRW-USDT"}, {"market": "KRW-BTC"}])
            if url.endswith("/ticker") and "api.upbit.com" in url:
                return FakeResponse([
                    {"market": "KRW-USDT", "trade_price": 1000},
                    {"market": "KRW-BTC", "trade_price": 150000000},
                ])
            if url.endswith("/ticker/price"):
                return FakeResponse([{"symbol": "BTCUSDT", "price": "100000"}])
            raise AssertionError(url)

    scanner = YekKimchiScanner(
        notify=alerts.append,
        get_symbols=lambda: ["BTC/USDT:USDT"],
        session=WideGapSession(),
        on_signal=entries.append,
    )
    observations = scanner.scan_once()
    scanner.scan_once()

    assert round(observations[0]["gap_pct"], 2) == 50.0
    assert observations[0]["state"] == "UPBIT_PREMIUM"
    assert len(entries) == 2  # retry callback runs again; demo ledger deduplicates entries
    assert round(entries[0]["gap_pct"], 2) == 50.0
