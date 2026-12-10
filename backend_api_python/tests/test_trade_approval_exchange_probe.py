from app.services import trade_approval_exchange_probe as probe


class FakeClient:
    def __init__(self):
        self.calls = []

    def get_account(self):
        self.calls.append("account")
        return {"assets": []}

    def get_positions(self):
        self.calls.append("positions")
        return []

    def get_ticker(self, *, symbol):
        self.calls.append(("ticker", symbol))
        return {"last": 100}

    def close(self):
        self.calls.append("close")


def test_readonly_probe_uses_only_account_position_and_quote_reads(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "binance", "api_key": "key", "secret_key": "secret"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["status"] == "incomplete"
    assert result["account_read_ok"] is True
    assert result["positions_read_ok"] is True
    assert result["quote_read_ok"] is True
    assert result["top_of_book_read_ok"] is False
    assert "top_of_book_unavailable" in result["failures"]
    assert result["execution_authorized"] is False
    assert client.calls == ["account", "positions", ("ticker", "BTC/USDT"), "close"]
    assert not any("order" in str(call).lower() for call in client.calls)


def test_readonly_probe_fails_closed_for_unsupported_exchange(monkeypatch):
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "alpaca"
    })
    monkeypatch.setattr(
        probe, "create_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not create client")),
    )

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["status"] == "unavailable"
    assert result["reason"] == "exchange_not_supported_by_readonly_probe"
    assert result["execution_authorized"] is False


def test_readonly_probe_marks_missing_quote_as_incomplete(monkeypatch):
    client = FakeClient()
    client.get_ticker = lambda *, symbol: {}
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "binance"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["status"] == "incomplete"
    assert result["quote_read_ok"] is False
    assert result["execution_authorized"] is False


def test_readonly_probe_keeps_execution_disabled_when_credential_is_missing(monkeypatch):
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {})
    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "credential_unavailable"
    assert result["execution_authorized"] is False



def test_okx_swap_probe_requests_swap_instrument_ticker(monkeypatch):
    class OkxFake(FakeClient):
        def get_balance(self):
            self.calls.append("account")
            return {"code": "0", "data": [{"details": [{"ccy": "USDT", "availEq": "100"}]}]}

        def get_positions(self, *, inst_type="SWAP"):
            self.calls.append(("positions", inst_type))
            return {"code": "0", "data": []}

        def get_ticker(self, *, symbol, market_type="spot"):
            self.calls.append(("ticker", symbol, market_type))
            return {"bidPx": "99", "askPx": "101", "last": "100", "ts": "1700000000000"}

    client = OkxFake()
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "okx", "api_key": "key", "secret_key": "secret"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["quote_read_ok"] is True
    assert result["positions_read_ok"] is True
    assert result["top_of_book_read_ok"] is True
    # OKX free-collateral semantics are deliberately unverified for now;
    # valid quote/positions do not make the full evidence probe complete.
    assert result["status"] == "incomplete"
    assert result["free_collateral_read_ok"] is False
    assert "exchange_free_collateral_semantics_not_verified" in result["failures"]
    assert result["quote_freshness_verifiable"] is True
    assert ("ticker", "BTC/USDT", "swap") in client.calls
    assert result["execution_authorized"] is False


def test_binance_ticker_reads_top_of_book_without_order_mutation(monkeypatch):
    from app.services.live_trading.binance import BinanceFuturesClient

    client = object.__new__(BinanceFuturesClient)
    calls = []
    monkeypatch.setattr(
        client,
        "_public_request",
        lambda method, path, params=None: (
            calls.append((method, path, params)) or {
                "symbol": "BTCUSDT", "bidPrice": "100", "askPrice": "101",
                "bidQty": "2", "askQty": "3"
            }
        ),
    )

    result = client.get_ticker(symbol="BTC/USDT")

    assert result["bid"] == "100"
    assert result["ask"] == "101"
    assert calls == [("GET", "/fapi/v1/ticker/bookTicker", {"symbol": "BTCUSDT"})]

def test_bitget_ticker_preserves_real_top_of_book_without_synthesizing(monkeypatch):
    from app.services.live_trading.bitget import BitgetMixClient

    client = object.__new__(BitgetMixClient)
    monkeypatch.setattr(
        client,
        "_public_request",
        lambda method, path, params=None: {
            "data": {
                "lastPr": "100",
                "bidPr": "99.9",
                "askPr": "100.1",
                "ts": "1700000000000",
            }
        },
    )

    result = client.get_ticker(symbol="BTC/USDT")

    assert result["last"] == 100
    assert result["bid"] == "99.9"
    assert result["ask"] == "100.1"
    assert result["timestamp"] == "1700000000000"


def test_bitget_ticker_does_not_invent_bid_ask(monkeypatch):
    from app.services.live_trading.bitget import BitgetMixClient

    client = object.__new__(BitgetMixClient)
    monkeypatch.setattr(
        client,
        "_public_request",
        lambda method, path, params=None: {"data": {"lastPr": "100"}},
    )

    result = client.get_ticker(symbol="BTC/USDT")

    assert result["last"] == 100
    assert "bid" not in result
    assert "ask" not in result



def test_top_of_book_requires_real_positive_bid_and_ask_for_each_exchange():
    cases = (
        ("binance", {"bid": "99", "ask": "101"}),
        ("okx", {"bidPx": "99", "askPx": "101"}),
        ("bybit", {"bid1Price": "99", "ask1Price": "101"}),
        ("bitget", {"bid": "99", "ask": "101"}),
    )
    for exchange_id, quote in cases:
        assert probe._has_top_of_book(quote, exchange_id) is True
        assert probe._has_top_of_book({"last": "100"}, exchange_id) is False
        assert probe._has_top_of_book({"bid": "0", "ask": "101"}, exchange_id) is False


def test_probe_does_not_call_last_price_a_top_of_book_quote(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "binance", "api_key": "key", "secret_key": "secret"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["quote_read_ok"] is True
    assert result["top_of_book_read_ok"] is False
    assert result["status"] == "incomplete"
    assert "top_of_book_unavailable" in result["failures"]
    assert result["execution_authorized"] is False

def test_bybit_ticker_preserves_exchange_top_of_book(monkeypatch):
    from app.services.live_trading.bybit import BybitClient

    client = object.__new__(BybitClient)
    client.category = "linear"
    calls = []
    monkeypatch.setattr(
        client,
        "_public_request",
        lambda method, endpoint, params=None: (
            calls.append((method, endpoint, params)) or {
                "result": {
                    "list": [{
                        "symbol": "BTCUSDT",
                        "lastPrice": "100",
                        "bid1Price": "99.9",
                        "ask1Price": "100.1",
                    }]
                }
            }
        ),
    )

    result = client.get_ticker(symbol="BTC/USDT")

    assert result["bid1Price"] == "99.9"
    assert result["ask1Price"] == "100.1"
    assert calls == [
        ("GET", "/v5/market/tickers", {"category": "linear", "symbol": "BTCUSDT"})
    ]
    assert probe._has_top_of_book(result, "bybit") is True



def test_account_response_validation_requires_exchange_success_envelope():
    valid = {
        "binance": {"assets": [], "totalWalletBalance": "0"},
        "okx": {"code": "0", "data": []},
        "bybit": {"retCode": 0, "result": {"list": []}},
        "bitget": {"code": "00000", "data": []},
    }
    invalid = {
        "binance": {"code": -1000, "msg": "exchange error"},
        "okx": {"code": "51000", "msg": "exchange error", "data": []},
        "bybit": {"retCode": 10001, "retMsg": "exchange error", "result": {"list": []}},
        "bitget": {"code": "40001", "msg": "exchange error", "data": []},
    }

    for exchange_id in ("binance", "okx", "bybit", "bitget"):
        assert probe._account_response_ok(valid[exchange_id], exchange_id) is True
        assert probe._account_response_ok(invalid[exchange_id], exchange_id) is False
        assert probe._account_response_ok({}, exchange_id) is False
        assert probe._account_response_ok(None, exchange_id) is False


def test_probe_marks_exchange_account_error_response_as_incomplete(monkeypatch):
    client = FakeClient()
    client.get_account = lambda: {"code": -1000, "msg": "exchange error"}
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "binance", "api_key": "key", "secret_key": "secret"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["status"] == "incomplete"
    assert result["account_read_ok"] is False
    assert "account_response_invalid_or_unsuccessful" in result["failures"]
    assert result["execution_authorized"] is False


def test_positions_response_validation_requires_successful_exchange_envelopes():
    valid = {
        "binance": [],
        "okx": {"code": "0", "data": []},
        "bybit": {"retCode": 0, "result": {"list": []}},
        "bitget": {"code": "00000", "data": []},
    }
    invalid = {
        "binance": {"code": -1000, "msg": "exchange error"},
        "okx": {"code": "50000", "msg": "exchange error", "data": []},
        "bybit": {"retCode": 10001, "retMsg": "exchange error", "result": {"list": []}},
        "bitget": {"code": "40001", "msg": "exchange error", "data": []},
    }
    for exchange_id in ("binance", "okx", "bybit", "bitget"):
        assert probe._positions_response_ok(valid[exchange_id], exchange_id) is True
        assert probe._positions_response_ok(invalid[exchange_id], exchange_id) is False
        assert probe._positions_response_ok(None, exchange_id) is False


def test_quote_response_validation_rejects_error_or_empty_payloads():
    valid = {
        "binance": {"bid": "99", "ask": "101"},
        "okx": {"bidPx": "99", "askPx": "101"},
        "bybit": {"bid1Price": "99", "ask1Price": "101"},
        "bitget": {"bid": "99", "ask": "101"},
    }
    invalid = {
        "binance": {},
        "okx": {"code": "51000", "msg": "error"},
        "bybit": {"retCode": 10001, "retMsg": "error"},
        "bitget": {"code": "40001", "msg": "error"},
    }
    for exchange_id in ("binance", "okx", "bybit", "bitget"):
        assert probe._quote_response_ok(valid[exchange_id], exchange_id) is True
        assert probe._quote_response_ok(invalid[exchange_id], exchange_id) is False


def test_probe_marks_invalid_positions_response_incomplete(monkeypatch):
    client = FakeClient()
    client.get_positions = lambda: {"code": -1000, "msg": "exchange error"}
    client.get_ticker = lambda *, symbol: {"bid": "99", "ask": "101"}
    monkeypatch.setattr(probe, "load_credential", lambda credential_id, user_id: {
        "exchange_id": "binance", "api_key": "key", "secret_key": "secret"
    })
    monkeypatch.setattr(probe, "create_client", lambda *args, **kwargs: client)

    result = probe.collect_readonly_exchange_probe(
        user_id=7, credential_id=11, market_type="swap", symbol="BTC/USDT"
    )

    assert result["status"] == "incomplete"
    assert result["positions_read_ok"] is False
    assert "positions_response_invalid_or_unsuccessful" in result["failures"]
    assert result["execution_authorized"] is False
