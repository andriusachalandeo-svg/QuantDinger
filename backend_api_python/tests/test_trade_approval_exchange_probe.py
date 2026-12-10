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

    assert result["status"] == "read_only_probe_complete"
    assert result["account_read_ok"] is True
    assert result["positions_read_ok"] is True
    assert result["quote_read_ok"] is True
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
