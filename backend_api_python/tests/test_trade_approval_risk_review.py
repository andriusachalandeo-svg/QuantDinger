from __future__ import annotations

from app.services import trade_approval_risk_review as review


def _valid_snapshot(side="buy"):
    return {
        "strategy_id": 12, "credential_id": 4, "market_type": "swap",
        "symbol": "BTC/USDT", "side": side, "quantity": 0.01,
        "reference_price": 50000, "leverage": 2,
    }


def test_incomplete_proposal_fails_closed_without_calling_account_risk(monkeypatch):
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs))
    result = review.review_approved_trade_snapshot(user_id=7, snapshot={"symbol": "BTC/USDT"})
    assert result["execution_authorized"] is False
    assert "proposal.missing_strategy_id" in result["violations"]
    assert called == []


def test_valid_snapshot_runs_account_risk_but_never_authorizes_execution(monkeypatch):
    monkeypatch.setattr(review, "_strategy_scope_violations", lambda **kwargs: [])
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs) or {
        "allowed": True, "violations": [], "gross_notional": 100.0,
    })
    result = review.review_approved_trade_snapshot(user_id=7, snapshot=_valid_snapshot())
    assert result["execution_authorized"] is False
    assert result["passed"] is False
    assert result["reason"] == "preflight_only_execution_gate_remains_closed"
    assert "exchange_authoritative_available_balance" in result["blocking_requirements"]
    assert called[0]["proposed_side"] == "long"


def test_sell_side_is_projected_as_short(monkeypatch):
    monkeypatch.setattr(review, "_strategy_scope_violations", lambda **kwargs: [])
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs) or {
        "allowed": True, "violations": [],
    })
    review.review_approved_trade_snapshot(user_id=7, snapshot=_valid_snapshot("sell"))
    assert called[0]["proposed_side"] == "short"


def test_strategy_scope_mismatch_fails_closed_before_account_risk(monkeypatch):
    monkeypatch.setattr(
        review, "_strategy_scope_violations",
        lambda **kwargs: ["proposal.strategy_credential_mismatch"],
    )
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs))
    result = review.review_approved_trade_snapshot(user_id=7, snapshot=_valid_snapshot())
    assert result["execution_authorized"] is False
    assert result["violations"] == ["proposal.strategy_credential_mismatch"]
    assert called == []


def test_account_risk_violation_fails_closed(monkeypatch):
    monkeypatch.setattr(review, "_strategy_scope_violations", lambda **kwargs: [])
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: {
        "allowed": False, "violations": ["accountRisk.grossNotionalExceeded"],
    })
    result = review.review_approved_trade_snapshot(user_id=7, snapshot=_valid_snapshot("sell"))
    assert result["execution_authorized"] is False
    assert result["violations"] == ["accountRisk.grossNotionalExceeded"]
