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


class _FakeCursor:
    def __init__(self, row):
        self.row = row
        self.query = None
        self.params = None

    def execute(self, query, params):
        self.query = query
        self.params = params

    def fetchone(self):
        return self.row

    def close(self):
        pass


class _FakeConnection:
    def __init__(self, row):
        self.cursor_instance = _FakeCursor(row)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_instance


def test_strategy_scope_checks_owner_live_market_and_credential(monkeypatch):
    fake = _FakeConnection({
        "id": 12,
        "execution_mode": "live",
        "market_type": "swap",
        "exchange_config": {"credential_id": 4},
        "trading_config": {},
    })
    monkeypatch.setattr(review, "get_db_connection", lambda: fake)
    assert review._strategy_scope_violations(
        user_id=7, strategy_id=12, credential_id=4, market_type="perpetual"
    ) == []
    assert fake.cursor_instance.params == (12, 7)


def test_strategy_scope_rejects_wrong_credential_and_non_live(monkeypatch):
    fake = _FakeConnection({
        "id": 12,
        "execution_mode": "paper",
        "market_type": "spot",
        "exchange_config": {"credential_id": 9},
        "trading_config": {},
    })
    monkeypatch.setattr(review, "get_db_connection", lambda: fake)
    violations = review._strategy_scope_violations(
        user_id=7, strategy_id=12, credential_id=4, market_type="swap"
    )
    assert "proposal.strategy_not_live" in violations
    assert "proposal.strategy_market_mismatch" in violations
    assert "proposal.strategy_credential_mismatch" in violations


def test_strategy_scope_rejects_strategy_not_owned_by_user(monkeypatch):
    monkeypatch.setattr(review, "get_db_connection", lambda: _FakeConnection(None))
    assert review._strategy_scope_violations(
        user_id=7, strategy_id=12, credential_id=4, market_type="swap"
    ) == ["proposal.strategy_not_owned_by_user"]



def test_close_action_requires_position_aware_review_before_account_risk(monkeypatch):
    monkeypatch.setattr(review, "_strategy_scope_violations", lambda **kwargs: [])
    called = []
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: called.append(kwargs))
    snapshot = _valid_snapshot("sell")
    snapshot["action"] = "close_long"

    result = review.review_approved_trade_snapshot(user_id=7, snapshot=snapshot)

    assert result["passed"] is False
    assert result["execution_authorized"] is False
    assert result["violations"] == ["proposal.position_aware_close_review_required"]
    assert called == []



def _valid_exchange_evidence():
    return {
        "free_collateral": 1000, "required_margin": 100,
        "bid": 49999, "ask": 50001, "quote_timestamp": 1000,
        "market_status": "open", "account_permission": True,
        "kill_switch_active": False, "spread_bps": 2,
        "estimated_slippage_bps": 3, "reference_price": 50000,
        "executable_price": 50001, "idempotency_supported": True,
    }


def _valid_exchange_policy():
    return {
        "quote_max_age_seconds": 5, "max_spread_bps": 10,
        "max_slippage_bps": 10, "max_price_deviation_bps": 10,
    }


def test_authoritative_exchange_evidence_requires_fresh_quote_and_explicit_policy():
    evidence = _valid_exchange_evidence()
    policy = _valid_exchange_policy()
    assert review.validate_authoritative_exchange_evidence(
        evidence=evidence, policy=policy, now=1002
    ) == []

    violations = review.validate_authoritative_exchange_evidence(
        evidence=evidence, policy=policy, now=1010
    )
    assert "exchange.quote_stale" in violations


def test_authoritative_exchange_evidence_rejects_missing_balance_permission_and_kill_switch():
    evidence = _valid_exchange_evidence()
    evidence["free_collateral"] = 0
    evidence["account_permission"] = False
    evidence["kill_switch_active"] = True
    violations = review.validate_authoritative_exchange_evidence(
        evidence=evidence, policy=_valid_exchange_policy(), now=1001
    )
    assert "exchange.insufficient_free_collateral" in violations
    assert "exchange.account_permission_denied" in violations
    assert "exchange.kill_switch_active_or_unknown" in violations


def test_authoritative_exchange_evidence_is_unavailable_by_default_and_never_authorizes():
    monkeypatch = __import__("pytest").MonkeyPatch()
    monkeypatch.setattr(review, "_strategy_scope_violations", lambda **kwargs: [])
    monkeypatch.setattr(review, "account_risk_limits", lambda config: {})
    monkeypatch.setattr(review, "account_risk_snapshot", lambda **kwargs: {
        "allowed": True, "violations": [],
    })
    result = review.review_approved_trade_snapshot(user_id=7, snapshot=_valid_snapshot())
    assert result["execution_authorized"] is False
    assert result["passed"] is False
    assert "exchange.authoritative_evidence_unavailable" in result["violations"]
    monkeypatch.undo()
