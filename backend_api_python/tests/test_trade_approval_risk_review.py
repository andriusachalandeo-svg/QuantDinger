from __future__ import annotations

from app.services import trade_approval_risk_review as review


def test_incomplete_proposal_fails_closed_without_calling_account_risk(monkeypatch):
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs))
    result = review.review_approved_trade_snapshot(user_id=7, snapshot={"symbol": "BTC/USDT"})
    assert result["execution_authorized"] is False
    assert "proposal.missing_strategy_id" in result["violations"]
    assert called == []


def test_valid_snapshot_runs_account_risk_but_never_authorizes_execution(monkeypatch):
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: {
        "allowed": True, "violations": [], "gross_notional": 100.0,
    })
    result = review.review_approved_trade_snapshot(
        user_id=7,
        snapshot={
            "strategy_id": 12, "credential_id": 4, "market_type": "swap",
            "symbol": "BTC/USDT", "side": "buy", "quantity": 0.01,
            "reference_price": 50000, "leverage": 2,
        },
    )
    assert result["execution_authorized"] is False
    assert result["passed"] is False
    assert result["reason"] == "preflight_only_execution_gate_remains_closed"
    assert "exchange_authoritative_available_balance" in result["blocking_requirements"]


def test_account_risk_violation_fails_closed(monkeypatch):
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: {
        "allowed": False, "violations": ["accountRisk.grossNotionalExceeded"],
    })
    result = review.review_approved_trade_snapshot(
        user_id=7,
        snapshot={
            "strategy_id": 12, "credential_id": 4, "market_type": "swap",
            "symbol": "BTC/USDT", "side": "sell", "quantity": 1,
            "reference_price": 50000, "leverage": 2,
        },
    )
    assert result["execution_authorized"] is False
    assert result["violations"] == ["accountRisk.grossNotionalExceeded"]
