from app.services.trade_approval_exchange_evidence import (
    normalize_free_collateral,
    normalize_quote_evidence,
    normalize_readonly_evidence,
)


def test_normalizes_only_verified_binance_futures_free_collateral():
    result = normalize_free_collateral(
        "binance",
        {"assets": [{"asset": "USDT", "availableBalance": "125.50"}]},
        collateral_asset="USDT",
    )
    assert result == {
        "available": True,
        "asset": "USDT",
        "amount": 125.5,
        "source_field": "availableBalance",
    }


def test_other_exchanges_fail_closed_until_free_collateral_semantics_are_verified():
    cases = (
        ("okx", {"code": "0", "data": [{"details": [{"ccy": "USDT", "availEq": "80"}]}]}),
        ("bybit", {"retCode": 0, "result": {"list": [{"coin": [
            {"coin": "USDT", "availableToWithdraw": "45.25", "walletBalance": "900"}
        ]}]} }),
        ("bitget", {"code": "00000", "data": [
            {"coin": "USDT", "available": "30.75", "equity": "700"}
        ]}),
    )
    for exchange, account in cases:
        result = normalize_free_collateral(exchange, account, collateral_asset="USDT")
        assert result["available"] is False
        assert result["reason"] == "exchange_free_collateral_semantics_not_verified"


def test_never_substitutes_total_equity_or_wallet_balance_for_free_collateral():
    cases = (
        ("binance", {"assets": [{"asset": "USDT", "walletBalance": "1000"}]}),
        ("okx", {"code": "0", "data": [{"details": [{"ccy": "USDT", "eq": "1000"}]}]}),
        ("bybit", {"retCode": 0, "result": {"list": [{"coin": [
            {"coin": "USDT", "walletBalance": "1000"}
        ]}]} }),
        ("bitget", {"code": "00000", "data": [
            {"coin": "USDT", "equity": "1000"}
        ]}),
    )
    for exchange, account in cases:
        result = normalize_free_collateral(exchange, account, collateral_asset="USDT")
        assert result["available"] is False


def test_collateral_requires_one_exact_asset_match_and_valid_number():
    assert normalize_free_collateral(
        "binance", {"assets": [{"asset": "BTC", "availableBalance": "2"}]},
        collateral_asset="USDT",
    )["available"] is False
    assert normalize_free_collateral(
        "binance", {"assets": [
            {"asset": "USDT", "availableBalance": "2"},
            {"asset": "USDT", "availableBalance": "3"},
        ]}, collateral_asset="USDT",
    )["available"] is False
    assert normalize_free_collateral(
        "binance", {"assets": [{"asset": "USDT", "availableBalance": "NaN"}]},
        collateral_asset="USDT",
    )["available"] is False


def test_quote_normalization_requires_real_book_and_preserves_timestamp_semantics():
    result = normalize_quote_evidence(
        "okx", {"bidPx": "99", "askPx": "101", "ts": "1700000000000"},
        observed_at=1700000001.0,
    )
    assert result["available"] is True
    assert result["bid"] == 99
    assert result["ask"] == 101
    assert result["quote_timestamp"] == 1700000000.0
    assert result["freshness_verifiable"] is True
    assert result["spread_bps"] > 0

    no_timestamp = normalize_quote_evidence(
        "binance", {"bid": "99", "ask": "101"}, observed_at=1700000001.0
    )
    assert no_timestamp["available"] is True
    assert no_timestamp["quote_timestamp"] is None
    assert no_timestamp["freshness_verifiable"] is False


def test_quote_normalization_rejects_synthetic_or_invalid_top_of_book():
    for quote in (
        {"last": "100"},
        {"bid": "0", "ask": "101"},
        {"bid": "102", "ask": "101"},
        {"bid": "NaN", "ask": "101"},
    ):
        result = normalize_quote_evidence("binance", quote, observed_at=100)
        assert result["available"] is False


def test_combined_evidence_keeps_unknown_permissions_and_execution_denied():
    result = normalize_readonly_evidence(
        "binance",
        {"assets": [{"asset": "USDT", "availableBalance": "10"}]},
        {"bid": "99", "ask": "101"},
        symbol="BTC/USDT",
        observed_at=1700000000,
    )
    assert result["collateral"]["amount"] == 10
    assert result["quote"]["available"] is True
    assert result["market_status"] == "unknown"
    assert result["account_permission"] == "unknown"
    assert result["kill_switch_active"] == "unknown"
    assert result["execution_authorized"] is False
